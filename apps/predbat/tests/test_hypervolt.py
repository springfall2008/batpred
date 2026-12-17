# fmt: off
# pylint: disable=line-too-long
"""
Unit tests for the Hypervolt EV charger integration
"""

import asyncio
import datetime
import json
import os
import random
import sys
import time
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import aiohttp
import pytz

# Add parent directory to path for imports
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.test_infra import run_async
from car_charger_control import ChargerControlDeferred
from mock_base import MockBase

from hypervolt import (
    HYPERVOLT_API_URL,
    HYPERVOLT_CONTROL_STATE,
    HYPERVOLT_STORAGE_MODULE,
    HYPERVOLT_TOKEN_URL,
    HypervoltApiError,
    CHARGER_LIST_SECONDS,
    Backoff,
    HypervoltAPI,
    HypervoltAuthError,
    HypervoltCharger,
    HypervoltRefusedError,
    HypervoltDisconnectedError,
    HypervoltTimeoutError,
    HypervoltTransport,
    STALE_SECONDS,
    apply_pilot,
    apply_plugncharge,
    apply_session,
    apply_snapshot,
    charge_mode_command,
    charge_mode_options,
    charger_api_version,
    charger_major_version,
    connected_state,
    is_stale,
    max_current_command,
    plugged_state,
    _session_key,
    release_command,
    status_text,
)
from utils import minute_data

# Charger ids are decimal; their hex form is 12 digits for a V2 and 16 for a V3
V2_ID = str(int("a" * 12, 16))
V3_ID = str(int("a" * 16, 16))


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
    records the method, URL, headers and form body of every request in order.
    """
    calls = []
    queue = list(responses)

    def _request(method, url, **kwargs):
        """Record the request, then return or raise the next queued item."""
        calls.append({"method": method, "url": url, "headers": kwargs.get("headers") or {}, "data": kwargs.get("data")})
        item = queue.pop(0) if queue else _response({})
        if isinstance(item, BaseException):
            raise item
        return item

    session = MagicMock()
    session.request = _request
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    return session, calls


def _token_payload(access="jwt-1", refresh="refresh-1", life=300):
    """A Keycloak token response."""
    return {"access_token": access, "refresh_token": refresh, "expires_in": life, "token_type": "Bearer"}


# Message bodies quoted in the Home Assistant integration's source (hypervolt_api_client.py).
# They stand in for messages captured from a real charger with `python3 hypervolt.py --raw`,
# and should be replaced by such captures (Rik's charger). Fields marked "assumed" are not in
# those examples.
MOCK_SNAPSHOT = [{"brightness": 0.25}, {"lock_state": "unlocked"}, {"release_state": "default"}, {"max_current": 32000}, {"ct_flags": 1}, {"solar_mode": "boost"}, {"features": ["super_eco"]}, {"random_start": True}]
MOCK_SESSION_IDLE = {"charging": False, "session": 240, "milli_amps": 32000, "true_milli_amps": 0, "watt_hours": 2371, "ccy_spent": 34, "carbon_saved_grams": 1036, "ct_current": 0, "ct_power": 0, "voltage": 0}
# assumed: a charging session in the same shape
MOCK_SESSION_CHARGING = {"charging": True, "session": 241, "milli_amps": 32000, "true_milli_amps": 31000, "watt_hours": 5120, "ccy_spent": 70, "carbon_saved_grams": 2100, "ct_current": 31000, "ct_power": 7440, "voltage": 240}
MOCK_PILOT_A = {"pilot_status": "A"}
MOCK_PILOT_B = {"pilot_status": "B"}
MOCK_PILOT_C = {"pilot_status": "C"}
MOCK_PLUGNCHARGE_GET = {"applied": "boost"}
MOCK_PLUGNCHARGE_SET = {"mode": "boost", "applied": True}
MOCK_FIRMWARE = "2483.2"

# Captured from a Home 3 Pro on firmware 4009 (V3 API), 26 Oct 2026 - the stand-ins above are V2-shaped:
# a V3 session carries no session id, milli_amps, ccy_spent or ct_power
MOCK_V3_SNAPSHOT = [{"brightness": 0.25}, {"lock_state": "unlocked"}, {"release_state": "default"}, {"max_current": 32000}, {"ct_flags": 0}, {"solar_mode": "boost"}, {"features": ["mms", "home-battery-drain-prevention", "enhanced-energy"]}, {"random_start": False}, {"effect_name": "party_mode"}]
MOCK_V3_FIRMWARE = "4009"
MOCK_V3_SESSION_UNPLUGGED = {"carbon_saved_grams": 0, "charging": False, "ct_current": 20600, "energy_flow": [], "ev_power": 0, "generation_power": 5065, "grid_power": -5065, "house_power": 0, "true_milli_amps": 0, "voltage": 0, "watt_hours": 0}
# The first messages of a charge: current is flowing but ev_power has not caught up
MOCK_V3_SESSION_STARTING = {"carbon_saved_grams": 2, "charging": True, "ct_current": 32700, "energy_flow": ["grid_to_ev", "grid_to_house"], "ev_power": 3, "generation_power": 0, "grid_power": 7716, "house_power": 7713, "true_milli_amps": 30400, "voltage": 231, "watt_hours": 7}
MOCK_V3_SESSION_CHARGING = {"carbon_saved_grams": 19, "charging": True, "ct_current": 33000, "energy_flow": ["grid_to_ev", "grid_to_house"], "ev_power": 7087, "generation_power": 0, "grid_power": 7692, "house_power": 605, "true_milli_amps": 30800, "voltage": 231, "watt_hours": 44}
# The shape of a V3 error reply, as the charger sent it when refusing get.pilot_status
MOCK_V3_ERROR = {"code": -32601, "data": None, "message": "get.pilot_status not allowed"}

MOCK_CHARGERS = {"chargers": [{"id": V3_ID, "model": "Home 3 Pro", "adopted_at": "2024-01-01T00:00:00.000Z"}]}


def test_api_version_from_id():
    """The charger generation comes from the id's length in bytes; updated V2 firmware uses the V3 API."""
    assert charger_major_version(V2_ID) == 2
    assert charger_major_version(V3_ID) == 3
    assert charger_major_version("junk") == 3
    assert charger_api_version(V2_ID, None) == 2
    assert charger_api_version(V2_ID, "1.0") == 3
    assert charger_api_version(V2_ID, 1) == 3
    assert charger_api_version(V2_ID, "202111231810.abcdef") == 2
    assert charger_api_version(V3_ID, None) == 3
    print("  ✓ API version from charger id and firmware")


def test_sign_in():
    """The first call is a password grant to Keycloak with the integration's client id."""
    session, calls = _session([_response(_token_payload())])
    transport = HypervoltTransport(print, "user@example.com", "secret")
    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        token = run_async(transport.authenticate())

    assert token == "jwt-1"
    assert calls[0]["method"] == "POST" and calls[0]["url"] == HYPERVOLT_TOKEN_URL
    assert calls[0]["data"] == {"client_id": "home-assistant", "grant_type": "password", "scope": "openid profile email offline_access", "username": "user@example.com", "password": "secret"}
    assert transport.access_token == "jwt-1" and transport.refresh_token == "refresh-1"
    assert abs(transport.token_expiry - (time.time() + 300)) < 5
    print("  ✓ Signs in with a password grant")


def test_token_reused_then_refreshed():
    """A token with time to spare is reused; one inside the margin is refreshed, not signed in again."""
    session, calls = _session([_response(_token_payload(life=3600)), _response(_token_payload(access="jwt-2", refresh="refresh-2"))])
    transport = HypervoltTransport(print, "user@example.com", "secret")
    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        run_async(transport.authenticate())
        run_async(transport.authenticate())
        assert len(calls) == 1
        assert transport.token_due() is False
        transport.token_expiry = time.time() + 60
        assert transport.token_due() is True
        token = run_async(transport.authenticate())

    assert token == "jwt-2"
    assert calls[1]["data"] == {"client_id": "home-assistant", "grant_type": "refresh_token", "refresh_token": "refresh-1"}
    assert transport.refresh_token == "refresh-2"
    print("  ✓ Token reused, then refreshed")


def test_refresh_rejected_then_sign_in():
    """A rejected refresh token falls back to a password sign in."""
    session, calls = _session([_response({"error": "invalid_grant"}, status=400), _response(_token_payload(access="jwt-3"))])
    transport = HypervoltTransport(print, "user@example.com", "secret")
    transport.access_token = "jwt-old"
    transport.refresh_token = "refresh-old"
    transport.token_expiry = time.time() - 1
    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        token = run_async(transport.authenticate())

    assert token == "jwt-3"
    assert [call["data"]["grant_type"] for call in calls] == ["refresh_token", "password"]
    print("  ✓ A rejected refresh falls back to sign in")


def test_bad_credentials():
    """A rejected sign in raises HypervoltAuthError without the password in its text."""
    for status in (400, 401):
        session, _ = _session([_response({"error": "invalid_grant"}, status=status)])
        transport = HypervoltTransport(print, "user@example.com", "s3cr3t-pw")
        with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
            try:
                run_async(transport.authenticate())
                raise AssertionError("Expected HypervoltAuthError")
            except HypervoltAuthError as exc:
                assert "s3cr3t-pw" not in str(exc)
        assert transport.access_token is None
    print("  ✓ Bad credentials raise HypervoltAuthError")


def test_list_chargers():
    """The charger list is read with the bearer token; a 401 signs in again once; a 500 is an API error."""
    session, calls = _session([_response(_token_payload()), _response(MOCK_CHARGERS)])
    transport = HypervoltTransport(print, "user@example.com", "secret")
    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        chargers = run_async(transport.list_chargers())
    assert chargers == MOCK_CHARGERS["chargers"]
    assert calls[1]["method"] == "GET" and calls[1]["url"] == HYPERVOLT_API_URL + "users/me?includes=chargers"
    assert calls[1]["headers"]["Authorization"] == "Bearer jwt-1"

    session, calls = _session([_response({}, status=401), _response(_token_payload(access="jwt-9")), _response(MOCK_CHARGERS)])
    transport.token_expiry = time.time() + 3600
    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        chargers = run_async(transport.list_chargers())
    assert chargers == MOCK_CHARGERS["chargers"]
    assert calls[2]["headers"]["Authorization"] == "Bearer jwt-9"

    session, _ = _session([_response({}, status=500)])
    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        try:
            run_async(transport.list_chargers())
            raise AssertionError("Expected HypervoltApiError")
        except HypervoltApiError:
            pass
    print("  ✓ Lists chargers")


class FakeSocket:
    """An aiohttp websocket stand-in: receive() serves queued frames, send_str() records what was sent."""

    def __init__(self):
        """Start with nothing queued."""
        self.frames = []
        self.sent = []
        self.closed = False
        self.event = asyncio.Event()

    def queue(self, frame):
        """Queue a frame: a dict is sent as JSON, a str as it is, None as a close."""
        self.frames.append(frame)
        self.event.set()

    async def receive(self):
        """Return the next queued frame, waiting for one."""
        while not self.frames:
            self.event.clear()
            await self.event.wait()
        frame = self.frames.pop(0)
        if frame is None:
            return aiohttp.WSMessage(aiohttp.WSMsgType.CLOSED, None, None)
        return aiohttp.WSMessage(aiohttp.WSMsgType.TEXT, frame if isinstance(frame, str) else json.dumps(frame), None)

    async def send_str(self, text):
        """Record a sent message, decoded."""
        self.sent.append(json.loads(text))

    async def close(self):
        """Close: the reader sees a close frame."""
        self.closed = True
        self.queue(None)

    def methods(self):
        """The method of every message sent, in order."""
        return [message.get("method") for message in self.sent]

    def last(self, method):
        """The last message sent with this method."""
        return [message for message in self.sent if message.get("method") == method][-1]


def _ws_session(sockets):
    """A mock aiohttp session whose ws_connect() yields the next FakeSocket. Returns (session, connects).

    sockets is a list, or a dict from URL ending ("sync", "session/in-progress") to a list.
    """
    connects = []
    queues = {key: list(value) for key, value in sockets.items()} if isinstance(sockets, dict) else {"": list(sockets)}

    def _ws_connect(url, **kwargs):
        """Record the connect and hand out the next socket, from the queue whose key ends the URL when given a dict."""
        connects.append({"url": url, "headers": kwargs.get("headers") or {}})
        key = next((key for key in queues if key and url.endswith(key)), "")
        queue = queues.get(key, [])
        socket = queue.pop(0) if queue else FakeSocket()
        context = MagicMock()
        context.__aenter__ = AsyncMock(return_value=socket)
        context.__aexit__ = AsyncMock(return_value=False)
        return context

    session = MagicMock()
    session.ws_connect = _ws_connect
    session.close = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    return session, connects


async def _settle(rounds=20):
    """Let the reader tasks run."""
    for _ in range(rounds):
        await asyncio.sleep(0)


def _signed_in_transport():
    """A transport holding a valid token, with every message hook recorded in .seen."""
    transport = HypervoltTransport(print, "user@example.com", "secret")
    transport.access_token = "jwt-1"
    transport.refresh_token = "refresh-1"
    transport.token_expiry = time.time() + 3600
    transport.seen = []
    transport.sleeps = []
    original = transport.on_message

    def _on_message(charger_id, method, body):
        """Record the message, then apply it as the transport would."""
        transport.seen.append((charger_id, method, body))
        original(charger_id, method, body)

    async def _sleep(seconds):
        """Record a back-off instead of waiting it out."""
        transport.sleeps.append(seconds)
        await asyncio.sleep(0)

    transport.on_message = _on_message
    transport.sleep = _sleep
    return transport


def _reply_to(socket, method, result):
    """Queue the reply to the last message sent with this method."""
    socket.queue({"jsonrpc": "2.0", "id": socket.last(method)["id"], "result": result})


async def _logged_in(transport, socket, charger_id=V3_ID):
    """Connect a charger and answer its login."""
    await transport.connect(charger_id)
    await _settle()
    _reply_to(socket, "login", {"authenticated": True})
    await _settle()


def test_sync_login_and_state_requests():
    """The sync socket logs in with the token, then asks for state; plugncharge only on the V3 API,
    and get.pilot_status only on the V2 API - a V3 charger refuses it and pushes the status after login."""
    for charger_id, expect_plugncharge in ((V3_ID, True), (V2_ID, False)):
        socket = FakeSocket()
        session, connects = _ws_session([socket])

        async def scenario():
            """Connect and answer the login."""
            transport = _signed_in_transport()
            await _logged_in(transport, socket, charger_id)
            await transport.close()

        with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
            run_async(scenario())
        assert connects[0]["url"] == "wss://api.hypervolt.co.uk/ws/charger/{}/sync".format(charger_id)
        assert connects[0]["headers"]["Origin"] == "https://hypervolt.co.uk"
        assert connects[0]["headers"]["User-Agent"] == "Predbat"
        assert socket.sent[0]["method"] == "login" and socket.sent[0]["params"] == {"token": "jwt-1", "version": 3}
        assert all(message["jsonrpc"] == "2.0" and message["id"] for message in socket.sent)
        assert len({message["id"] for message in socket.sent}) == len(socket.sent)
        methods = socket.methods()
        for method in ("sync.snapshot", "firmware.version", "get.name"):
            assert method in methods, methods
        assert ("plugncharge.get" in methods) == expect_plugncharge, methods
        assert ("get.pilot_status" in methods) == (not expect_plugncharge), methods
    print("  ✓ Sync socket logs in then asks for state")


def test_login_refused():
    """A refused login closes the socket, and commands then fail at once."""
    socket = FakeSocket()
    session, _ = _ws_session([socket])

    async def scenario():
        """Refuse the login, then try a command."""
        transport = _signed_in_transport()
        await transport.connect(V3_ID)
        await _settle()
        _reply_to(socket, "login", {"authenticated": False})
        await _settle()
        try:
            await transport.request(V3_ID, "sync.apply", {"release": True})
            raise AssertionError("Expected HypervoltApiError")
        except HypervoltApiError:
            pass
        await transport.close()

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        run_async(scenario())
    assert socket.closed
    print("  ✓ Refused login closes the socket")


def test_request_reply():
    """A command returns its own reply's result; a push arriving first goes to on_message, not the caller."""
    socket = FakeSocket()
    session, _ = _ws_session([socket])

    async def scenario():
        """Send a command and answer it after an unrelated push."""
        transport = _signed_in_transport()
        await _logged_in(transport, socket)
        task = asyncio.ensure_future(transport.request(V3_ID, "sync.apply", {"release": True}))
        await _settle()
        sent = socket.last("sync.apply")
        assert sent["params"] == {"release": True}
        socket.queue({"jsonrpc": "2.0", "method": "get.pilot_status", "params": {"pilot_status": "B"}})
        socket.queue({"jsonrpc": "2.0", "id": sent["id"], "result": [{"release_state": "released"}]})
        result = await task
        await transport.close()
        return transport, result

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        transport, result = run_async(scenario())
    assert result == [{"release_state": "released"}]
    assert (V3_ID, "get.pilot_status", {"pilot_status": "B"}) in transport.seen
    print("  ✓ Command returns its own reply")


def test_request_error_reply():
    """An error reply raises HypervoltRefusedError carrying Hypervolt's code and reason."""
    socket = FakeSocket()
    session, _ = _ws_session([socket])

    async def scenario():
        """Answer a command with an error."""
        transport = _signed_in_transport()
        await _logged_in(transport, socket)
        task = asyncio.ensure_future(transport.request(V3_ID, "sync.apply", {"max_current": 16000}))
        await _settle()
        socket.queue({"jsonrpc": "2.0", "id": socket.last("sync.apply")["id"], "error": {"code": 409, "error": "Concurrent modifications invalidated this request", "data": None}})
        try:
            await task
            raise AssertionError("Expected HypervoltRefusedError")
        except HypervoltRefusedError as exc:
            assert "409" in str(exc) and "Concurrent modifications" in str(exc), str(exc)
        await transport.close()

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        run_async(scenario())
    print("  ✓ Error reply raises HypervoltRefusedError")


def test_request_error_reply_v3_shape():
    """A V3 error reply carries its reason in "message", and the raised error keeps it."""
    socket = FakeSocket()
    session, _ = _ws_session([socket])

    async def scenario():
        """Answer a command with a captured V3 error."""
        transport = _signed_in_transport()
        await _logged_in(transport, socket)
        task = asyncio.ensure_future(transport.request(V3_ID, "sync.apply", {"max_current": 16000}))
        await _settle()
        socket.queue({"jsonrpc": "2.0", "id": socket.last("sync.apply")["id"], "error": MOCK_V3_ERROR})
        try:
            await task
            raise AssertionError("Expected HypervoltRefusedError")
        except HypervoltRefusedError as exc:
            assert "-32601" in str(exc) and "not allowed" in str(exc), str(exc)
        await transport.close()

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        run_async(scenario())
    print("  ✓ V3 error reply keeps its reason")


def test_request_timeout():
    """A command with no reply raises HypervoltTimeoutError and is forgotten."""
    socket = FakeSocket()
    session, _ = _ws_session([socket])

    async def scenario():
        """Send a command nobody answers."""
        transport = _signed_in_transport()
        await _logged_in(transport, socket)
        try:
            await transport.request(V3_ID, "sync.apply", {"release": False})
            raise AssertionError("Expected HypervoltTimeoutError")
        except HypervoltTimeoutError:
            pass
        assert transport.links[V3_ID].pending == {}
        await transport.close()

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"), patch("hypervolt.COMMAND_TIMEOUT_SECONDS", 0.05):
        run_async(scenario())
    print("  ✓ Unanswered command times out")


def test_late_reply_is_ignored():
    """A reply nobody is waiting for is dropped and the reader carries on."""
    socket = FakeSocket()
    session, _ = _ws_session([socket])

    async def scenario():
        """Send an unknown reply, then a push."""
        transport = _signed_in_transport()
        await _logged_in(transport, socket)
        socket.queue({"jsonrpc": "2.0", "id": "999", "result": [{"release_state": "released"}]})
        socket.queue({"jsonrpc": "2.0", "method": "get.pilot_status", "params": {"pilot_status": "A"}})
        await _settle()
        await transport.close()
        return transport

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        transport = run_async(scenario())
    assert (V3_ID, "get.pilot_status", {"pilot_status": "A"}) in transport.seen
    assert not [seen for seen in transport.seen if seen[2] == [{"release_state": "released"}]]
    print("  ✓ Late reply is ignored")


def test_reader_skips_bad_json():
    """A frame that is not JSON is skipped; the next one is processed."""
    socket = FakeSocket()
    session, _ = _ws_session([socket])

    async def scenario():
        """Send garbage, then a push."""
        transport = _signed_in_transport()
        await _logged_in(transport, socket)
        socket.queue("not json {")
        socket.queue({"jsonrpc": "2.0", "method": "get.pilot_status", "params": {"pilot_status": "C"}})
        await _settle()
        await transport.close()
        return transport

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        transport = run_async(scenario())
    assert (V3_ID, "get.pilot_status", {"pilot_status": "C"}) in transport.seen
    print("  ✓ Bad JSON is skipped")


def test_replies_and_pushes_reach_on_message():
    """Replies to the state requests reach on_message under the method they answer."""
    socket = FakeSocket()
    session, _ = _ws_session([socket])

    async def scenario():
        """Answer each state request."""
        transport = _signed_in_transport()
        await _logged_in(transport, socket)
        _reply_to(socket, "sync.snapshot", [{"release_state": "default"}])
        _reply_to(socket, "plugncharge.get", {"applied": "boost"})
        _reply_to(socket, "firmware.version", "2483.2")
        _reply_to(socket, "get.name", "Driveway")
        socket.queue({"jsonrpc": "2.0", "method": "get.session", "params": {"charging": False}})
        await _settle()
        await transport.close()
        return transport

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        transport = run_async(scenario())
    for expected in ((V3_ID, "sync.snapshot", [{"release_state": "default"}]), (V3_ID, "plugncharge.get", {"applied": "boost"}), (V3_ID, "firmware.version", "2483.2"), (V3_ID, "get.name", "Driveway"), (V3_ID, "get.session", {"charging": False})):
        assert expected in transport.seen, transport.seen
    print("  ✓ Replies and pushes reach on_message")


def test_raw_log_redacts_token():
    """The raw message log never shows the access token."""
    socket = FakeSocket()
    session, _ = _ws_session([socket])
    logged = []

    async def scenario():
        """Connect with the raw log on."""
        transport = _signed_in_transport()
        transport.raw_log = lambda label, message: logged.append((label, message))
        await _logged_in(transport, socket)
        await transport.close()

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        run_async(scenario())
    login = [message for _, message in logged if message.get("method") == "login"][0]
    assert login["params"]["token"] == "********"
    assert "jwt-1" not in json.dumps(logged)
    assert socket.sent[0]["params"]["token"] == "jwt-1"
    print("  ✓ Raw log redacts the token")


def test_close_cancels_readers():
    """close() ends every reader task and closes every socket."""
    socket = FakeSocket()
    session, _ = _ws_session([socket])

    async def scenario():
        """Connect, then close."""
        transport = _signed_in_transport()
        await _logged_in(transport, socket)
        tasks = list(transport.links[V3_ID].tasks)
        await transport.close()
        return tasks

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        tasks = run_async(scenario())
    assert tasks and all(task.done() for task in tasks)
    assert socket.closed
    print("  ✓ close() ends the readers")


def test_apply_snapshot():
    """A snapshot sets release state, current in amps, charge mode, features and lock state."""
    charger = HypervoltCharger(V3_ID)
    apply_snapshot(charger, MOCK_SNAPSHOT)
    assert charger.release_state == "default"
    assert charger.max_current_a == 32 and isinstance(charger.max_current_a, int)
    assert charger.charge_mode == "boost"
    assert charger.features == ["super_eco"]
    assert charger.lock_state == "unlocked"
    apply_snapshot(charger, [{"release_state": "released"}])
    assert charger.release_state == "released" and charger.max_current_a == 32
    print("  ✓ Snapshot applied")


def test_apply_snapshot_ignores_bad_items():
    """An unknown enum value or a non-number is skipped and the rest still applied."""
    charger = HypervoltCharger(V3_ID, release_state="default")
    apply_snapshot(charger, [{"release_state": "paused"}, {"max_current": "x"}, {"max_current": 16000}, "junk", {"solar_mode": "turbo"}, {"features": "nope"}])
    assert charger.release_state == "default"
    assert charger.max_current_a == 16
    assert charger.charge_mode is None and charger.features == []
    apply_snapshot(charger, None)
    apply_snapshot(charger, {"release_state": "released"})
    assert charger.release_state == "released"
    print("  ✓ Bad snapshot items are skipped")


def test_apply_session_power():
    """Power is ev_power when sent (unless it is stale-low against amps times volts), else amps times volts, and zero when not charging."""
    charger = HypervoltCharger(V3_ID)
    apply_session(charger, {"charging": True, "ev_power": 7100, "true_milli_amps": 16000, "voltage": 240})
    assert charger.charging is True and charger.power_w == 7100.0
    apply_session(charger, {"charging": True, "true_milli_amps": 16000, "voltage": 240})
    assert charger.power_w == 3840.0
    apply_session(charger, {"charging": False, "true_milli_amps": 16000, "voltage": 240})
    assert charger.charging is False and charger.power_w == 0.0
    apply_session(charger, {"charging": True, "ev_power": "bad"})
    assert charger.charging is True and charger.power_w == 0.0
    print("  ✓ Session power")


def test_session_energy_holds_and_resets():
    """Session energy is the session's maximum, held between sessions, restarting with a new session id."""
    charger = HypervoltCharger(V3_ID)
    apply_session(charger, {"charging": True, "session": 7, "watt_hours": 2371})
    assert charger.session_energy_kwh == 2.371
    apply_session(charger, {"charging": True, "session": 7, "watt_hours": 1000})
    assert charger.session_energy_kwh == 2.371
    apply_session(charger, {"charging": False})
    assert charger.session_energy_kwh == 2.371
    apply_session(charger, {"charging": True, "session": 8, "watt_hours": 150})
    assert charger.session_energy_kwh == 0.15 and charger.session_id == 8
    print("  ✓ Session energy holds and resets")


def test_session_energy_v3_without_session_id():
    """V3 sends no session id and watt_hours drops to 0 at a stop, so a lower value starts a new session."""
    charger = HypervoltCharger(V3_ID, api_version=3)
    for watt_hours, expected in ((0, 0.0), (3343, 3.343), (0, 0.0), (1000, 1.0), (17836, 17.836), (0, 0.0), (1664, 1.664)):
        apply_session(charger, {"charging": watt_hours > 0, "watt_hours": watt_hours})
        assert charger.session_energy_kwh == expected
    apply_session(charger, {"charging": False, "ct_current": 30100})
    assert charger.session_energy_kwh == 1.664
    # A lower reading other than 0 also starts a new session, so a lost 0 at a stop does not freeze the sensor
    apply_session(charger, {"charging": True, "watt_hours": 500})
    assert charger.session_energy_kwh == 0.5
    # With a session id a lower value in the same session is still ignored
    apply_session(charger, {"charging": True, "session": 9, "watt_hours": 5000})
    apply_session(charger, {"charging": True, "session": 9, "watt_hours": 0})
    assert charger.session_energy_kwh == 5.0
    # A V2 charger keeps its session maximum even for a message without a session id
    v2 = HypervoltCharger(V2_ID)
    apply_session(v2, {"charging": True, "session": 9, "watt_hours": 5000})
    apply_session(v2, {"charging": True, "watt_hours": 4000})
    assert v2.session_energy_kwh == 5.0
    print("  ✓ Session energy on V3 without a session id")


def test_session_key():
    """Session ids are held in one form: 5, 5.0 and "5" are one session, a large int keeps its value, and empty or null text is no id."""
    for value, expected in ((5, 5), (5.0, 5), ("5", 5), ("5.0", 5), (" 7 ", 7), (5.5, 5.5), ("5.50", 5.5), (2**53 + 1, 2**53 + 1), (str(2**53 + 1), 2**53 + 1), ("abc", "abc"), ("+-5", "+-5")):
        assert _session_key(value) == expected and type(_session_key(value)) is type(expected), (value, _session_key(value))
    for value in (None, True, "", "null", "None"):
        assert _session_key(value) is None, (value, _session_key(value))
    print("  ✓ Session ids held in one form")


def test_session_energy_unknown_after_restart():
    """After a restart the session's energy stays unknown until a message carries watt_hours (#6285)."""
    charger = HypervoltCharger(V2_ID)
    assert charger.session_energy_kwh is None
    apply_snapshot(charger, MOCK_SNAPSHOT)
    assert charger.session_energy_kwh is None
    # The first session id since start-up may be a session already part-way through, so no 0 is invented for it
    apply_session(charger, {"charging": False, "session": 5})
    assert charger.session_energy_kwh is None and charger.session_id == 5
    apply_session(charger, {"charging": True, "session": 5, "watt_hours": 4500})
    assert charger.session_energy_kwh == 4.5
    # A later new session still starts again from 0
    apply_session(charger, {"charging": True, "session": 6})
    assert charger.session_energy_kwh == 0.0 and charger.session_id == 6
    # A null session id, or the same id as text, is not a new session
    apply_session(charger, {"charging": True, "session": 6, "watt_hours": 1200})
    apply_session(charger, {"charging": True, "session": None})
    apply_session(charger, {"charging": True, "session": "6"})
    apply_session(charger, {"charging": True, "session": 6.0})
    assert charger.session_energy_kwh == 1.2 and charger.session_id == 6, (charger.session_energy_kwh, charger.session_id)
    # The same whichever form arrives first
    text_first = HypervoltCharger(V2_ID)
    apply_session(text_first, {"charging": True, "session": "7", "watt_hours": 800})
    for session in (7.0, 7, "7.0"):
        # No watt_hours, so a wrong reset to 0 would show
        apply_session(text_first, {"charging": True, "session": session})
    assert text_first.session_id == 7 and text_first.session_energy_kwh == 0.8, (text_first.session_id, text_first.session_energy_kwh)
    # Energy held from messages without a session id isn't carried into the first session id seen
    v3 = HypervoltCharger(V3_ID, api_version=3)
    apply_session(v3, {"charging": True, "watt_hours": 17836})
    apply_session(v3, {"charging": True, "session": 9})
    assert v3.session_energy_kwh is None and v3.session_id == 9, v3.session_energy_kwh
    apply_session(v3, {"charging": True, "session": 9, "watt_hours": 500})
    assert v3.session_energy_kwh == 0.5
    print("  ✓ Session energy unknown after a restart")


def test_restart_history_counts_session_once():
    """
    A restart mid-session, published by the component and read back through minute_data as car_charging_energy reads it,
    counts the session once; the 0 the old code published counted it twice (#6285).
    """
    now = datetime.datetime(2026, 11, 20, 12, 0, tzinfo=datetime.timezone.utc)
    start = now - datetime.timedelta(minutes=120)
    entity = "sensor.predbat_hypervolt_{}_session_energy".format(V2_ID)
    history = []

    def publish(component, minute):
        """Publish the component's chargers and record the session energy state at this minute."""
        run_async(component.publish_data())
        history.append({"state": str(component.base.entities[entity]["state"]), "last_updated": (start + datetime.timedelta(minutes=minute)).isoformat()})

    before = HypervoltCharger(V2_ID, charging=True, last_message=time.time())
    component = _make_component([before])
    component.update_car_order([V2_ID])
    apply_session(before, {"charging": True, "session": 5, "watt_hours": 0})
    for minute in range(0, 91, 5):
        apply_session(before, {"charging": True, "session": 5, "watt_hours": round(4500 * minute / 90)})
        publish(component, minute)
    # Predbat restarts: a new component and charger record, heard from (a snapshot and a session message without watt_hours)
    after = HypervoltCharger(V2_ID, charging=True, last_message=time.time())
    component = _make_component([after])
    component.update_car_order([V2_ID])
    apply_snapshot(after, MOCK_SNAPSHOT)
    apply_session(after, {"charging": True, "session": 5})
    publish(component, 91)
    for minute, watt_hours in ((101, 4500), (115, 5000)):
        apply_session(after, {"charging": True, "session": 5, "watt_hours": watt_hours})
        publish(component, minute)

    def counted(states):
        """Energy minute_data counts over these states."""
        data, _ = minute_data([dict(entry) for entry in states], 1, now, "state", "last_updated", backwards=True, smoothing=True, scale=1.0, clean_increment=True, can_modify_history=True)
        return data[0] - data[max(data)]

    assert history[-3]["state"] == "unavailable", history[-3]
    assert abs(counted(history) - 5.0) < 0.01, counted(history)
    # The 0 the old code published at the restart
    old = [dict(entry, state="0.0") if entry["state"] == "unavailable" else entry for entry in history]
    assert abs(counted(old) - 9.5) < 0.01, counted(old)
    print("  ✓ Restart history counts the session once")


def test_publishes_unavailable_session_energy_until_known():
    """A charger heard from but with no watt_hours yet publishes session energy as unavailable, not 0 (#6285)."""
    component = _make_component([HypervoltCharger(V3_ID, api_version=3, release_state="default", pilot_status="C", charging=True, last_message=time.time())])
    assert run_async(component.run(0, True)) is True
    entity = "sensor.predbat_hypervolt_{}_session_energy".format(V3_ID)
    assert component.base.entities[entity]["state"] == "unavailable", component.base.entities[entity]
    charger = component.transport.chargers[V3_ID]
    apply_session(charger, {"charging": True, "session": 3, "watt_hours": 2100})
    run_async(component.publish_data())
    assert component.base.entities[entity]["state"] == 2.1, component.base.entities[entity]
    apply_session(charger, {"charging": True, "session": 4})
    run_async(component.publish_data())
    assert component.base.entities[entity]["state"] == 0.0, component.base.entities[entity]
    # A V3 charger that sends no session id publishes its first watt_hours after a restart, and a later drop as a new session
    v3 = HypervoltCharger(V3_ID, api_version=3, release_state="default", pilot_status="C", charging=True, last_message=time.time())
    component = _make_component([v3])
    assert run_async(component.run(0, True)) is True
    assert component.base.entities[entity]["state"] == "unavailable", component.base.entities[entity]
    for watt_hours, expected in ((3100, 3.1), (3400, 3.4), (200, 0.2)):
        apply_session(v3, {"charging": True, "watt_hours": watt_hours})
        run_async(component.publish_data())
        assert component.base.entities[entity]["state"] == expected, (watt_hours, component.base.entities[entity])
    print("  ✓ Session energy unavailable until known")


def test_apply_pilot():
    """Pilot A is unplugged, B and C plugged; anything else is ignored."""
    charger = HypervoltCharger(V3_ID)
    apply_pilot(charger, MOCK_PILOT_A)
    assert connected_state(charger) == "off" and plugged_state(charger) == "off"
    for frame in (MOCK_PILOT_B, MOCK_PILOT_C):
        apply_pilot(charger, frame)
        assert connected_state(charger) == "on" and plugged_state(charger) == "on"
    apply_pilot(charger, {"pilot_status": "E"})
    apply_pilot(charger, "junk")
    assert charger.pilot_status == "C"
    print("  ✓ Pilot status")


def test_connected_state_unknown_until_pilot():
    """With no pilot status, connected is on only while charging and plugged is never guessed."""
    charger = HypervoltCharger(V3_ID)
    assert connected_state(charger) == "unavailable" and plugged_state(charger) == "unavailable"
    charger.charging = True
    assert connected_state(charger) == "on" and plugged_state(charger) == "unavailable"
    print("  ✓ Connection unknown until the pilot status arrives")


def test_apply_plugncharge():
    """Both reply forms set the mode; a refused set or unknown mode does not."""
    charger = HypervoltCharger(V3_ID)
    apply_plugncharge(charger, MOCK_PLUGNCHARGE_GET)
    assert charger.charge_mode == "boost"
    apply_plugncharge(charger, {"mode": "eco", "applied": True})
    assert charger.charge_mode == "eco"
    apply_plugncharge(charger, {"mode": "super_eco", "applied": False})
    assert charger.charge_mode == "eco"
    apply_plugncharge(charger, {"applied": "warp"})
    apply_plugncharge(charger, ["junk"])
    assert charger.charge_mode == "eco"
    print("  ✓ Plug and charge mode")


def test_status_text():
    """Status reads charging, stopped, connected, disconnected or unknown."""
    assert status_text(HypervoltCharger(V3_ID)) == "unknown"
    assert status_text(HypervoltCharger(V3_ID, charging=True, release_state="released")) == "charging"
    assert status_text(HypervoltCharger(V3_ID, release_state="released", pilot_status="B")) == "stopped"
    assert status_text(HypervoltCharger(V3_ID, release_state="default", pilot_status="B")) == "connected"
    assert status_text(HypervoltCharger(V3_ID, release_state="default", pilot_status="A")) == "disconnected"
    print("  ✓ Status text")


def test_charge_mode_options():
    """Battery Safe is offered only when the charger lists the feature."""
    assert charge_mode_options(HypervoltCharger(V3_ID)) == ["boost", "eco", "super_eco"]
    assert charge_mode_options(HypervoltCharger(V3_ID, features=["home-battery-drain-prevention"])) == ["boost", "eco", "super_eco", "super_eco_battery_safe"]
    print("  ✓ Charge mode options")


def test_captured_payloads():
    """The stand-in messages, applied in order, give the state they describe."""
    charger = HypervoltCharger(V3_ID)
    apply_snapshot(charger, MOCK_SNAPSHOT)
    apply_plugncharge(charger, MOCK_PLUGNCHARGE_SET)
    apply_session(charger, MOCK_SESSION_IDLE)
    apply_pilot(charger, MOCK_PILOT_B)
    assert status_text(charger) == "connected" and charger.power_w == 0.0 and charger.session_energy_kwh == 2.371
    apply_session(charger, MOCK_SESSION_CHARGING)
    apply_pilot(charger, MOCK_PILOT_C)
    assert status_text(charger) == "charging" and charger.power_w == 7440.0 and charger.session_energy_kwh == 5.12
    print("  ✓ Stand-in payloads give their states")


def test_captured_v3_payloads():
    """Messages captured from a real V3 charger give the state they were captured in."""
    charger = HypervoltCharger(V3_ID, api_version=charger_api_version(V3_ID, MOCK_V3_FIRMWARE))
    apply_snapshot(charger, MOCK_V3_SNAPSHOT)
    assert charger.release_state == "default" and charger.max_current_a == 32 and charger.charge_mode == "boost"
    apply_pilot(charger, MOCK_PILOT_A)
    apply_session(charger, MOCK_V3_SESSION_UNPLUGGED)
    assert status_text(charger) == "disconnected" and charger.power_w == 0.0 and charger.session_energy_kwh == 0.0
    apply_pilot(charger, MOCK_PILOT_C)
    apply_session(charger, MOCK_V3_SESSION_STARTING)
    # ev_power reads 3 W while 30.4 A flows at 231 V, so the power comes from current x voltage
    assert status_text(charger) == "charging" and abs(charger.power_w - 30.4 * 231) < 0.5, charger.power_w
    apply_session(charger, MOCK_V3_SESSION_CHARGING)
    assert charger.power_w == 7087.0 and charger.session_energy_kwh == 0.044
    # A message with no power fields keeps the last power rather than reading 0 mid-charge
    apply_session(charger, {"charging": True, "watt_hours": 45})
    assert charger.power_w == 7087.0
    # A noisy trickle of current with ev_power 0 is not invented into power
    apply_session(charger, dict(MOCK_V3_SESSION_CHARGING, ev_power=0, true_milli_amps=300))
    assert charger.power_w == 0.0
    # Stopping (or unplugging) ends the session: watt_hours starts again from 0 with no session id, so the energy resets
    apply_session(charger, dict(MOCK_V3_SESSION_CHARGING, watt_hours=0))
    assert charger.session_energy_kwh == 0.0
    print("  ✓ Captured V3 payloads give their states")


def test_on_message_updates_charger():
    """on_message keeps transport.chargers current and stamps last_message; firmware can promote a V2."""
    transport = HypervoltTransport(print, "user@example.com", "secret")
    transport.on_message(V3_ID, "get.pilot_status", MOCK_PILOT_B)
    transport.on_message(V3_ID, "sync.apply", [{"release_state": "released"}])
    transport.on_message(V3_ID, "get.session", MOCK_SESSION_CHARGING)
    transport.on_message(V3_ID, "plugncharge.set", {"mode": "eco", "applied": True})
    transport.on_message(V3_ID, "get.name", "Driveway")
    charger = transport.chargers[V3_ID]
    assert charger.pilot_status == "B" and charger.release_state == "released" and charger.charging is True
    assert charger.charge_mode == "eco" and charger.name == "Driveway"
    assert abs(charger.last_message - time.time()) < 5
    assert not is_stale(charger, time.time()) and is_stale(charger, time.time() + STALE_SECONDS + 1)

    transport.on_message(V2_ID, "firmware.version", "202111231810.abcdef")
    assert transport.chargers[V2_ID].api_version == 2 and transport.chargers[V2_ID].firmware_version == "202111231810.abcdef"
    transport.on_message(V2_ID, "firmware.version", "1.0")
    assert transport.chargers[V2_ID].api_version == 3
    print("  ✓ on_message updates the charger")


def test_backoff_sequence():
    """Back-off starts at 3-12 seconds, grows by 1.7 to a 300 second cap, and resets."""
    random.seed(1)
    backoff = Backoff()
    first = backoff.next()
    assert 3 <= first <= 12
    delays = [first] + [backoff.next() for _ in range(12)]
    for previous, current in zip(delays, delays[1:]):
        assert current == min(300, int(previous * 1.7)), delays
    assert delays[-1] == 300
    backoff.reset()
    assert 3 <= backoff.next() <= 12
    print("  ✓ Back-off sequence")


def test_reconnects_with_backoff():
    """A closed socket is reopened after a back-off and logs in again; four messages reset the back-off."""
    first, second = FakeSocket(), FakeSocket()
    session, connects = _ws_session([first, second])

    async def scenario():
        """Close the first socket from the server side."""
        transport = _signed_in_transport()
        await _logged_in(transport, first)
        first.queue(None)
        await _settle()
        assert len(connects) == 2 and second.methods()[0] == "login"
        _reply_to(second, "login", {"authenticated": True})
        for _ in range(4):
            second.queue({"jsonrpc": "2.0", "method": "get.pilot_status", "params": {"pilot_status": "B"}})
        await _settle()
        assert transport.links[V3_ID].backoff.delay is None
        await transport.close()
        return transport

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        transport = run_async(scenario())
    assert len(transport.sleeps) == 1 and 3 <= transport.sleeps[0] <= 12
    print("  ✓ Reconnects with back-off")


def test_drop_fails_pending_commands():
    """A command in flight when the socket drops fails at once rather than timing out."""
    first = FakeSocket()
    session, _ = _ws_session([first])

    async def scenario():
        """Drop the socket under a command."""
        transport = _signed_in_transport()
        await _logged_in(transport, first)
        task = asyncio.ensure_future(transport.request(V3_ID, "sync.apply", {"release": True}))
        await _settle()
        first.queue(None)
        started = time.time()
        try:
            await task
            raise AssertionError("Expected HypervoltApiError")
        except HypervoltTimeoutError:
            raise AssertionError("Timed out instead of failing at once")
        except HypervoltApiError:
            pass
        assert time.time() - started < 1
        await transport.close()

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        run_async(scenario())
    print("  ✓ A drop fails pending commands")


def test_reconnect_stops_on_auth_failure():
    """A sign in refused during a reconnect stops the reader; a later good sign in and reconnect_all start it again."""
    first, second = FakeSocket(), FakeSocket()
    session, connects = _ws_session([first, second])

    async def scenario():
        """Expire the token and refuse the sign in, then accept it."""
        transport = _signed_in_transport()
        await _logged_in(transport, first)
        transport.token_expiry = 0
        transport.authenticate = AsyncMock(side_effect=HypervoltAuthError("refused"))
        first.queue(None)
        await _settle()
        assert transport.auth_failed is True and len(connects) == 1
        assert all(task.done() for task in transport.links[V3_ID].tasks)
        transport.authenticate = AsyncMock(return_value="jwt-2")
        transport.auth_failed = False
        await transport.reconnect_all()
        await _settle()
        assert len(connects) == 2 and second.sent[0]["params"]["token"] == "jwt-2"
        await transport.close()

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        run_async(scenario())
    print("  ✓ Reconnect stops on an auth failure")


def test_successful_sign_in_clears_auth_failed():
    """A token obtained again, by an explicit retry, clears the auth failure flag."""
    session, _ = _session([_response(_token_payload())])
    transport = HypervoltTransport(print, "user@example.com", "secret")
    transport.auth_failed = True
    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        run_async(transport.authenticate(retry_refused=True))
    assert transport.auth_failed is False
    print("  ✓ A good sign in clears the auth failure")


def test_session_socket_only_for_api_2():
    """An API 2 charger also gets the session socket, whose frames arrive as get.session; an API 3 charger does not."""
    sync, sess = FakeSocket(), FakeSocket()
    session, connects = _ws_session({"sync": [sync], "session/in-progress": [sess]})

    async def scenario():
        """Connect a V2 charger and send a session frame."""
        transport = _signed_in_transport()
        await _logged_in(transport, sync, V2_ID)
        sess.queue(MOCK_SESSION_CHARGING)
        await _settle()
        await transport.close()
        return transport

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        transport = run_async(scenario())
    urls = sorted(connect["url"] for connect in connects)
    assert urls == ["wss://api.hypervolt.co.uk/ws/charger/{}/session/in-progress".format(V2_ID), "wss://api.hypervolt.co.uk/ws/charger/{}/sync".format(V2_ID)]
    assert (V2_ID, "get.session", MOCK_SESSION_CHARGING) in transport.seen
    assert sess.sent == []

    sync3 = FakeSocket()
    session, connects = _ws_session({"sync": [sync3]})

    async def scenario3():
        """Connect a V3 charger."""
        transport = _signed_in_transport()
        await _logged_in(transport, sync3, V3_ID)
        await transport.close()

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        run_async(scenario3())
    assert [connect["url"] for connect in connects] == ["wss://api.hypervolt.co.uk/ws/charger/{}/sync".format(V3_ID)]
    print("  ✓ Session socket only for the V2 API")


def test_promotion_to_api_3():
    """Short firmware on a V2 charger moves it to the V3 API: plugncharge.get is sent and the session socket closed."""
    sync, sess = FakeSocket(), FakeSocket()
    session, _ = _ws_session({"sync": [sync], "session/in-progress": [sess]})

    async def scenario():
        """Answer the firmware request with an updated version."""
        transport = _signed_in_transport()
        await _logged_in(transport, sync, V2_ID)
        assert "plugncharge.get" not in sync.methods()
        _reply_to(sync, "firmware.version", "1.0")
        await _settle()
        link = transport.links[V2_ID]
        assert link.api_version == 3 and "plugncharge.get" in sync.methods()
        assert sess.closed and link.session is None
        await _settle()
        await transport.close()
        return transport

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        transport = run_async(scenario())
    assert transport.sleeps == []
    print("  ✓ Promotion to the V3 API")


def test_reconnect_all_uses_new_token():
    """reconnect_all closes every socket and logs in again with the current token."""
    first, second = FakeSocket(), FakeSocket()
    session, connects = _ws_session([first, second])

    async def scenario():
        """Change the token, then reconnect."""
        transport = _signed_in_transport()
        await _logged_in(transport, first)
        transport.access_token = "jwt-new"
        await transport.reconnect_all()
        await _settle()
        assert first.closed and len(connects) == 2
        assert second.sent[0]["params"]["token"] == "jwt-new"
        await transport.close()

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        run_async(scenario())
    print("  ✓ reconnect_all uses the new token")


def test_probe_and_reconnect_one():
    """probe() asks a charger for a snapshot; reconnect() reopens just that charger."""
    first, second = FakeSocket(), FakeSocket()
    session, connects = _ws_session([first, second])

    async def scenario():
        """Probe, then reconnect."""
        transport = _signed_in_transport()
        await _logged_in(transport, first)
        before = first.methods().count("sync.snapshot")
        await transport.probe(V3_ID)
        assert first.methods().count("sync.snapshot") == before + 1
        await transport.probe("unknown")
        await transport.reconnect(V3_ID)
        await _settle()
        assert first.closed and len(connects) == 2
        await transport.close()

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        run_async(scenario())
    print("  ✓ Probe and single reconnect")


def test_command_builders():
    """Each control maps to the method and params the integration sends."""
    assert release_command(True) == ("sync.apply", {"release": False})
    assert release_command(False) == ("sync.apply", {"release": True})
    assert max_current_command(16) == ("sync.apply", {"max_current": 16000})
    assert max_current_command(40) == ("sync.apply", {"max_current": 32000})
    assert max_current_command(3) == ("sync.apply", {"max_current": 6000})
    assert charge_mode_command(3, "eco") == ("plugncharge.set", {"mode": "eco"})
    assert charge_mode_command(2, "eco") == ("sync.apply", {"solar_mode": "eco"})
    print("  ✓ Command builders")


class _StubTransport:
    """In-memory transport: holds HypervoltCharger records by id and records every call."""

    def __init__(self, chargers=None):
        """Hold the chargers; errors maps a call name to an exception raised once."""
        now = time.time()
        if chargers is None:
            chargers = [HypervoltCharger(V3_ID, name="Driveway", model="Home 3 Pro", api_version=3, release_state="default", charging=True, pilot_status="C", power_w=7200.0, session_id=5, session_energy_kwh=4.5, max_current_a=32, charge_mode="boost", lock_state="unlocked", last_message=now)]
        self.chargers = {charger.charger_id: charger for charger in chargers}
        self.listed = list(self.chargers)
        self.calls = []
        self.errors = {}
        self.due = False
        self.auth_failed = False
        self.dead = set()

    def link_alive(self, charger_id):
        """Whether the charger's reader is running, as the test set it."""
        return charger_id not in self.dead

    def _record(self, *call):
        """Record a call, raising the queued error for it if there is one."""
        self.calls.append(call)
        error = self.errors.pop(call[0], None)
        if error:
            raise error

    def token_due(self):
        """Whether the token needs renewing, as the test set it."""
        return self.due

    async def authenticate(self, retry_refused=False):
        """Record a sign in."""
        self._record("authenticate")
        self.auth_failed = False
        self.due = False
        return "jwt-1"

    async def list_chargers(self):
        """Return the listed chargers."""
        self._record("list_chargers")
        return [{"id": charger_id, "model": "Home 3 Pro"} for charger_id in self.listed]

    async def connect(self, charger_id):
        """Record a connect."""
        self._record("connect", charger_id)

    async def disconnect(self, charger_id):
        """Discard the cached charger when it leaves the account."""
        self._record("disconnect", charger_id)
        self.chargers.pop(charger_id, None)

    async def reconnect_all(self):
        """Record a reconnect of every charger."""
        self._record("reconnect_all")

    async def reconnect(self, charger_id):
        """Record a reconnect of one charger."""
        self._record("reconnect", charger_id)
        self.dead.discard(charger_id)

    async def probe(self, charger_id):
        """Record a probe."""
        self._record("probe", charger_id)

    async def request(self, charger_id, method, params=None):
        """Record a command."""
        self._record("request", charger_id, method, params)
        return {}

    async def close(self):
        """Record a close."""
        self._record("close")

    def count(self, name):
        """How many calls of this name were made."""
        return len([call for call in self.calls if call[0] == name])


def _make_component(chargers=None, **overrides):
    """Build a HypervoltAPI against MockBase with a stub transport and a captured log."""
    args = {"username": "user@example.com", "password": "secret", "automatic": True, "hypervolt_control": False}
    args.update(overrides)
    component = HypervoltAPI(MockBase(), **args)
    component.transport = _StubTransport(chargers)
    component.first_wait_seconds = 0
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
    from tests.test_apps_schema_descriptions import validation_spec

    entry = COMPONENT_LIST["hypervolt"]
    assert load_component_class(entry) is HypervoltAPI
    assert entry["name"] == "Hypervolt Charger" and entry["event_filter"] == "predbat_hypervolt_"
    assert entry["phase"] == 1 and entry["can_restart"] is True
    assert entry["args"]["username"] == {"required": True, "secret": True, "config": "hypervolt_username"}
    assert entry["args"]["password"] == {"required": True, "secret": True, "config": "hypervolt_password"}
    assert entry["args"]["automatic"] == {"required": False, "config": "hypervolt_automatic", "default": True}
    assert entry["args"]["hypervolt_control"] == {"required": False, "config": "hypervolt_control", "default": False}
    assert entry["args"]["hypervolt_car_index"] == {"required": False, "config": "hypervolt_car_index"}
    assert len(entry["args"]) == 5
    parameters = inspect.signature(HypervoltAPI.initialize).parameters
    for arg_name in entry["args"]:
        assert arg_name in parameters, "initialize() has no parameter '{}'".format(arg_name)
    assert validation_spec("hypervolt_username") == {"type": "string", "empty": False}
    assert validation_spec("hypervolt_password") == {"type": "string", "empty": False}
    assert validation_spec("hypervolt_automatic") == {"type": "boolean"}
    assert validation_spec("hypervolt_control") == {"type": "boolean"}
    print("  ✓ Component is registered with matching config keys")


def test_component_missing_credentials():
    """Without both credentials there is no transport and run() fails."""
    component = HypervoltAPI(MockBase(), username=None, password="secret")
    assert component.transport is None
    assert run_async(component.run(0, True)) is False
    print("  ✓ Missing credentials leave the component failed")


def test_run_first_signs_in_lists_and_connects():
    """The first run signs in, lists and connects each charger in id order, and succeeds only with fresh data."""
    other = str(int("b" * 16, 16))
    component = _make_component([HypervoltCharger(other, last_message=time.time()), HypervoltCharger(V3_ID, last_message=time.time())])
    assert run_async(component.run(0, True)) is True
    calls = component.transport.calls
    assert calls[0] == ("authenticate",) and calls[1] == ("list_chargers",)
    assert [call[1] for call in calls if call[0] == "connect"] == sorted([V3_ID, other], key=int)
    assert component.car_order == sorted([V3_ID, other], key=int)

    stale = _make_component([HypervoltCharger(V3_ID, last_message=0)])
    assert run_async(stale.run(0, True)) is False
    assert stale.last_success_timestamp is None
    print("  ✓ First run signs in, lists and connects")


def test_run_refreshes_token():
    """A token near expiry is renewed without tearing down the sockets, so commands in the same run still work."""
    component = _make_component()
    run_async(component.run(0, True))
    component.transport.due = True
    run_async(component.run(60, False))
    assert component.transport.count("authenticate") == 2
    assert component.transport.count("reconnect_all") == 0
    print("  ✓ Token renewed without reconnecting")


def test_run_restarts_readers_after_auth_recovery():
    """Once a refused sign in succeeds again, the stopped readers are restarted."""
    component = _make_component()
    run_async(component.run(0, True))
    component.transport.auth_failed = True
    run_async(component.run(60, False))
    assert component.transport.count("reconnect_all") == 1
    print("  ✓ Readers restarted after the sign in recovers")


def test_short_lived_token_not_due():
    """A 300 second token is not due straight after sign in; it falls due in its second half."""
    session, _ = _session([_response(_token_payload(life=300))])
    transport = HypervoltTransport(print, "user@example.com", "secret")
    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        run_async(transport.authenticate())
    assert transport.token_due() is False
    transport.token_expiry = time.time() + 100
    assert transport.token_due() is True
    session, _ = _session([_response({"access_token": "jwt-x"})])
    transport = HypervoltTransport(print, "user@example.com", "secret")
    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        run_async(transport.authenticate())
    assert transport.token_due() is False, "A reply without expires_in is not taken as already expired"
    print("  ✓ A short-lived token is not due at once")


def test_concurrent_authenticate_makes_one_request():
    """Readers signing in together share one token request."""
    transport = HypervoltTransport(print, "user@example.com", "secret")
    calls = []

    async def _slow_call(method, url, headers=None, data=None):
        """A token request that takes a moment, as a real one does, so the callers overlap."""
        calls.append(data)
        await asyncio.sleep(0.01)
        return 200, _token_payload(access="jwt-{}".format(len(calls)), life=3600)

    transport._call = _slow_call

    async def scenario():
        """Sign in from three places at once."""
        return await asyncio.gather(transport.authenticate(), transport.authenticate(), transport.authenticate())

    with patch("hypervolt.record_api_call"):
        tokens = run_async(scenario())
    assert len(calls) == 1 and tokens == ["jwt-1", "jwt-1", "jwt-1"], (calls, tokens)
    print("  ✓ Concurrent sign ins share one request")


def test_run_probes_then_reconnects_stale():
    """A quiet charger is probed, a silent one reconnected, a fresh one left alone."""
    quiet, silent = str(int("b" * 16, 16)), str(int("c" * 16, 16))
    now = time.time()
    component = _make_component([HypervoltCharger(V3_ID, last_message=now), HypervoltCharger(quiet, last_message=now - 300), HypervoltCharger(silent, last_message=now - 600)])
    assert run_async(component.run(0, True)) is True
    calls = component.transport.calls
    assert ("probe", quiet) in calls and ("reconnect", silent) in calls
    assert ("probe", V3_ID) not in calls and ("reconnect", V3_ID) not in calls
    run_async(component.run(60, False))
    assert component.transport.count("reconnect") == 1, "A charger just reconnected is given time to answer"
    print("  ✓ Stale chargers probed then reconnected")


def test_run_lists_chargers_every_30_minutes():
    """The charger list is re-read every 30 minutes and a new charger connected and appended."""
    component = _make_component()
    run_async(component.run(0, True))
    added = str(int("1" * 16, 16))
    component.transport.chargers[added] = HypervoltCharger(added, last_message=time.time())
    component.transport.listed.append(added)
    run_async(component.run(60, False))
    assert component.transport.count("list_chargers") == 1
    run_async(component.run(CHARGER_LIST_SECONDS, False))
    assert component.transport.count("list_chargers") == 2
    assert ("connect", added) in component.transport.calls
    assert component.car_order == [V3_ID, added], "A charger added later becomes the next car even with a lower id"
    print("  ✓ Charger list refreshed every 30 minutes")


def test_run_auth_failure_after_start():
    """A refused sign in after start-up logs an error every run and fails the run."""
    component = _make_component()
    run_async(component.run(0, True))
    for seconds in (60, 120):
        component.transport.due = True
        component.transport.errors["authenticate"] = HypervoltAuthError("refused")
        component.log_messages.clear()
        assert run_async(component.run(seconds, False)) is False
        assert len([message for message in component.log_messages if message.startswith("Error: hypervolt:")]) == 1
    print("  ✓ Auth failure after start-up fails the run")


def test_publishes_one_charger():
    """One charger publishes exactly the spec's entities, with the charger name in each friendly name."""
    component = _make_component()
    assert run_async(component.run(0, True)) is True
    entities = component.base.entities
    prefix = "predbat_hypervolt_{}".format(V3_ID)
    names = {name for name in entities if "_hypervolt_" in name}
    assert names == {
        "sensor.{}_status".format(prefix), "sensor.{}_power".format(prefix), "sensor.{}_session_energy".format(prefix),
        "binary_sensor.{}_connected".format(prefix), "binary_sensor.{}_plugged".format(prefix), "binary_sensor.{}_charging".format(prefix),
        "switch.{}_charging".format(prefix), "number.{}_max_charging_current".format(prefix), "select.{}_charge_mode".format(prefix),
    }, names
    status = entities["sensor.{}_status".format(prefix)]
    assert status["state"] == "charging"
    for key, value in (("model", "Home 3 Pro"), ("name", "Driveway"), ("api_version", 3), ("release_state", "default"), ("pilot_status", "C"), ("lock_state", "unlocked"), ("stale", False)):
        assert status["attributes"][key] == value, (key, status["attributes"])
    assert entities["sensor.{}_power".format(prefix)]["state"] == 7200.0
    assert entities["sensor.{}_power".format(prefix)]["attributes"]["unit_of_measurement"] == "W"
    assert entities["sensor.{}_session_energy".format(prefix)]["state"] == 4.5
    assert entities["sensor.{}_session_energy".format(prefix)]["attributes"]["state_class"] == "total_increasing"
    assert entities["binary_sensor.{}_connected".format(prefix)]["state"] == "on"
    assert entities["binary_sensor.{}_plugged".format(prefix)]["state"] == "on"
    assert entities["binary_sensor.{}_charging".format(prefix)]["state"] == "on"
    assert entities["switch.{}_charging".format(prefix)]["state"] == "on"
    number = entities["number.{}_max_charging_current".format(prefix)]
    assert number["state"] == 32 and number["attributes"]["min"] == 6 and number["attributes"]["max"] == 32 and number["attributes"]["step"] == 1
    select = entities["select.{}_charge_mode".format(prefix)]
    assert select["state"] == "boost" and select["attributes"]["options"] == ["boost", "eco", "super_eco"]
    assert "Driveway" in status["attributes"]["friendly_name"] and "Driveway" in number["attributes"]["friendly_name"]
    assert "switch.predbat_hypervolt_control" not in entities
    print("  ✓ One charger publishes the expected entities")


def test_publishes_two_chargers():
    """Each charger gets its own entities, in car order; a released charger's switch is off."""
    other = str(int("b" * 16, 16))
    component = _make_component([HypervoltCharger(other, release_state="released", pilot_status="B", last_message=time.time()), HypervoltCharger(V3_ID, release_state="default", pilot_status="A", last_message=time.time())])
    assert run_async(component.run(0, True)) is True
    entities = component.base.entities
    assert entities["switch.predbat_hypervolt_{}_charging".format(other)]["state"] == "off"
    assert entities["sensor.predbat_hypervolt_{}_status".format(other)]["state"] == "stopped"
    assert entities["binary_sensor.predbat_hypervolt_{}_connected".format(V3_ID)]["state"] == "off"
    assert [charger.charger_id for charger in component.ordered_chargers()] == sorted([V3_ID, other], key=int)
    print("  ✓ Two chargers publish separately")


def test_update_success_only_when_fresh():
    """Success is stamped only while at least one charger is fresh."""
    component = _make_component()
    run_async(component.run(0, True))
    stamped = component.last_success_timestamp
    assert stamped is not None
    component.transport.chargers[V3_ID].last_message = time.time() - 10 * 60
    component.last_success_timestamp = None
    assert run_async(component.run(60, False)) is False
    assert component.last_success_timestamp is None
    assert component.base.entities["sensor.predbat_hypervolt_{}_status".format(V3_ID)]["attributes"]["stale"] is True
    print("  ✓ Success only with fresh data")


def test_final_closes_transport():
    """final() closes the transport."""
    component = _make_component()
    run_async(component.run(0, True))
    run_async(component.final())
    assert component.transport.count("close") == 1
    print("  ✓ final() closes the transport")


def _started_component(chargers=None, **overrides):
    """A component that has completed its first run, with the call log cleared."""
    component = _make_component(chargers, **overrides)
    assert run_async(component.run(0, True)) is True
    component.transport.calls.clear()
    return component


def _requests(component):
    """The commands sent, as (charger id, method, params)."""
    return [call[1:] for call in component.transport.calls if call[0] == "request"]


SWITCH = "switch.predbat_hypervolt_{}_charging".format(V3_ID)
NUMBER = "number.predbat_hypervolt_{}_max_charging_current".format(V3_ID)
SELECT = "select.predbat_hypervolt_{}_charge_mode".format(V3_ID)


def test_controls_queue_rather_than_call():
    """An event is queued and sent on the next run, not from the event handler."""
    component = _started_component()
    run_async(component.switch_event(SWITCH, "turn_off"))
    assert _requests(component) == []
    run_async(component.run(60, False))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
    print("  ✓ Controls are queued for the run loop")


def test_switch_charging():
    """The charge switch sends release false to charge and release true to stop."""
    component = _started_component()
    run_async(component.switch_event(SWITCH, "turn_on"))
    run_async(component.process_events())
    run_async(component.switch_event(SWITCH, "turn_off"))
    run_async(component.switch_event(SWITCH, "toggle"))
    run_async(component.run(60, False))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False}), (V3_ID, "sync.apply", {"release": True})]
    print("  ✓ Charge switch")


def test_number_current_clamps_and_ignores_junk():
    """The current is sent in milliamps, clamped to 6-32 A; junk is ignored."""
    component = _started_component()
    for value in ("16", 40, 3, "abc", None):
        run_async(component.number_event(NUMBER, value))
    run_async(component.run(60, False))
    assert _requests(component) == [(V3_ID, "sync.apply", {"max_current": 16000}), (V3_ID, "sync.apply", {"max_current": 32000}), (V3_ID, "sync.apply", {"max_current": 6000})]
    assert _logged(component, "ignoring charging current 'abc'")
    print("  ✓ Current is clamped and junk ignored")


def test_select_charge_mode_by_api_version():
    """The mode goes by plugncharge.set on the V3 API and sync.apply on the V2 API; unknown or unsupported modes are ignored."""
    component = _started_component()
    for value in ("eco", "turbo", "super_eco_battery_safe"):
        run_async(component.select_event(SELECT, value))
    run_async(component.run(60, False))
    assert _requests(component) == [(V3_ID, "plugncharge.set", {"mode": "eco"})]

    component = _started_component([HypervoltCharger(V2_ID, api_version=2, features=["home-battery-drain-prevention"], last_message=time.time())])
    run_async(component.select_event("select.predbat_hypervolt_{}_charge_mode".format(V2_ID), "super_eco_battery_safe"))
    run_async(component.run(60, False))
    assert _requests(component) == [(V2_ID, "sync.apply", {"solar_mode": "super_eco_battery_safe"})]
    print("  ✓ Charge mode by API version")


def test_control_refused_logged_with_reason():
    """A refused command is logged with Hypervolt's reason and the run still succeeds."""
    component = _started_component()
    component.transport.errors["request"] = HypervoltRefusedError("charger refused sync.apply: 409 Concurrent modifications invalidated this request")
    run_async(component.switch_event(SWITCH, "turn_off"))
    assert run_async(component.run(60, False)) is True
    assert any(message.startswith("Warn: hypervolt:") and "409 Concurrent" in message for message in component.log_messages)
    assert component.queued_events == []
    print("  ✓ Refused command logged with the reason")


def test_charger_for_entity_requires_whole_id():
    """A charger id that is a prefix of another does not claim its entities."""
    component = _started_component([HypervoltCharger("12", last_message=time.time()), HypervoltCharger("123", last_message=time.time())])
    assert component.charger_for_entity("switch.predbat_hypervolt_123_charging").charger_id == "123"
    assert component.charger_for_entity("switch.predbat_hypervolt_12_charging").charger_id == "12"
    assert component.charger_for_entity("switch.predbat_hypervolt_1_charging") is None
    print("  ✓ Entities match whole charger ids")


OTHER_ID = str(int("b" * 16, 16))


def _two_chargers():
    """Two fresh V3 chargers, listed in reverse id order."""
    return [HypervoltCharger(OTHER_ID, api_version=3, last_message=time.time()), HypervoltCharger(V3_ID, api_version=3, last_message=time.time())]


def test_automatic_config_two_chargers():
    """Each argument is a per-car list in charger id order, and num_cars is raised to match."""
    component = _make_component(_two_chargers())
    run_async(component.run(0, True))
    args = component.base.args
    first, second = sorted([V3_ID, OTHER_ID], key=int)
    for key, kind, suffix in (("car_charging_energy", "sensor", "session_energy"), ("car_charging_planned", "binary_sensor", "connected"), ("car_charging_plugged", "binary_sensor", "plugged"), ("car_charging_power", "sensor", "power"), ("car_charging_now", "sensor", "power")):
        assert args[key] == ["{}.predbat_hypervolt_{}_{}".format(kind, first, suffix), "{}.predbat_hypervolt_{}_{}".format(kind, second, suffix)], (key, args[key])
    assert args["num_cars"] == 2
    assert "car_charging_soc" not in args
    print("  ✓ Automatic configuration wires per-car lists")


def test_automatic_config_keeps_user_values():
    """A user's car_charging_now is kept, and a larger num_cars is not reduced."""
    component = _make_component()
    component.base.args_from_apps_yaml = {"car_charging_now": ["binary_sensor.my_car_charging"]}
    component.base.apps_yaml_override_warned = set()
    component.base.args["car_charging_now"] = ["binary_sensor.my_car_charging"]
    component.base.args["num_cars"] = 3
    run_async(component.run(0, True))
    assert component.base.args["car_charging_now"] == ["binary_sensor.my_car_charging"]
    assert component.base.args["num_cars"] == 3
    print("  ✓ User values kept")


def test_automatic_config_disabled():
    """With hypervolt_automatic off nothing is wired."""
    component = _make_component(automatic=False)
    run_async(component.run(0, True))
    assert "car_charging_energy" not in component.base.args and "num_cars" not in component.base.args
    print("  ✓ Automatic configuration off wires nothing")


def test_automatic_config_runs_once_per_order():
    """A later run does not put a changed value back; a charger added later wires once more."""
    component = _make_component()
    run_async(component.run(0, True))
    component.base.args["car_charging_energy"] = ["sensor.something_else"]
    run_async(component.run(60, False))
    assert component.base.args["car_charging_energy"] == ["sensor.something_else"]
    component.transport.chargers[OTHER_ID] = HypervoltCharger(OTHER_ID, last_message=time.time())
    component.transport.listed.append(OTHER_ID)
    run_async(component.run(CHARGER_LIST_SECONDS, False))
    assert len(component.base.args["car_charging_energy"]) == 2 and component.base.args["num_cars"] == 2
    print("  ✓ Automatic configuration runs once per car order")


def test_automatic_config_api_2_info():
    """A V2 API charger is wired, with one Info line pointing at the plug-in guidance."""
    component = _make_component([HypervoltCharger(V2_ID, api_version=2, last_message=time.time())])
    run_async(component.run(0, True))
    run_async(component.run(60, False))
    infos = [message for message in component.log_messages if message.startswith("Info: hypervolt:") and "docs/ev-chargers.md" in message]
    assert len(infos) == 1, component.log_messages
    assert component.base.args["car_charging_planned"] == ["binary_sensor.predbat_hypervolt_{}_connected".format(V2_ID)]
    print("  ✓ V2 API charger wired with a pointer to the guidance")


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
    """Minimal in-memory stand-in for the Storage component; saves go into a shared log when one is given."""

    def __init__(self, log=None):
        """Start empty."""
        self.data = {}
        self.log = log
        self.fail_loads = 0

    async def save(self, module, filename, data, **kwargs):
        """Store a document."""
        if self.log is not None:
            self.log.append(("save", data))
        self.data[(module, filename)] = data

    async def load(self, module, filename):
        """Return a stored document, or None; raise while fail_loads is above zero."""
        if self.fail_loads > 0:
            self.fail_loads -= 1
            raise OSError("storage not ready")
        return self.data.get((module, filename))


class _Components:
    """Stand-in for the component registry, serving only the storage component."""

    def __init__(self, storage):
        """Hold the storage stand-in to serve."""
        self.storage = storage

    def get_component(self, name):
        """Return the storage stand-in, and nothing else."""
        return self.storage if name == "storage" else None


def _charger(charger_id=V3_ID, **fields):
    """A fresh V3 charger record with the given fields."""
    fields.setdefault("api_version", 3)
    fields.setdefault("last_message", time.time())
    return HypervoltCharger(charger_id, **fields)


def _control_component(plans, chargers=None, storage=None, **overrides):
    """A component with control on, chargers loaded and car plans published; tests call control_tick() with a fixed clock."""
    overrides.setdefault("hypervolt_control", True)
    component = _make_component(chargers if chargers is not None else [_charger(release_state="default", pilot_status="B")], **overrides)
    component.local_tz = CONTROL_TZ
    component.base.local_tz = CONTROL_TZ
    if storage is not None:
        component.base.components = _Components(storage)
    for car_n, windows in plans.items():
        postfix = "" if car_n == 0 else "_{}".format(car_n)
        component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot" + postfix, "off", {"planned": windows})
    run_async(component.load_control_state())
    component.enable_control()
    component.update_car_order(component.transport.chargers)
    component.transport.calls = []
    return component


def _publish_fresh_hypervolt_plan(component):
    """Supply a valid planning run newer than the explicit binding."""
    component.base.plan_valid = True
    component.base.plan_last_updated = CONTROL_NOW + datetime.timedelta(minutes=5)


def _scheduled_hypervolt(charger=None, storage=None):
    """Build a stopped component that must discover its charger and bind Car 1 on startup."""
    component = _make_component([charger or _charger(release_state="default", pilot_status="C", charging=True)], hypervolt_control=True, hypervolt_car_index=1)
    component.local_tz = component.base.local_tz = CONTROL_TZ
    if storage is not None:
        component.base.components = _Components(storage)
    component.base.args["octopus_intelligent_slot"] = ["binary_sensor.edf_vw_dispatch"]
    component.base.set_state_wrapper("binary_sensor.edf_vw_dispatch", "on", {"is_charger": False})
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "on", {"planned": PLAN_INSIDE})
    return component


def _run_hypervolt_schedule(component, until, on_advance=None):
    """Run the real scheduler on a virtual clock, exposing when each sleep ends."""
    elapsed = 0
    start = CONTROL_NOW + datetime.timedelta(minutes=4, seconds=40)

    async def advance(seconds):
        """Advance time through a scheduler sleep or the final shutdown wait."""
        nonlocal elapsed
        elapsed += seconds
        if on_advance is not None:
            on_advance(elapsed)
        if elapsed >= until:
            component.api_stop = True

    with patch("asyncio.sleep", side_effect=advance), patch.object(HypervoltAPI, "now_utc_exact", new_callable=PropertyMock, side_effect=lambda: start + datetime.timedelta(seconds=elapsed)):
        run_async(component.start())


def test_hypervolt_minute_stop_cancellation():
    """Run the minute scheduler through a blocked save, an external pause and a newly eligible slot."""
    component = _scheduled_hypervolt(storage=_Storage())
    charger = component.transport.chargers[V3_ID]
    slot = "binary_sensor.predbat_car_charging_slot_1"
    elapsed = 0
    ticks = []
    save = component.storage.save
    tick = component.control_tick
    timeout = component.run_timeout

    async def blocked_save(module, name, data):
        """Interrupt the first STOP after the pending marker has been written."""
        saved = await save(module, name, data)
        if elapsed == 60 and data.get("pending_stops"):
            await asyncio.Event().wait()
        return saved

    async def observe(now):
        """Count actual control entries separately from the scheduler's five-second sleeps."""
        ticks.append(elapsed)
        await tick(now)

    def advance(seconds):
        """Report an external pause before retry and then restore the charging window."""
        nonlocal elapsed
        elapsed = seconds
        if seconds == 20:
            _publish_fresh_hypervolt_plan(component)
            component.base.set_state_wrapper(slot, "off", {"planned": PLAN_OUTSIDE})
            component.run_timeout = 0.25
        elif seconds == 65:
            component.run_timeout = timeout
            apply_snapshot(charger, {"release_state": "released"})
            charger.charging, charger.pilot_status = False, "B"
        elif seconds == 125:
            component.base.set_state_wrapper(slot, "on", {"planned": PLAN_INSIDE})

    with patch.object(component.storage, "save", side_effect=blocked_save), patch.object(component, "control_tick", side_effect=observe):
        _run_hypervolt_schedule(component, 185, advance)
    assert ticks == [0, 60, 120, 180], ticks
    assert sum("run() exceeded" in message for message in component.log_messages) == 1
    assert component.charger_control_should_charge(1, CONTROL_NOW + datetime.timedelta(minutes=8))
    assert _requests(component) == []
    assert component.uncertain_stops == {V3_ID}


def test_explicit_car_wiring_and_control():
    """Car 1 follows its own fresh plan while Car 0 keeps its EDF dispatch and sensors."""
    charger = _charger(release_state="released", pilot_status="B")
    store = _Storage()
    store.data[(HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)] = {"released": [V3_ID], "held_cars": {V3_ID: 1}}
    component = _control_component({0: PLAN_INSIDE, 1: PLAN_INSIDE}, [charger], storage=store, hypervolt_car_index=1)
    args = component.base.args
    args["octopus_intelligent_slot"] = ["binary_sensor.edf_vw_dispatch"]
    args["car_charging_energy"] = "sensor.vw_energy"
    args["car_charging_now"] = ["binary_sensor.vw_charging", "binary_sensor.audi_charging"]
    component.base.args_from_apps_yaml = {"car_charging_now": list(args["car_charging_now"])}
    component.base.set_state_wrapper("binary_sensor.edf_vw_dispatch", "on", {"is_charger": False})

    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [], "A plan retained from before the assignment must not start the charger"
    assert args["num_cars"] == 2
    assert args["octopus_intelligent_slot"] == ["binary_sensor.edf_vw_dispatch"]
    assert args["car_charging_energy"] == ["sensor.vw_energy", f"sensor.predbat_hypervolt_{V3_ID}_session_energy"]
    assert args["car_charging_power"] == [None, f"sensor.predbat_hypervolt_{V3_ID}_power"]
    assert args["car_charging_planned"] == [None, f"binary_sensor.predbat_hypervolt_{V3_ID}_connected"]
    assert args["car_charging_plugged"] == [None, f"binary_sensor.predbat_hypervolt_{V3_ID}_plugged"]
    assert args["car_charging_now"] == ["binary_sensor.vw_charging", "binary_sensor.audi_charging"]
    assert component.base.update_pending

    _publish_fresh_hypervolt_plan(component)
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "off", {})
    run_async(component.control_tick(CONTROL_NOW + datetime.timedelta(minutes=5)))
    assert _requests(component) == [], "Car 0's live plan is no substitute for a missing Car 1 plan"
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "off", {"planned": PLAN_INSIDE})
    run_async(component.control_tick(CONTROL_NOW + datetime.timedelta(minutes=5)))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    assert set(component.charger_control_windows) == {1}
    assert args["octopus_intelligent_slot"] == ["binary_sensor.edf_vw_dispatch"]

    charger.release_state = "default"
    component.transport.calls.clear()
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "off", {"planned": PLAN_OUTSIDE})
    run_async(component.control_tick(CONTROL_NOW + datetime.timedelta(minutes=6)))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})], "EDF's active dispatch must not keep the Audi charging"


def test_explicit_car_rejects_unsafe_assignments():
    """An invalid, ambiguous or occupied index sends no command and writes no sensor bindings."""
    cases = [
        ({"hypervolt_car_index": value}, {}, None)
        for value in (-1, 8, True, 1.0, "1", [1])
    ] + [
        ({"hypervolt_car_index": 1, "automatic": False}, {}, None),
        ({"hypervolt_car_index": 1}, {}, _two_chargers()),
        ({"hypervolt_car_index": 1}, {"octopus_intelligent_slot": ["binary_sensor.edf_vw_dispatch", "binary_sensor.edf_other_dispatch"]}, None),
        ({"hypervolt_car_index": 1}, {"car_charging_power": [None, "sensor.other_charger_power"]}, None),
        ({"hypervolt_car_index": 1}, {"car_charging_power": [f"sensor.predbat_hypervolt_{V3_ID}_power"]}, None),
    ]
    for options, args, chargers in cases:
        component = _control_component({0: PLAN_INSIDE, 1: PLAN_INSIDE}, chargers, **options)
        component.base.args.update(args)
        component.base.args["car_charging_cancel_for_export"] = True
        before = dict(component.base.args)
        component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "off", {"planned": PLAN_INSIDE, "cancelled_for_export": PLAN_INSIDE})
        _publish_fresh_hypervolt_plan(component)
        run_async(component.control_tick(CONTROL_NOW))
        assert _requests(component) == [], (options, args)
        assert component.base.args == before
        assert component.charger_control_assignments() == []
        assert _logged(component, "Automatic wiring and charger control are suspended")


def test_explicit_car_cancellation_and_reassignment():
    """Pause only for the assigned car and hand back a saved hold for a previous assignment."""
    storage = _Storage()
    charger = _charger(release_state="default", pilot_status="C")
    component = _control_component({}, [charger], storage=storage, hypervolt_control=False, hypervolt_car_index=1)
    component.base.args["car_charging_cancel_for_export"] = True
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot", "off", {"planned": [], "cancelled_for_export": PLAN_INSIDE})
    run_async(component.control_tick(CONTROL_NOW))
    _publish_fresh_hypervolt_plan(component)
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    run_async(component.control_tick(now))
    assert _requests(component) == [] and component.charger_control_force_holds == {}
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "off", {"planned": [], "cancelled_for_export": PLAN_INSIDE})
    run_async(component.control_tick(now))
    run_async(component.control_tick(now))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
    charger.release_state = "released"
    run_async(component.control_tick(now))
    assert set(component.base.car_force_hold_until) == {1}

    restarted = _control_component({}, [charger], storage=storage, hypervolt_control=False, hypervolt_car_index=2)
    restarted.base.args["car_charging_cancel_for_export"] = True
    restarted.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_2", "off", {"planned": [], "cancelled_for_export": PLAN_OUTSIDE})
    run_async(restarted.control_tick(CONTROL_NOW))
    assert _requests(restarted) == []
    _publish_fresh_hypervolt_plan(restarted)
    run_async(restarted.control_tick(now))
    assert _requests(restarted) == [(V3_ID, "sync.apply", {"release": False})]
    charger.release_state = "default"
    run_async(restarted.control_tick(now))
    assert restarted.charger_control_force_holds == {}
    assert restarted.base.car_force_hold_until == {}


def test_explicit_car_late_dispatch_conflict():
    """Hand back a Predbat stop on conflict, retrying a failed release even after the conflict clears."""
    charger = _charger(release_state="default", pilot_status="C")
    storage = _Storage()
    component = _control_component({1: PLAN_OUTSIDE}, [charger], storage=storage, hypervolt_car_index=1)
    run_async(component.control_tick(CONTROL_NOW))
    _publish_fresh_hypervolt_plan(component)
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    run_async(component.control_tick(now))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
    assert component.released_by_predbat == {V3_ID}
    charger.release_state = "released"

    args = component.base.args
    args["octopus_intelligent_slot"] = ["binary_sensor.edf_vw_dispatch", "binary_sensor.edf_second_dispatch"]
    component.base.set_state_wrapper("binary_sensor.edf_second_dispatch", "off", {"is_charger": False})
    component.transport.calls.clear()
    component.transport.errors["request"] = HypervoltApiError("temporary failure")
    run_async(component.control_tick(now))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    assert component.charger_control_assignments() == []
    assert component.released_by_predbat == {V3_ID}
    assert _logged(component, "car 1 is already assigned")

    # The old stop is still owed when the conflict disappears, even before the replacement plan is ready.
    args["octopus_intelligent_slot"].pop()
    component.transport.calls.clear()
    run_async(component.control_tick(now))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    assert component.released_by_predbat == set()
    assert storage.data[(HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)]["released"] == []
    charger.release_state = "default"
    component.transport.calls.clear()
    run_async(component.control_tick(now))
    assert _requests(component) == []


def _tick_at(component, when):
    """Use one clock for the control tick and the decision immediately before a vendor write."""
    with patch.object(HypervoltAPI, "now_utc_exact", new_callable=PropertyMock, return_value=when):
        run_async(component.control_tick(when))


def _set_supplier_dispatch(component, car, start, end, *, active=True):
    """Publish a charger-led supplier dispatch on one car through the HA fixture."""
    sensor = "binary_sensor.supplier_charger_dispatch"
    component.base.args["octopus_intelligent_slot"] = [None] * car + [sensor]
    slots = [{"start": start.isoformat(), "end": end.isoformat(), "charge_in_kwh": 2}] if active else []
    component.base.set_state_wrapper(sensor, "on" if active else "off", {"is_charger": True, "planned_dispatches": slots})


def test_explicit_supplier_hand_back_waits_for_dispatch():
    """A late supplier assignment retains an owned stop until a real dispatch begins."""
    charger = _charger(release_state="default", pilot_status="C", charging=True)
    store = _Storage()
    component = _control_component({1: PLAN_OUTSIDE}, [charger], storage=store, hypervolt_car_index=1)
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    end = now + datetime.timedelta(minutes=15)
    _tick_at(component, CONTROL_NOW)
    _publish_fresh_hypervolt_plan(component)
    _tick_at(component, now)
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
    charger.release_state = "released"
    charger.charging = False
    _tick_at(component, now)
    assert not component.pending_stops and component.released_by_predbat == {V3_ID}
    component.transport.calls.clear()
    _set_supplier_dispatch(component, 1, now, end, active=False)
    _tick_at(component, now)
    assert _requests(component) == []
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    assert store.data[key]["released"] == [V3_ID]
    assert store.data[key]["held_cars"] == {V3_ID: 1}

    restarted = _control_component({1: []}, [charger], storage=store, hypervolt_car_index=1)
    _set_supplier_dispatch(restarted, 1, now, end)
    _tick_at(restarted, now)
    assert _requests(restarted) == [(V3_ID, "sync.apply", {"release": False})]
    assert store.data[key]["released"] == []


def test_explicit_stop_survives_delayed_telemetry_and_restart():
    """A timed out stop may still apply after restart and after the supplier has claimed the index."""
    for failed_reply in (False, True):
        charger = _charger(release_state="default", pilot_status="C", charging=True)
        store = _Storage()
        key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
        now = CONTROL_NOW + datetime.timedelta(minutes=5)
        end = now + datetime.timedelta(minutes=10)
        component = _control_component({1: PLAN_OUTSIDE}, [charger], storage=store, hypervolt_car_index=1)
        _tick_at(component, CONTROL_NOW)
        _publish_fresh_hypervolt_plan(component)
        if failed_reply:
            component.transport.errors["request"] = HypervoltTimeoutError("stop reply lost")
        _tick_at(component, now)
        assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]

        # A new process can still see only the old release state. A session update is not a release-state report.
        restarted = _control_component({1: []}, [charger], storage=store, hypervolt_car_index=1)
        _set_supplier_dispatch(restarted, 1, now, end, active=False)
        apply_session(charger, {"charging": True})
        _tick_at(restarted, now)
        assert _requests(restarted) == []
        assert store.data[key]["released"] == [V3_ID]
        apply_snapshot(charger, {"release_state": "released"})
        _tick_at(restarted, now)
        assert _requests(restarted) == []
        _set_supplier_dispatch(restarted, 1, now, end)
        _tick_at(restarted, now)
        assert not _requests(restarted) and restarted.uncertain_stops == {V3_ID}
        assert store.data[key]["pending_stops"] == [V3_ID]
        run_async(restarted.switch_event(SWITCH, "turn_on"))
        run_async(restarted.process_events())
        assert not _requests(restarted) and restarted.uncertain_stops == {V3_ID}
        restarted.base.args.pop("octopus_intelligent_slot")
        apply_session(charger, {"charging": False})
        run_async(restarted.switch_event(SWITCH, "turn_on"))
        run_async(restarted.process_events())
        assert _requests(restarted) == [(V3_ID, "sync.apply", {"release": False})]
        assert store.data[key]["released"] == []


def test_explicit_normal_settlement_waits_for_stop_confirmation():
    """A start window cannot erase an in-flight stop merely because the previous snapshot still says default."""
    charger = _charger(release_state="default", pilot_status="C", charging=True)
    store = _Storage()
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    component = _control_component({1: PLAN_OUTSIDE}, [charger], storage=store, hypervolt_car_index=1)
    _tick_at(component, CONTROL_NOW)
    _publish_fresh_hypervolt_plan(component)
    _tick_at(component, now)
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
    component.transport.calls.clear()
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "off", {"planned": PLAN_INSIDE})
    _tick_at(component, now)
    assert _requests(component) == []
    assert store.data[key]["pending_stops"] == [V3_ID]
    apply_snapshot(charger, {"release_state": "released"})
    _tick_at(component, now)
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    assert store.data[key]["released"] == []


def test_explicit_plan_preserves_manual_pause():
    """A manually paused charger stays paused through an eligible Audi slot and a component restart."""
    charger = _charger(release_state="released", pilot_status="C")
    store = _Storage()
    component = _control_component({1: PLAN_INSIDE}, [charger], storage=store, hypervolt_car_index=1)
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    _tick_at(component, CONTROL_NOW)
    _publish_fresh_hypervolt_plan(component)
    _tick_at(component, now)
    assert _requests(component) == []
    assert component.released_by_predbat == set()
    apply_snapshot(charger, {"release_state": "default"})
    _tick_at(component, now)
    assert _requests(component) == []


def test_explicit_read_only_blocks_held_and_manual_writes():
    """Read-only wiring can run while an owned stop stays pending and no charging switch writes go out."""
    store = _Storage()
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    store.data[key] = {"released": [V3_ID], "held_cars": {V3_ID: 1}, "control_enabled": True}
    charger = _charger(release_state="released", pilot_status="C")
    component = _control_component({1: PLAN_INSIDE}, [charger], storage=store, hypervolt_car_index=1)
    component.base.args["set_read_only"] = True
    _tick_at(component, CONTROL_NOW)
    _publish_fresh_hypervolt_plan(component)
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    _tick_at(component, now)
    run_async(component.switch_event(f"switch.predbat_hypervolt_{V3_ID}_charging", "turn_on"))
    run_async(component.process_events())
    assert _requests(component) == []
    assert store.data[key]["released"] == [V3_ID]
    component.base.args["set_read_only"] = False
    _tick_at(component, now)
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]


def test_explicit_car_keeps_configured_monitoring_sensors():
    """Keep the VW Shelly and Audi MQTT history while Hypervolt provides Audi's connected and plugged-in state."""
    component = _control_component({}, hypervolt_car_index=1)
    monitoring = {"car_charging_energy": ["sensor.vw_shelly_energy", "sensor.audi_mqtt_energy"], "car_charging_now": ["sensor.vw_shelly_power", "sensor.audi_mqtt_power"]}
    component.base.args.update(monitoring)
    component.base.args_from_apps_yaml.update(monitoring)
    _tick_at(component, CONTROL_NOW)
    assert component.base.args["car_charging_energy"] == monitoring["car_charging_energy"]
    assert component.base.args["car_charging_now"] == monitoring["car_charging_now"]
    assert component.base.args["car_charging_planned"] == [None, f"binary_sensor.predbat_hypervolt_{V3_ID}_connected"]
    assert component.base.args["car_charging_plugged"] == [None, f"binary_sensor.predbat_hypervolt_{V3_ID}_plugged"]
    assert component.charger_control_assignments()[0][:2] == (1, V3_ID)


def test_explicit_car_ct_power_keeps_control_on_assigned_hardware():
    """A CT monitors Car 1 while the mapped charger starts and stops only on that car's plan."""
    store = _Storage()
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    store.data[key] = {"released": [V3_ID], "held_cars": {V3_ID: 1}}
    charger = _charger(release_state="released", pilot_status="B")
    component = _control_component({0: PLAN_INSIDE, 1: PLAN_OUTSIDE}, [charger], storage=store, hypervolt_car_index=1)
    power = ["sensor.vw_shelly_power", "sensor.audi_ct_power"]
    component.base.args["car_charging_power"] = power
    component.base.args_from_apps_yaml["car_charging_power"] = list(power)
    component.base.args["octopus_intelligent_slot"] = ["binary_sensor.edf_vw_dispatch"]
    _tick_at(component, CONTROL_NOW)
    assert component.charger_control_assignments() == [(1, V3_ID, charger)]
    assert component.base.args["car_charging_power"] == power
    assert component.base.args["car_charging_now"][1] == f"sensor.predbat_hypervolt_{V3_ID}_power"
    assert _requests(component) == []

    _publish_fresh_hypervolt_plan(component)
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    _tick_at(component, now)
    assert _requests(component) == [], "The VW-only slot cannot start the Hypervolt"
    sensor = "binary_sensor.predbat_car_charging_slot_1"
    component.base.set_state_wrapper(sensor, "off", {"planned": PLAN_INSIDE})
    _tick_at(component, now)
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    charger.release_state = "default"
    component.base.set_state_wrapper(sensor, "off", {"planned": PLAN_OUTSIDE})
    _tick_at(component, now)
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False}), (V3_ID, "sync.apply", {"release": True})]
    assert component.base.args["car_charging_power"] == power


def test_explicit_car_ct_power_combines_watts_and_kilowatts(my_predbat):
    """Predbat reads the configured CT in either unit without counting Hypervolt's own power twice."""
    for field in ("energy", "power", "planned", "plugged", "now"):
        my_predbat.args.pop(f"car_charging_{field}", None)
    shelly, ct = "sensor.vw_shelly_power", "sensor.audi_ct_power"
    my_predbat.args["car_charging_power"] = [shelly, ct]
    my_predbat.args_from_apps_yaml = {"car_charging_power": [shelly, ct]}
    component = HypervoltAPI(my_predbat, username="fixture@example.invalid", password="fixture", hypervolt_car_index=1)
    component.transport = _StubTransport([_charger()])
    component.update_car_order([V3_ID])
    component.configure_explicit_car(CONTROL_NOW)
    assert component.charger_control_plan_indices() == [1]
    assert my_predbat.args["car_charging_power"] == [shelly, ct]
    my_predbat.set_state_wrapper(f"sensor.predbat_hypervolt_{V3_ID}_power", "9999", {"unit_of_measurement": "W"})
    for vw, vw_unit, audi, audi_unit, expected in (("2316", "W", "0.0046", "kW", 2320.6), ("2.316", "kW", "4.6", "W", 2320.6), ("0", "W", "7.05", "kW", 7050)):
        my_predbat.set_state_wrapper(shelly, vw, {"unit_of_measurement": vw_unit})
        my_predbat.set_state_wrapper(ct, audi, {"unit_of_measurement": audi_unit})
        my_predbat.update_car_charging_power()
        assert my_predbat.car_charging_power_configured
        assert abs(my_predbat.car_charging_power - expected) < 0.001


def test_explicit_car_ct_power_keeps_wiring_guards():
    """Blank power uses automatic wiring and a CT cannot mask a conflicting native sensor."""
    native = f"sensor.predbat_hypervolt_{V3_ID}_power"
    blank = _control_component({}, hypervolt_car_index=1)
    blank.base.args["car_charging_power"] = ["sensor.vw_shelly_power", ""]
    blank.base.args_from_apps_yaml["car_charging_power"] = list(blank.base.args["car_charging_power"])
    _tick_at(blank, CONTROL_NOW)
    assert blank.base.args["car_charging_power"] == ["sensor.vw_shelly_power", native]

    conflict = _control_component({1: PLAN_INSIDE}, hypervolt_car_index=1)
    conflict.base.args["car_charging_power"] = [native, "sensor.audi_ct_power"]
    conflict.base.args_from_apps_yaml["car_charging_power"] = list(conflict.base.args["car_charging_power"])
    _tick_at(conflict, CONTROL_NOW)
    assert _logged(conflict, "car_charging_power already uses this charger at another car index")
    assert conflict.charger_control_assignments() == []
    assert _requests(conflict) == []


def test_explicit_ownership_requires_writable_storage():
    """Do not send a stop that Predbat cannot recover or overwrite an unread ownership record."""
    store = _Storage()
    store.fail_loads = 1
    charger = _charger(release_state="default", pilot_status="C", charging=True)
    component = _control_component({1: PLAN_OUTSIDE}, [charger], storage=store, hypervolt_car_index=1)
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    _tick_at(component, CONTROL_NOW)
    _publish_fresh_hypervolt_plan(component)
    _tick_at(component, now)
    assert _requests(component) == [] and store.data == {}
    run_async(component.load_control_state())
    with patch.object(store, "save", new=AsyncMock(return_value=False)):
        _tick_at(component, now)
    assert _requests(component) == [] and store.data == {}
    _tick_at(component, now)
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]


def _manual_hypervolt_switch(component, service):
    """Dispatch the real queued user action, including transport error handling."""
    run_async(component.switch_event(SWITCH, service))
    run_async(component.process_events())


def test_manual_pause_late_permission():
    """Unrelated session updates and a changed plan cannot transfer a user's pause to Predbat."""
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    for reply in (None, HypervoltTimeoutError("no acknowledgement"), HypervoltApiError("lost connection after send")):
        storage = _Storage()
        charger = _charger(release_state="default", pilot_status="C", charging=True)
        component = _control_component({1: PLAN_OUTSIDE}, [charger], storage=storage, hypervolt_car_index=1)
        _tick_at(component, CONTROL_NOW)
        _publish_fresh_hypervolt_plan(component)
        component.transport.errors["request"] = reply
        _manual_hypervolt_switch(component, "turn_off")
        for delay in (0, 60, 120):
            apply_session(charger, {"charging": False})
            apply_snapshot(charger, {"max_current": 15000})
            _tick_at(component, now + datetime.timedelta(seconds=delay))
        apply_snapshot(charger, {"release_state": "released"})
        _tick_at(component, now + datetime.timedelta(seconds=130))
        component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "on", {"planned": PLAN_INSIDE})
        _tick_at(component, now + datetime.timedelta(minutes=3))
        assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})], (reply, _requests(component))
        assert not component.released_by_predbat and not component.pending_stops
        for _ in range(2):
            component = _control_component({1: PLAN_INSIDE}, [charger], storage=storage, hypervolt_car_index=1)
            _tick_at(component, CONTROL_NOW)
            _publish_fresh_hypervolt_plan(component)
            _tick_at(component, now)
            assert not _requests(component)
        component.transport.errors["request"] = HypervoltTimeoutError("resume reply lost")
        _manual_hypervolt_switch(component, "turn_on")
        assert component.manual_pauses == {V3_ID}
        _manual_hypervolt_switch(component, "turn_on")
        assert not component.manual_pauses
        apply_snapshot(charger, {"release_state": "default"})
        component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "off", {"planned": []})
        _tick_at(component, now)
        assert component.released_by_predbat == {V3_ID}
        assert _requests(component)[-1][2] == {"release": True}


def test_manual_pause_definite_failure():
    """Refused, unsent or unsaved requests must not take ownership away from a previous automatic stop."""
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    for failure in ("save", "shutdown", "replace", HypervoltDisconnectedError("unsent"), HypervoltRefusedError("refused")):
        storage = _Storage()
        storage.data[key] = {"released": [V3_ID], "held_cars": {V3_ID: 1}, "pending_stops": [V3_ID]}
        charger = _charger(release_state="default", pilot_status="C")
        component = _control_component({1: PLAN_INSIDE}, [charger], storage=storage, hypervolt_car_index=1)
        save = storage.save

        async def intercept(*args):
            """Change eligibility while the write-ahead manual intent is being saved."""
            if failure == "save":
                return False
            if failure == "shutdown":
                component.api_stop = True
            if failure == "replace":
                component.transport.chargers[V3_ID] = _charger()
            return await save(*args)

        if isinstance(failure, Exception):
            component.transport.errors["request"] = failure
        with patch.object(storage, "save", side_effect=intercept):
            _manual_hypervolt_switch(component, "turn_off")
        assert len(_requests(component)) == int(isinstance(failure, Exception))
        assert component.pending_stops == component.released_by_predbat == {V3_ID}
        assert storage.data[key]["pending_stops"] == [V3_ID]
        if failure == "shutdown":
            # A successful save interrupted before delivery is not a rejection.
            assert storage.data[key]["manual_pauses"] == storage.data[key]["manual_stop_due"] == [V3_ID]
        else:
            assert not storage.data[key].get("manual_pauses") and not storage.data[key].get("manual_stop_due")
        assert not component.manual_pauses


def test_manual_pause_export_and_supplier():
    """Run an export hold to an actual stop, with and without a delayed user takeover, then restart and hand back."""
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    for manual in (True, False):
        storage = _Storage()
        charger = _charger(release_state="default", pilot_status="C", charging=True)
        component = _control_component({}, [charger], storage=storage, hypervolt_control=False, hypervolt_car_index=1)
        component.base.args["car_charging_cancel_for_export"] = True
        component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "off", {"planned": [], "cancelled_for_export": PLAN_INSIDE})
        _tick_at(component, CONTROL_NOW)
        _publish_fresh_hypervolt_plan(component)
        _tick_at(component, now)
        _tick_at(component, now + datetime.timedelta(minutes=1))
        assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
        if manual:
            _manual_hypervolt_switch(component, "turn_off")
            _tick_at(component, now + datetime.timedelta(minutes=3))
            assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})] * 2
        apply_snapshot(charger, {"release_state": "released"})
        _tick_at(component, now + datetime.timedelta(minutes=4))
        assert component.charger_control_force_holds[V3_ID]["stopped"]
        restarted = _control_component({}, [charger], storage=storage, hypervolt_control=False, hypervolt_car_index=1)
        request = restarted.transport.request

        async def acknowledge(charger_id, method, params):
            """The restored hold can hand back at startup or on the first plan. Confirm the actual wire command."""
            assert not manual and (charger_id, method, params) == (V3_ID, "sync.apply", {"release": False})
            reply = await request(charger_id, method, params)
            apply_snapshot(charger, {"release_state": "default"})
            return reply

        with patch.object(restarted.transport, "request", side_effect=acknowledge):
            _tick_at(restarted, now + datetime.timedelta(minutes=5))
            restarted.base.plan_valid = True
            restarted.base.plan_last_updated = now + datetime.timedelta(minutes=6)
            _tick_at(restarted, restarted.base.plan_last_updated)
            _tick_at(restarted, now + datetime.timedelta(minutes=7))
        assert not restarted.charger_control_force_holds
        if manual:
            _set_supplier_dispatch(restarted, 1, now, now + datetime.timedelta(minutes=30))
            _tick_at(restarted, now + datetime.timedelta(minutes=8))
            assert not _requests(restarted) and restarted.manual_pauses == {V3_ID}
        else:
            assert _requests(restarted) == [(V3_ID, "sync.apply", {"release": False})]


def test_manual_pause_interrupted_transfer():
    """An interrupted ownership transfer can leave both records. Neither a supplier nor an export may undo the user's pause."""
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    for legacy in (False, True):
        storage = _Storage()
        car = 0 if legacy else 1
        hold = {"car": car, "end": CONTROL_NOW.isoformat(), "saved": {"release_state": "default"}, "stopped": True}
        storage.data[key] = {"released": [V3_ID], "pending_stops": [V3_ID], "held_cars": {V3_ID: car}, "force_holds": {V3_ID: hold}, "manual_pauses": [V3_ID]}
        charger = _charger(release_state="released", pilot_status="B")
        for _ in range(2):
            component = _control_component({car: PLAN_INSIDE}, [charger], storage=storage, **({} if legacy else {"hypervolt_car_index": car}))
            assert not component.pending_stops and not component.released_by_predbat
            _tick_at(component, CONTROL_NOW)
            _publish_fresh_hypervolt_plan(component)
            _tick_at(component, now)
            _set_supplier_dispatch(component, car, now, now + datetime.timedelta(minutes=10))
            _tick_at(component, now)
            assert not _requests(component)
            assert storage.data[key]["released"] == [] and storage.data[key]["manual_pauses"] == [V3_ID]
            assert not storage.data[key].get("force_holds")


def test_manual_pause_hardware_and_storage():
    """The marker follows the hardware, survives a lost reply and a restart, and still permits safe unowned stops."""
    storage = _Storage()
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    charger = _charger(release_state="default", pilot_status="C")
    component = _control_component({1: PLAN_OUTSIDE}, [charger], storage=storage, hypervolt_car_index=1)
    _manual_hypervolt_switch(component, "turn_off")
    assert storage.data[key]["manual_pauses"] == [V3_ID]
    other = _charger(OTHER_ID, release_state="default", pilot_status="C")
    replacement = _control_component({1: PLAN_OUTSIDE}, [other], storage=storage, hypervolt_car_index=1)
    _tick_at(replacement, CONTROL_NOW)
    _publish_fresh_hypervolt_plan(replacement)
    _tick_at(replacement, replacement.base.plan_last_updated)
    assert _requests(replacement) == [(OTHER_ID, "sync.apply", {"release": True})]
    assert replacement.released_by_predbat == {OTHER_ID}
    apply_snapshot(charger, {"release_state": "default"})
    restarted = _control_component({1: PLAN_OUTSIDE}, [charger], storage=storage, hypervolt_car_index=1)
    _tick_at(restarted, CONTROL_NOW)
    _publish_fresh_hypervolt_plan(restarted)
    _tick_at(restarted, restarted.base.plan_last_updated)
    assert _requests(restarted) == [(V3_ID, "sync.apply", {"release": True})]
    assert V3_ID not in restarted.released_by_predbat
    apply_snapshot(charger, {"release_state": "released"})
    restarted.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "on", {"planned": PLAN_INSIDE})
    _tick_at(restarted, restarted.base.plan_last_updated)
    assert len(_requests(restarted)) == 1
    with patch.object(storage, "save", return_value=False):
        _manual_hypervolt_switch(restarted, "turn_on")
    assert restarted.control_state_dirty and storage.data[key]["manual_pauses"] == [V3_ID]
    _tick_at(restarted, restarted.base.plan_last_updated)
    assert not restarted.control_state_dirty and "manual_pauses" not in storage.data[key]


def _manual_pause_attributes(component, charger_id=V3_ID):
    """Read the published switch and check the status sensor gives the same guidance."""
    run_async(component.publish_data())
    switch = component.base.entities["switch.predbat_hypervolt_{}_charging".format(charger_id)]
    status = component.base.entities["sensor.predbat_hypervolt_{}_status".format(charger_id)]
    attrs = switch["attributes"]
    for key in ("release_state", "manual_pause_active", "manual_pause_recovery", "manual_command_error", "ownership_storage"):
        assert attrs[key] == status["attributes"][key], key
    assert switch["state"] == ("on" if attrs["release_state"] == "default" else "off")
    return attrs


def test_manual_pause_visible_recovery():
    """A vendor resume or interruption before transmission leaves a visible block until an acknowledged switch action."""
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    for car in (0, 1):
        options = {"hypervolt_car_index": car} if car else {}
        slot = "binary_sensor.predbat_car_charging_slot" + ("_1" if car else "")
        for interrupted in (False, True):
            storage = _Storage()
            charger = _charger(release_state="default", pilot_status="C")
            component = _control_component({car: PLAN_OUTSIDE}, [charger], storage=storage, **options)
            if interrupted:
                # Stop execution at the transport boundary after the real write-ahead save.
                with patch.object(component.transport, "request", side_effect=asyncio.CancelledError):
                    try:
                        _manual_hypervolt_switch(component, "turn_off")
                    except asyncio.CancelledError:
                        pass
                    else:
                        raise AssertionError("Did not reach the transport")
                assert not _requests(component)
                # Only the ledger survives, not the previous socket's snapshot wait.
                charger = _charger(release_state="default", pilot_status="C")
                component = _control_component({car: PLAN_OUTSIDE}, [charger], storage=storage, **options)
            else:
                _manual_hypervolt_switch(component, "turn_off")
                apply_snapshot(charger, {"release_state": "released"})
            assert storage.data[key]["manual_pauses"] == [V3_ID]
            if car:
                _tick_at(component, CONTROL_NOW)
                _publish_fresh_hypervolt_plan(component)
            if not interrupted:
                _tick_at(component, now)
                apply_snapshot(charger, {"release_state": "default"})  # The app allows charging again
            attrs = _manual_pause_attributes(component)
            assert attrs["release_state"] == "default" and attrs["manual_pause_active"] is True
            assert "switch.turn_on" in attrs["manual_pause_recovery"] and SWITCH in attrs["manual_pause_recovery"]
            _tick_at(component, now)
            stops = [(V3_ID, "sync.apply", {"release": True})] * (1 if interrupted else 2)
            assert _requests(component) == stops and not component.released_by_predbat
            apply_snapshot(charger, {"release_state": "released"})
            component.base.set_state_wrapper(slot, "on", {"planned": PLAN_INSIDE})
            _tick_at(component, now + datetime.timedelta(minutes=3))
            assert _requests(component) == stops
            assert _manual_pause_attributes(component)["manual_pause_active"] is True
            apply_pilot(charger, {"pilot_status": "A"})
            _tick_at(component, now + datetime.timedelta(minutes=4))
            apply_pilot(charger, {"pilot_status": "B"})
            if interrupted:
                apply_snapshot(charger, {"release_state": "default"})
            attrs = _manual_pause_attributes(component)
            assert attrs["manual_pause_active"] is True and (attrs["release_state"] == "default") == interrupted
            _manual_hypervolt_switch(component, "turn_on")
            assert _requests(component) == stops + [(V3_ID, "sync.apply", {"release": False})]
            assert not storage.data[key].get("manual_pauses")
            apply_snapshot(charger, {"release_state": "default"})
            component = _control_component({car: PLAN_OUTSIDE}, [charger], storage=storage, **options)
            attrs = _manual_pause_attributes(component)
            assert attrs["manual_pause_active"] is False and not attrs["manual_pause_recovery"]
            if car:
                _tick_at(component, CONTROL_NOW)
                _publish_fresh_hypervolt_plan(component)
            _tick_at(component, now)
            assert component.released_by_predbat == {V3_ID}
            apply_snapshot(charger, {"release_state": "released"})
            component.base.set_state_wrapper(slot, "on", {"planned": PLAN_INSIDE})
            _tick_at(component, now + datetime.timedelta(minutes=1))
            assert _requests(component) == [(V3_ID, "sync.apply", {"release": True}), (V3_ID, "sync.apply", {"release": False})]


def test_manual_switch_gate_timing():
    """An unavailable action must not become a start when the gate opens before the queue runs, or pass a newly closed gate."""
    for car in (0, 1):
        for gate in ("read-only", "ownership"):
            for blocked_at_arrival in (True, False):
                storage = _Storage()
                component = _control_component({}, [_charger(release_state="released")], storage=storage, **({"hypervolt_car_index": car} if car else {}))
                component.base.args["set_read_only"] = blocked_at_arrival and gate == "read-only"
                component.control_state_loaded = not (blocked_at_arrival and gate == "ownership")
                run_async(component.switch_event(SWITCH, "turn_on"))
                component.base.args["set_read_only"] = not blocked_at_arrival and gate == "read-only"
                component.control_state_loaded = blocked_at_arrival or gate != "ownership"
                run_async(component.process_events())
                component.base.args["set_read_only"] = False
                run_async(component.load_control_state())
                run_async(component.process_events())
                assert not _requests(component) and not component.queued_events, (car, gate, blocked_at_arrival)
                error = _manual_pause_attributes(component)["manual_command_error"]
                assert "turn_on" in error and gate in error


def test_manual_switch_rejection_visible():
    """Explain rejected pauses for this hardware only, drop them and clear the error only after a successful action."""
    for options in ({}, {"hypervolt_car_index": 1}):
        for reason in ("read-only", "ownership", "storage"):
            storage = _Storage()
            chargers = [_charger(release_state="default")] if options else [_charger(release_state="default"), _charger(OTHER_ID)]
            component = _control_component({}, chargers, storage=storage, **options)
            component.base.args["set_read_only"] = reason == "read-only"
            component.control_state_loaded = reason != "ownership"
            with patch.object(storage, "save", return_value=False) as save:
                _manual_hypervolt_switch(component, "turn_off")
                assert save.await_count == int(reason == "storage")
            attrs = _manual_pause_attributes(component)
            assert attrs["manual_pause_active"] is (None if reason == "ownership" else False)
            error = attrs["manual_command_error"]
            assert "turn_off" in error and reason in error and "not sent" in error
            if not options:
                assert not _manual_pause_attributes(component, OTHER_ID)["manual_command_error"]
            component.base.args["set_read_only"] = False
            run_async(component.load_control_state())
            run_async(component.process_events())
            assert not _requests(component) and not component.manual_pauses and not component.queued_events
            assert _manual_pause_attributes(component)["manual_command_error"] == error
            _manual_hypervolt_switch(component, "turn_off")
            assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
            assert not _manual_pause_attributes(component)["manual_command_error"]


def test_manual_resume_feedback():
    """Show uncertain outcomes separately from an acknowledged resume awaiting storage. Retry only persistence."""
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    for options in ({}, {"hypervolt_car_index": 1}):
        storage = _Storage()
        component = _control_component({}, storage=storage, **options)
        _manual_hypervolt_switch(component, "turn_off")
        for failure, reason in ((HypervoltDisconnectedError, "not sent"), (HypervoltRefusedError, "refused"), (HypervoltTimeoutError, "unconfirmed")):
            component.transport.errors["request"] = failure("private transport detail")
            _manual_hypervolt_switch(component, "turn_on")
            attrs = _manual_pause_attributes(component)
            assert attrs["manual_pause_active"] and reason in attrs["manual_command_error"]
            assert "private transport detail" not in attrs["manual_command_error"]
        with patch.object(storage, "save", return_value=False):
            _manual_hypervolt_switch(component, "turn_on")
        attrs = _manual_pause_attributes(component)
        assert not attrs["manual_pause_active"] and not attrs["manual_command_error"]
        assert attrs["ownership_storage"] == "save_pending" and storage.data[key]["manual_pauses"] == [V3_ID]
        sent = _requests(component)
        component.base.args["set_read_only"] = True
        _tick_at(component, CONTROL_NOW)
        assert _manual_pause_attributes(component)["ownership_storage"] == "ready"
        assert not storage.data[key].get("manual_pauses") and _requests(component) == sent


def test_explicit_manual_switch_takes_ownership_of_owned_stop():
    """A user's stop remains theirs even if the Hypervolt does not acknowledge the manual write."""
    store = _Storage()
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    store.data[key] = {"released": [V3_ID], "held_cars": {V3_ID: 1}}
    charger = _charger(release_state="released", pilot_status="C")
    component = _control_component({1: PLAN_INSIDE}, [charger], storage=store, hypervolt_car_index=1)
    component.transport.errors["request"] = HypervoltTimeoutError("manual stop reply lost")
    run_async(component.switch_event(f"switch.predbat_hypervolt_{V3_ID}_charging", "turn_off"))
    run_async(component.process_events())
    assert store.data[key]["released"] == []
    component.transport.calls.clear()
    _tick_at(component, CONTROL_NOW)
    _publish_fresh_hypervolt_plan(component)
    _tick_at(component, CONTROL_NOW + datetime.timedelta(minutes=5))
    assert _requests(component) == []


def test_legacy_explicit_hold_waits_for_unambiguous_hardware():
    """An old hardware-only stop cannot be assigned to the supplier by account order."""
    store = _Storage()
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    store.data[key] = {"released": [V3_ID], "control_enabled": True}
    held = _charger(release_state="released", pilot_status="C")
    other = _charger(OTHER_ID, release_state="default", pilot_status="C")
    component = _control_component({1: []}, [held, other], storage=store, hypervolt_car_index=1)
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    _set_supplier_dispatch(component, 1, now, now + datetime.timedelta(minutes=15))
    _tick_at(component, now)
    assert _requests(component) == []
    assert store.data[key]["released"] == [V3_ID]

    component.transport.listed.remove(OTHER_ID)
    run_async(component.refresh_charger_list(CHARGER_LIST_SECONDS, False))
    _tick_at(component, now)
    assert not _requests(component) and component.uncertain_stops == {V3_ID}
    component.base.args.pop("octopus_intelligent_slot")
    run_async(component.switch_event(SWITCH, "turn_on"))
    run_async(component.process_events())
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    assert store.data[key]["released"] == []


def _check_supplier_hand_back_respects_cancellation(*, export_hold):
    """Restore either kind of Predbat stop and follow the dispatch only after the cancellation ends."""
    store = _Storage()
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    cancelled_end = now + datetime.timedelta(minutes=5)
    body = {"released": [V3_ID], "held_cars": {V3_ID: 1}, "control_enabled": True}
    if export_hold:
        hold = {"car": 1, "end": now.isoformat(), "saved": {"release_state": "default"}, "stopped": True}
        body = {"released": [], "force_holds": {V3_ID: hold}, "control_enabled": True}
    store.data[key] = body
    charger = _charger(release_state="released", pilot_status="C")
    component = _control_component({1: []}, [charger], storage=store, hypervolt_car_index=1)
    _set_supplier_dispatch(component, 1, now, cancelled_end + datetime.timedelta(minutes=10))
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "off", {"planned": [], "cancelled_for_export": [_plan_window(now, cancelled_end)]})
    _tick_at(component, now)
    assert _requests(component) == []
    assert V3_ID in (component.charger_control_force_holds if export_hold else component.released_by_predbat)

    _tick_at(component, cancelled_end)
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    charger.release_state = "default"
    _tick_at(component, cancelled_end)
    assert V3_ID not in component.charger_control_force_holds
    assert V3_ID not in component.released_by_predbat


def test_supplier_normal_hand_back_respects_cancellation():
    """A restored normal Predbat stop does not resume within an export cancellation."""
    _check_supplier_hand_back_respects_cancellation(export_hold=False)


def test_supplier_export_hand_back_respects_cancellation():
    """An expired export hold does not resume within a newly published cancellation."""
    _check_supplier_hand_back_respects_cancellation(export_hold=True)


def test_supplier_export_hand_back_respects_restored_deadline():
    """A restart can temporarily lose the slot sensor, so a stored hold is still valid until its deadline."""
    store = _Storage()
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    held_until = now + datetime.timedelta(minutes=5)
    hold = {"car": 1, "end": held_until.isoformat(), "saved": {"release_state": "default"}, "stopped": True}
    store.data[key] = {"released": [], "force_holds": {V3_ID: hold}, "control_enabled": True}
    charger = _charger(release_state="released", pilot_status="C")
    component = _control_component({}, [charger], storage=store, hypervolt_car_index=1)
    _set_supplier_dispatch(component, 1, now, held_until + datetime.timedelta(minutes=10))
    _tick_at(component, now)
    assert _requests(component) == []
    assert V3_ID in component.charger_control_force_holds

    _tick_at(component, held_until)
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]


def test_supplier_hand_back_defers_after_car_index_changes():
    """A saved stop for the same hardware cannot bypass supplier ownership at its new car index."""
    store = _Storage()
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    store.data[key] = {"released": [V3_ID], "held_cars": {V3_ID: 1}, "control_enabled": True}
    charger = _charger(release_state="released", pilot_status="C")
    component = _control_component({2: []}, [charger], storage=store, hypervolt_car_index=2)
    _set_supplier_dispatch(component, 2, now, now + datetime.timedelta(minutes=5), active=False)
    _tick_at(component, now)
    assert _requests(component) == []
    assert store.data[key]["held_cars"] == {V3_ID: 1}

    component.base.args.pop("octopus_intelligent_slot")
    _tick_at(component, now)
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]


def _explicit_pending_stop(*, lost=True):
    """Suspend the binding before any snapshot, with or without the wire acknowledgement."""
    store = _Storage()
    charger = _charger(release_state="default", pilot_status="C", charging=True)
    component = _control_component({1: PLAN_OUTSIDE}, [charger], storage=store, hypervolt_car_index=1)
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    _tick_at(component, CONTROL_NOW)
    _publish_fresh_hypervolt_plan(component)
    if lost:
        component.transport.errors["request"] = HypervoltTimeoutError("reply lost")
    _tick_at(component, now)
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
    component.transport.calls.clear()
    _set_supplier_dispatch(component, 1, now, now + datetime.timedelta(minutes=30), active=False)
    _tick_at(component, now)
    assert _requests(component) == [] and component.explicit_car_hand_back == {V3_ID}
    assert store.data[(HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)]["pending_stops"] == [V3_ID]
    return component, charger, store, now


def test_explicit_rebind_plan_lifecycle():
    """Replan after a timed-out stop even when the new plan rounds down to before the binding."""
    from tests.test_infra import prime_flat_prediction, reset_inverter, reset_rates
    from unit_test import create_predbat

    component, charger, _, now = _explicit_pending_stop()
    base = create_predbat()
    reset_inverter(base)
    # Use the real scheduler and planner, with the same in-memory entities and ledger as the timed-out stop.
    base.args.update(component.base.args)
    base.args.update(threads=0, set_read_only=False, timezone="Europe/London")
    base.get_state_wrapper = component.base.get_state_wrapper
    base.set_state_wrapper = component.base.set_state_wrapper
    base.components = component.base.components
    component.base = base
    base.calculate_plan_every = 30
    base.calculate_best = True
    base.prediction_kernel_enable = False
    base.calculate_savings = False
    base.ha_interface.websocket_active = True
    base.ha_interface.states_refresh_pending = False
    base.ha_interface.update_states = MagicMock()
    base.prediction_started = base.update_pending = False
    update_time = base.update_time
    base.update_time = lambda now=None: update_time(now=clock, print=False)
    for name in (
        "check_entity_refresh validate_config_check_retry dynamic_load_car_poll car_charging_now_poll octopus_cap_poll "
        "load_user_config validate_config_schedule_retry validate_config create_entity_list expose_config save_current_config "
        "download_predbat_releases fetch_config_options check_export_more_solar_effective log_replay_state log_replay_inverter "
        "save_plan_if_changed publish_rate_and_threshold publish_rate_overrides _post_run_bookkeeping"
    ).split():
        setattr(base, name, MagicMock(return_value=None))
    base.fetch_inverter_data = lambda: True
    base.dynamic_load = lambda: False
    base.execute_once = lambda **kwargs: ("Simulation", "")

    def inputs():
        reset_rates(base, 30, 5)
        prime_flat_prediction(base)
        base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "off", {"planned": PLAN_OUTSIDE})
        return False

    base.fetch_sensor_data = inputs
    clock = now + datetime.timedelta(minutes=2, seconds=5)
    base.args.pop("octopus_intelligent_slot")
    _tick_at(component, clock)
    assert base.update_pending and not _requests(component)
    clock += datetime.timedelta(seconds=10)
    base.update_time_loop({})
    assert base.plan_valid and base.plan_last_updated < component.explicit_car_bound_at
    _tick_at(component, clock + datetime.timedelta(seconds=50))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
    assert not base.update_pending

    # A second conflict after inputs were read must invalidate even a successfully completed calculation.
    component.transport.calls.clear()
    apply_snapshot(charger, {"release_state": "released"})
    clock = now + datetime.timedelta(minutes=5)
    base.update_pending = True

    def rebind_during_save():
        _set_supplier_dispatch(component, 1, clock, clock + datetime.timedelta(minutes=10), active=False)
        _tick_at(component, clock)
        base.args.pop("octopus_intelligent_slot")
        _tick_at(component, clock)

    base.save_plan_if_changed.side_effect = rebind_during_save
    base.update_time_loop({})
    assert base.update_pending and base.plan_valid and base.plan_last_updated == component.explicit_car_bound_at
    assert not component.configure_explicit_car(clock) and not _requests(component)
    # A scheduled callback can consume update_pending first. It must also recompute, once.
    base.save_plan_if_changed.side_effect = None
    clock += datetime.timedelta(seconds=15)
    with patch.object(base, "calculate_plan", wraps=base.calculate_plan) as calculate:
        base.run_time_loop({})
        calculate.assert_called_once_with(recompute=True)
        _tick_at(component, clock)
        assert component.charger_control_windows and not _requests(component)
        # An eligible protective retry cannot establish who applied an earlier unanswered STOP.
        assert component.pending_stops == component.uncertain_stops == component.released_by_predbat == {V3_ID}
        assert not base.update_pending
        calculate.reset_mock()
        base.run_time_loop({})
        calculate.assert_called_once_with(recompute=False)


def test_pending_stop_rebind():
    """Only a fresh plan for the same charger can retry an unanswered stop after a conflict."""
    component, charger, store, now = _explicit_pending_stop()
    # Reconnect after a definitely unsent protective retry. The original ambiguity remains.
    component.transport.errors["request"] = HypervoltDisconnectedError("link down")
    for _ in range(2):
        component.base.args.pop("octopus_intelligent_slot")
        _tick_at(component, now)
        assert _requests(component) == []
        now += datetime.timedelta(minutes=5)
        component.base.plan_last_updated = now
        _tick_at(component, now)
        assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
        assert not component.explicit_car_hand_back and component.uncertain_stops == {V3_ID}
        component.transport.calls.clear()
        _set_supplier_dispatch(component, 1, now, now + datetime.timedelta(minutes=30), active=False)
        _tick_at(component, now)
        assert _requests(component) == []
    # The user's switch takes over, even when Predbat is still waiting for its own reply.
    run_async(component.switch_event(SWITCH, "turn_off"))
    run_async(component.process_events())
    assert store.data[(HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)]["released"] == []
    apply_snapshot(charger, {"release_state": "released"})
    restarted = _control_component({1: PLAN_INSIDE}, [charger], storage=store, hypervolt_car_index=1)
    _tick_at(restarted, now)
    restarted.base.plan_valid = True
    restarted.base.plan_last_updated = now + datetime.timedelta(minutes=5)
    _tick_at(restarted, restarted.base.plan_last_updated)
    assert _requests(restarted) == []


def test_pending_stop_late_snapshot():
    """A delayed pause must not start the car outside a slot, including after a restart."""
    for arrival in ("conflict", "binding", "retry", "restart"):
        for lost in (False, True):
            _check_pending_stop_snapshot(arrival, lost)


def _check_pending_stop_snapshot(arrival, lost):
    """An acknowledged, observed STOP can resume only when no interruption obscures its origin."""
    component, charger, store, now = _explicit_pending_stop(lost=lost)
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    if arrival == "conflict":
        apply_snapshot(charger, {"release_state": "released"})
        _tick_at(component, now)
        assert _requests(component) == []
    component.base.args.pop("octopus_intelligent_slot")
    if arrival == "binding":
        apply_snapshot(charger, {"release_state": "released"})
    _tick_at(component, now)
    assert _requests(component) == [], arrival
    now += datetime.timedelta(minutes=5)
    component.base.plan_last_updated = now
    _tick_at(component, now)
    if arrival in ("retry", "restart"):
        assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
        component.transport.calls.clear()
        if arrival == "restart":
            charger = _charger(release_state=None, pilot_status="C")
            component = _control_component({1: PLAN_OUTSIDE}, [charger], storage=store, hypervolt_car_index=1)
            _tick_at(component, now)
            now += datetime.timedelta(minutes=5)
            component.base.plan_valid = True
            component.base.plan_last_updated = now
            assert component.pending_stops == {V3_ID}
        apply_snapshot(charger, {"release_state": "released"})
        _tick_at(component, now)
    assert _requests(component) == []
    assert store.data[key]["released"] == [V3_ID]
    uncertain = lost or arrival == "restart"
    assert store.data[key].get("pending_stops") == ([V3_ID] if uncertain else None)
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "on", {"planned": PLAN_INSIDE})
    _tick_at(component, now)
    if uncertain:
        assert not _requests(component) and component.uncertain_stops == {V3_ID}
        apply_session(charger, {"charging": False})
        run_async(component.switch_event(SWITCH, "turn_on"))
        run_async(component.process_events())
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    assert store.data[key]["released"] == []


def test_pending_stop_replacement():
    """A removed charger's pending stop never becomes the replacement's permission to charge."""
    for lost in (False, True):
        _check_pending_stop_replacement(lost)


def _check_pending_stop_replacement(lost):
    """Only previously acknowledged stops can settle when the original hardware returns."""
    component, old, store, now = _explicit_pending_stop(lost=lost)
    component.base.args.pop("octopus_intelligent_slot")
    component.transport.chargers[OTHER_ID] = _charger(OTHER_ID, release_state="released", pilot_status="C")
    component.transport.listed[:] = [OTHER_ID]
    run_async(component.refresh_charger_list(CHARGER_LIST_SECONDS, False))
    _tick_at(component, now)
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "on", {"planned": PLAN_INSIDE})
    component.base.plan_last_updated = now + datetime.timedelta(minutes=5)
    _tick_at(component, component.base.plan_last_updated)
    assert _requests(component) == [] and component.pending_stops == {V3_ID}
    assert store.data[(HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)]["held_cars"] == {V3_ID: 1}
    component.transport.chargers[V3_ID] = old
    component.transport.listed[:] = [V3_ID]
    run_async(component.refresh_charger_list(CHARGER_LIST_SECONDS * 2, False))
    now += datetime.timedelta(minutes=10)
    _tick_at(component, now)
    old.last_message = time.time() - STALE_SECONDS - 1
    old.release_state = "released"
    component.base.plan_last_updated = now + datetime.timedelta(minutes=5)
    _tick_at(component, component.base.plan_last_updated)
    assert _requests(component) == [] and component.pending_stops == {V3_ID}
    old.last_message = time.time()
    _tick_at(component, component.base.plan_last_updated)
    if lost:
        assert not _requests(component) and component.uncertain_stops == {V3_ID}
        apply_session(old, {"charging": False})
        _manual_hypervolt_switch(component, "turn_on")
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]


def test_pending_stop_changed_car():
    """A fresh plan on a different car cannot override the saved car's supplier claim."""
    _, charger, store, now = _explicit_pending_stop()
    restarted = _control_component({2: PLAN_INSIDE}, [charger], storage=store, hypervolt_car_index=2)
    _set_supplier_dispatch(restarted, 1, now, now + datetime.timedelta(minutes=30), active=False)
    _tick_at(restarted, now)
    now += datetime.timedelta(minutes=5)
    restarted.base.plan_valid = True
    restarted.base.plan_last_updated = now
    apply_snapshot(charger, {"release_state": "released"})
    _tick_at(restarted, now)
    assert _requests(restarted) == [] and restarted.held_cars == {V3_ID: 1}
    restarted.base.args.pop("octopus_intelligent_slot")
    _tick_at(restarted, now)
    assert not _requests(restarted) and restarted.uncertain_stops == {V3_ID}
    apply_session(charger, {"charging": False})
    run_async(restarted.switch_event(SWITCH, "turn_on"))
    run_async(restarted.process_events())
    assert _requests(restarted) == [(V3_ID, "sync.apply", {"release": False})]


def test_invalid_idle_plan_stop():
    """An idle invalid planner can finish an accepted window but cannot authorise a new one."""
    start = CONTROL_NOW + datetime.timedelta(minutes=5)
    end = start + datetime.timedelta(minutes=5)
    for car in (0, 1):
        charger = _charger(release_state="default", pilot_status="C", charging=True)
        component = _control_component({car: [_plan_window(start, end)]}, [charger], **({"hypervolt_car_index": car} if car else {}))
        if car:
            _tick_at(component, CONTROL_NOW)
        _publish_fresh_hypervolt_plan(component)
        _tick_at(component, start)
        assert component.charger_control_state == {V3_ID: True}
        component.base.plan_valid = False
        component.base.prediction_started = False
        if car:
            # A partially published replacement window must not extend the accepted session.
            component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "on", {"planned": PLAN_INSIDE})
            component.base.args["set_read_only"] = True
            _tick_at(component, end)
            component.base.args["set_read_only"] = False
            charger.last_message = time.time() - STALE_SECONDS - 1
            _tick_at(component, end)
            charger.last_message = time.time()
            assert _requests(component) == []
        _tick_at(component, end)
        assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})], car
        if car:
            charger.release_state = "released"
            component.transport.calls.clear()
            _tick_at(component, end)
            assert _requests(component) == []
            component.base.plan_valid = True
            _tick_at(component, end)
            assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]


def test_invalid_plan_loses_assignment():
    """A supplier claim invalidates the cached stop even after the claim disappears."""
    component = _control_component({1: PLAN_INSIDE}, hypervolt_car_index=1)
    _tick_at(component, CONTROL_NOW)
    _publish_fresh_hypervolt_plan(component)
    _tick_at(component, component.base.plan_last_updated)
    component.base.plan_valid = False
    now = CONTROL_NOW + datetime.timedelta(hours=2)
    _set_supplier_dispatch(component, 1, now, now + datetime.timedelta(minutes=30), active=False)
    _tick_at(component, now)
    component.base.args.pop("octopus_intelligent_slot")
    _tick_at(component, now)
    assert not component.charger_control_windows and _requests(component) == []


def test_explicit_read_only_event_reason():
    """Read-only events are discarded with a reason and never replayed when writes resume."""
    component = _control_component({}, hypervolt_car_index=1)
    component.base.args["set_read_only"] = True
    run_async(component.switch_event(SWITCH, "turn_off"))
    run_async(component.number_event(NUMBER, 16))
    run_async(component.select_event(SELECT, "eco"))
    run_async(component.process_events())
    component.base.args["set_read_only"] = False
    run_async(component.process_events())
    assert _requests(component) == []
    assert sum("read-only" in line for line in component.log_messages) == 3
    assert not any(line.rstrip().endswith("control failed:") for line in component.log_messages)


def test_explicit_export_pause_ownership():
    """An export must not resume a pause applied between recording the initial state and sending a stop."""
    for restart in (False, True):
        store = _Storage()
        charger = _charger(release_state="default", pilot_status="C")
        component = _control_component({}, [charger], storage=store, hypervolt_control=False, hypervolt_car_index=1)
        _tick_at(component, CONTROL_NOW)
        _publish_fresh_hypervolt_plan(component)
        now = component.base.plan_last_updated
        component.base.args["car_charging_cancel_for_export"] = True
        component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "off", {"planned": [], "cancelled_for_export": PLAN_INSIDE})
        _tick_at(component, now)
        assert _requests(component) == []
        apply_snapshot(charger, {"release_state": "released"})
        if restart:
            component = _control_component({}, [charger], storage=store, hypervolt_control=False, hypervolt_car_index=1)
            _tick_at(component, CONTROL_NOW)
            _publish_fresh_hypervolt_plan(component)
        else:
            _tick_at(component, now)
        component.base.args["car_charging_cancel_for_export"] = False
        _tick_at(component, now)
        assert _requests(component) == [] and not component.charger_control_force_holds


def test_explicit_export_storage_failure():
    """An explicit export pause needs a durable record. A failed write is retried before any stop."""
    store = _Storage()
    charger = _charger(release_state="default", pilot_status="C")
    component = _control_component({}, [charger], storage=store, hypervolt_control=False, hypervolt_car_index=1)
    _tick_at(component, CONTROL_NOW)
    _publish_fresh_hypervolt_plan(component)
    now = component.base.plan_last_updated
    component.base.args["car_charging_cancel_for_export"] = True
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "off", {"planned": [], "cancelled_for_export": PLAN_INSIDE})
    with patch.object(store, "save", new=AsyncMock(return_value=False)):
        _tick_at(component, now)
        _tick_at(component, now)
        assert _requests(component) == [] and store.data == {}
    _tick_at(component, now)
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
    assert V3_ID in store.data[(HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)]["force_holds"]
    apply_snapshot(charger, {"release_state": "released"})
    component.transport.calls.clear()
    component.base.args.update(car_charging_cancel_for_export=False, set_read_only=True)
    _tick_at(component, now)
    assert _requests(component) == [] and V3_ID in component.charger_control_force_holds
    component.base.args["set_read_only"] = False
    _tick_at(component, now)
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    apply_snapshot(charger, {"release_state": "default"})
    _tick_at(component, now)
    assert not component.charger_control_force_holds


def test_explicit_stop_not_sent():
    """A disconnected socket and a definite refusal do not make a later manual pause ours."""
    for disconnected in (False, True):
        store = _Storage()
        charger = _charger(release_state="default", pilot_status="C")
        component = _control_component({1: PLAN_OUTSIDE}, [charger], storage=store, hypervolt_car_index=1)
        _tick_at(component, CONTROL_NOW)
        _publish_fresh_hypervolt_plan(component)
        now = component.base.plan_last_updated
        if disconnected:
            component.transport = _signed_in_transport()
            component.transport.chargers[V3_ID] = charger
        else:
            component.transport.errors["request"] = HypervoltRefusedError("refused")
        _tick_at(component, now)
        assert not component.pending_stops and not component.released_by_predbat
        assert store.data[(HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)]["released"] == []
        charger.release_state = "released"
        restarted = _control_component({1: PLAN_INSIDE}, [charger], storage=store, hypervolt_car_index=1)
        _tick_at(restarted, CONTROL_NOW)
        _publish_fresh_hypervolt_plan(restarted)
        _tick_at(restarted, now)
        assert _requests(restarted) == []


def test_explicit_stop_rechecks_binding_after_save():
    """A supplier claim appearing during the ledger write must prevent the pending stop."""
    store = _Storage()
    component = _control_component({1: PLAN_OUTSIDE}, storage=store, hypervolt_car_index=1)
    _tick_at(component, CONTROL_NOW)
    _publish_fresh_hypervolt_plan(component)
    now = component.base.plan_last_updated
    save = store.save

    async def claim(*args):
        """Yield control to supplier discovery before the durable write returns."""
        await save(*args)
        _set_supplier_dispatch(component, 1, now, now + datetime.timedelta(minutes=10))
        return True

    with patch.object(store, "save", new=claim):
        _tick_at(component, now)
    assert _requests(component) == [] and not component.pending_stops
    assert store.data[(HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)]["released"] == []


def test_explicit_manual_pause_during_export():
    """A manual switch pause supersedes an export stop, including after a restart."""
    store = _Storage()
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    hold = {"car": 1, "end": CONTROL_NOW.isoformat(), "saved": {"release_state": "default"}, "stopped": True}
    store.data[key] = {"released": [], "force_holds": {V3_ID: hold}}
    charger = _charger(release_state="released", pilot_status="C")
    component = _control_component({}, [charger], storage=store, hypervolt_control=False, hypervolt_car_index=1)
    run_async(component.switch_event(SWITCH, "turn_off"))
    run_async(component.process_events())
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
    restarted = _control_component({}, [charger], storage=store, hypervolt_control=False, hypervolt_car_index=1)
    _tick_at(restarted, CONTROL_NOW)
    _publish_fresh_hypervolt_plan(restarted)
    _tick_at(restarted, restarted.base.plan_last_updated)
    assert not _requests(restarted) and not restarted.charger_control_force_holds


def test_explicit_restored_export_clears_ledger():
    """Once a restart observes a completed hand-back, another restart cannot resume a new manual pause."""
    store = _Storage()
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    hold = {"car": 1, "end": CONTROL_NOW.isoformat(), "saved": {"release_state": "default"}, "stopped": True}
    store.data[key] = {"released": [], "force_holds": {V3_ID: hold}}
    for state in ("default", "released"):
        charger = _charger(release_state=state, pilot_status="C")
        component = _control_component({}, [charger], storage=store, hypervolt_control=False, hypervolt_car_index=1)
        _tick_at(component, CONTROL_NOW)
        _publish_fresh_hypervolt_plan(component)
        _tick_at(component, component.base.plan_last_updated)
        assert not _requests(component), state
        assert not component.charger_control_force_holds
    assert "force_holds" not in store.data[key]


def test_explicit_car_owned_charge_stops_while_planner_busy():
    """A busy planner cannot start a charge or prevent a stop at an accepted slot's end."""
    charger = _charger(release_state="default", pilot_status="C", charging=True)
    component = _control_component({1: PLAN_OUTSIDE}, [charger], hypervolt_car_index=1)
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    start = now + datetime.timedelta(minutes=5)
    end = start + datetime.timedelta(minutes=5)
    _tick_at(component, CONTROL_NOW)
    _publish_fresh_hypervolt_plan(component)
    _tick_at(component, now)
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
    charger.release_state = "released"
    charger.charging = False
    component.transport.calls.clear()
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "off", {"planned": [_plan_window(start, end)]})
    _tick_at(component, now)
    assert _requests(component) == []
    component.base.prediction_started = True
    _tick_at(component, start)
    assert _requests(component) == []
    component.base.prediction_started = False
    _tick_at(component, start)
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]

    charger.release_state = "default"
    charger.charging = True
    component.transport.calls.clear()
    component.base.prediction_started = True
    _tick_at(component, start)
    assert _requests(component) == []
    _tick_at(component, end)
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]


def test_explicit_replacement_after_component_restart():
    """The component can replace its own old sensor while the Predbat process stays up."""
    before = _control_component({1: []}, hypervolt_car_index=1)
    _tick_at(before, CONTROL_NOW)
    assert before.base.args["car_charging_planned"][1] == f"binary_sensor.predbat_hypervolt_{V3_ID}_connected"
    replacement = _charger(OTHER_ID, release_state="default", pilot_status="C")
    after = HypervoltAPI(before.base, username="fixture@example.invalid", password="fixture", hypervolt_car_index=1)
    after.transport = _StubTransport([replacement])
    after.update_car_order([OTHER_ID])
    _publish_fresh_hypervolt_plan(before)
    _tick_at(after, CONTROL_NOW + datetime.timedelta(minutes=5))
    assert after.base.args["car_charging_planned"][1] == f"binary_sensor.predbat_hypervolt_{OTHER_ID}_connected"
    assert [(car, key) for car, key, _ in after.charger_control_assignments()] == [(1, OTHER_ID)]
    assert _requests(after) == []


def test_suspended_hypervolt_hands_back_restored_export_hold():
    """Invalid startup releases an owned hold, leaves a manual stop alone and starts no new hold."""
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    for previous_state in ("default", "released"):
        storage = _Storage()
        document_key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
        hold = {"car": 1, "end": (now + datetime.timedelta(minutes=15)).isoformat(), "saved": {"release_state": previous_state}, "stopped": True}
        storage.data[document_key] = {"control_enabled": True, "released": [], "force_holds": {V3_ID: hold}}
        held = _charger(release_state="released", pilot_status="C")
        other = _charger(OTHER_ID, release_state="default", pilot_status="C")
        component = _control_component({1: PLAN_OUTSIDE}, [held, other], storage=storage, hypervolt_car_index=1)
        component.base.args["car_charging_cancel_for_export"] = True
        component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "off", {"planned": PLAN_OUTSIDE, "cancelled_for_export": PLAN_INSIDE})
        run_async(component.control_tick(now))
        if previous_state == "default":
            assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
            assert V3_ID in component.charger_control_force_holds
            assert 1 in component.base.car_force_hold_until
            held.release_state = "default"
            component.transport.calls.clear()
            run_async(component.control_tick(now))
        assert _requests(component) == []
        assert component.charger_control_force_holds == {}
        assert component.base.car_force_hold_until == {}
        assert "force_holds" not in storage.data[document_key]
        assert component.charger_control_assignments() == []


def test_explicit_car_recovers_when_second_charger_is_removed():
    """A successful account list supersedes old IDs and an API failure preserves the last good list."""
    chargers = [_charger(release_state="default", pilot_status="C"), _charger(OTHER_ID)]
    component = _control_component({1: PLAN_OUTSIDE}, chargers, hypervolt_car_index=1)
    run_async(component.control_tick(CONTROL_NOW))
    assert component.charger_control_assignments() == []
    component.transport.listed.remove(OTHER_ID)
    run_async(component.refresh_charger_list(CHARGER_LIST_SECONDS, False))
    run_async(component.control_tick(CONTROL_NOW))
    assert component.car_order == [V3_ID, OTHER_ID]
    assert ("disconnect", OTHER_ID) in component.transport.calls
    assert [key for _, key, _ in component.charger_control_assignments()] == [V3_ID]
    assert _requests(component) == []

    component.transport.errors["list_chargers"] = HypervoltApiError("unavailable")
    component.transport.listed.clear()
    run_async(component.refresh_charger_list(CHARGER_LIST_SECONDS * 2, False))
    assert component.listed_charger_ids == {V3_ID}
    _publish_fresh_hypervolt_plan(component)
    run_async(component.control_tick(CONTROL_NOW + datetime.timedelta(minutes=5)))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]


def test_explicit_car_replacement_and_rediscovery():
    """Replace only the previous automatic bindings and hand back an old stop if its hardware returns."""
    old = _charger(release_state="default", pilot_status="C")
    new = _charger(OTHER_ID, release_state="default", pilot_status="C")
    storage = _Storage()
    component = _control_component({1: PLAN_OUTSIDE}, [old], storage=storage, hypervolt_car_index=1)
    car_zero = "sensor.other_car_energy"
    component.base.args["car_charging_energy"] = car_zero
    run_async(component.control_tick(CONTROL_NOW))
    _publish_fresh_hypervolt_plan(component)
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    run_async(component.control_tick(now))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
    old.release_state = "released"

    component.transport.calls.clear()
    component.transport.listed.clear()
    run_async(component.refresh_charger_list(CHARGER_LIST_SECONDS, False))
    run_async(component.control_tick(now))
    assert component.charger_control_assignments() == []
    assert component.released_by_predbat == {V3_ID}
    assert _requests(component) == []

    component.transport.chargers[OTHER_ID] = new
    component.transport.listed[:] = [OTHER_ID]
    run_async(component.refresh_charger_list(CHARGER_LIST_SECONDS * 2, False))
    run_async(component.control_tick(now))
    assert [key for _, key, _ in component.charger_control_assignments()] == [OTHER_ID]
    assert component.base.args["car_charging_energy"] == [car_zero, f"sensor.predbat_hypervolt_{OTHER_ID}_session_energy"]
    assert component.base.args["car_charging_planned"] == [None, f"binary_sensor.predbat_hypervolt_{OTHER_ID}_connected"]
    assert _requests(component) == [], "The replacement waits for a plan built with its own bindings"

    # The old hardware returns, still stopped. Its ID owns the release and both chargers stay out of the plan.
    component.transport.chargers[V3_ID] = old
    component.transport.listed.append(V3_ID)
    run_async(component.refresh_charger_list(CHARGER_LIST_SECONDS * 3, False))
    run_async(component.control_tick(now))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    assert component.charger_control_assignments() == []
    assert component.released_by_predbat == set()


def test_explicit_zero_and_guest_assignment():
    """Zero is a valid explicit index; guest status uses the assigned index and clears on hand-back."""
    zero = _control_component({0: PLAN_INSIDE}, hypervolt_car_index=0)
    run_async(zero.control_tick(CONTROL_NOW))
    assert zero.charger_control_plan_indices() == [0]
    assert zero.base.args["num_cars"] == 1

    component = _control_component({1: PLAN_INSIDE}, hypervolt_car_index=1)
    run_async(component.control_tick(CONTROL_NOW))
    _publish_fresh_hypervolt_plan(component)
    now = CONTROL_NOW + datetime.timedelta(minutes=5)
    component.charger_control_set_guest(True)
    run_async(component.control_tick(now))
    assert component.base.car_charging_guest == {1: "hypervolt"}
    assert _requests(component) == []
    component.charger_control_set_guest(False)
    run_async(component.control_tick(now))
    assert component.base.car_charging_guest == {}


def test_explicit_car_conflicts_with_another_controller():
    """A different controller serving the index blocks Hypervolt even before its sensors are wired."""
    from types import SimpleNamespace

    component = _control_component({1: PLAN_INSIDE}, hypervolt_car_index=1)
    other = _control_component({}, _two_chargers())
    component.base.components = SimpleNamespace(get_active=lambda: ["other"], get_component=lambda name: other)
    run_async(component.control_tick(CONTROL_NOW))
    assert _logged(component, "car 1 is already assigned to other")
    assert component.charger_control_assignments() == []
    assert _requests(component) == []


def test_explicit_car_two_car_planning(my_predbat):
    """The real planner keeps EDF's Car 0 dispatch and plans only eligible windows for the Audi."""
    for field in ("energy", "power", "planned", "plugged", "now"):
        my_predbat.args.pop(f"car_charging_{field}", None)
    my_predbat.args["octopus_intelligent_slot"] = ["binary_sensor.edf_vw_dispatch"]
    component = HypervoltAPI(my_predbat, username="user@example.com", password="secret", hypervolt_car_index=1)
    component.transport = _StubTransport([_charger()])
    component.update_car_order([V3_ID])
    assert not component.configure_explicit_car(CONTROL_NOW)
    assert my_predbat.args["num_cars"] == 2
    assert my_predbat.car_manual_soc_energy_history(0, 60) is None
    my_predbat.num_cars = 2
    my_predbat.minutes_now = 0
    my_predbat.octopus_intelligent_charging = True
    my_predbat.car_charging_planned = [True, True]
    my_predbat.car_charging_now = [False, False]
    my_predbat.car_charging_plan_enable = [True, True]
    my_predbat.car_charging_exclusive = [False, False]
    my_predbat.car_charging_plan_smart = [False, True]
    my_predbat.car_charging_plan_time = ["07:00:00"] * 2
    my_predbat.car_charging_plan_max_price = [0.0, 7.0]
    my_predbat.car_charging_battery_size = [58.0, 94.9]
    my_predbat.car_charging_limit = [58.0, 94.9]
    my_predbat.car_charging_soc = [20.0, 20.0]
    my_predbat.car_charging_rate = [2.3, 7.4]
    my_predbat.car_charging_loss = 1.0
    my_predbat.low_rates_tariff = [{"start": 60, "end": 120, "average": 6.66}, {"start": 120, "end": 180, "average": 32.16}, {"start": 180, "end": 240, "average": 6.66}]
    edf = [{"start": 60, "end": 120, "kwh": 2.3, "average": 6.66, "cost": 15.32, "soc": 22.3}]
    my_predbat.car_charging_slots = [list(edf), []]
    my_predbat.fetch_sensor_data_car_planning()
    assert my_predbat.car_charging_slots[0] == edf
    assert my_predbat.car_planned_by_predbat == {1}
    assert {window["start"] for window in my_predbat.car_charging_slots[1]} == {60, 180}


def test_control_needs_automatic():
    """Control stays off, with a warning, unless automatic configuration is on."""
    assert _control_component({}).charger_control_active is True
    without_auto = _control_component({}, automatic=False)
    assert without_auto.charger_control_active is False and _logged(without_auto, "needs hypervolt_automatic")
    assert _control_component({}, hypervolt_control=False).charger_control_active is False
    print("  ✓ Control needs hypervolt_control and hypervolt_automatic")


def test_control_starts_inside_window():
    """A released charger inside its window is let charge, even with no pilot status; not once unplugged."""
    for pilot in ("B", None):
        component = _control_component({0: PLAN_INSIDE}, [_charger(release_state="released", pilot_status=pilot)])
        component.released_by_predbat.add(V3_ID)
        run_async(component.control_tick(CONTROL_NOW))
        assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})], pilot
        assert V3_ID not in component.released_by_predbat
    component = _control_component({0: PLAN_INSIDE}, [_charger(release_state="released", pilot_status="A")])
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == []
    print("  ✓ Released charger started inside a window")


def test_control_stops_outside_window():
    """A charging charger outside its window is recorded and saved before it is stopped."""
    log = []
    component = _control_component({0: PLAN_OUTSIDE}, [_charger(release_state="default", pilot_status="C", charging=True)], storage=_Storage(log))
    component.transport.calls = log
    run_async(component.control_tick(CONTROL_NOW))
    kinds = [entry[0] for entry in log]
    assert "save" in kinds and kinds.index("save") < kinds.index("request"), log
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
    saved = [entry[1] for entry in log if entry[0] == "save"][0]
    assert saved["released"] == [V3_ID]
    print("  ✓ Charger stopped outside a window, recorded first")


def test_control_stops_waiting_car():
    """A car plugged in but not yet charging is stopped outside a window too."""
    component = _control_component({0: PLAN_OUTSIDE}, [_charger(release_state="default", pilot_status="B", charging=False)])
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
    print("  ✓ Waiting car stopped outside a window")


def test_control_waits_for_pilot_status():
    """With no pilot status and no charge, nothing is stopped and a recorded charger is not forgotten."""
    component = _control_component({0: PLAN_OUTSIDE}, [_charger(release_state="default", pilot_status=None)])
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == []
    component = _control_component({0: PLAN_OUTSIDE}, [_charger(release_state="released", pilot_status=None)])
    component.released_by_predbat.add(V3_ID)
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [] and V3_ID in component.released_by_predbat
    print("  ✓ Waits for the pilot status")


def test_control_forgets_unplugged():
    """A recorded charger that reports unplugged, and is no longer stopped, is forgotten and sent nothing."""
    component = _control_component({0: PLAN_INSIDE}, [_charger(release_state="default", pilot_status="A")])
    component.released_by_predbat.add(V3_ID)
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [] and component.released_by_predbat == set()
    print("  ✓ Unplugged charger forgotten")


def test_control_skips_stale_and_unplanned():
    """A stale charger, and a car with no slot sensor, are left alone."""
    component = _control_component({0: PLAN_OUTSIDE}, [_charger(release_state="default", pilot_status="C", charging=True, last_message=time.time() - 600)])
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == []
    component = _control_component({}, [_charger(release_state="default", pilot_status="C", charging=True)])
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == []
    print("  ✓ Stale and unplanned chargers left alone")


def test_control_is_per_car():
    """The second charger follows car 1's slot sensor."""
    first, second = sorted([V3_ID, OTHER_ID], key=int)
    component = _control_component({0: PLAN_INSIDE, 1: PLAN_OUTSIDE}, [_charger(first, release_state="default", pilot_status="C", charging=True), _charger(second, release_state="default", pilot_status="C", charging=True)])
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [(second, "sync.apply", {"release": True})]
    print("  ✓ Control is per car")


def test_control_one_command_per_run():
    """One control cycle sends a charger at most one command."""
    component = _control_component({0: PLAN_OUTSIDE}, [_charger(release_state="default", pilot_status="C", charging=True)])
    run_async(component.control_tick(CONTROL_NOW))
    assert len(_requests(component)) == 1
    print("  ✓ One command per run")


def test_control_releases_on_read_only_and_switch_off():
    """Read-only mode and the switch turned off each release only the chargers Predbat stopped."""
    for setup in ("read_only", "switch_off"):
        storage = _Storage()
        other = _charger(OTHER_ID, release_state="released", pilot_status="B")
        component = _control_component({0: PLAN_OUTSIDE}, [_charger(release_state="released", pilot_status="B"), other], storage=storage)
        component.released_by_predbat.add(V3_ID)
        if setup == "read_only":
            component.base.args["set_read_only"] = True
        else:
            component.charger_control_enabled = False
        run_async(component.control_tick(CONTROL_NOW))
        assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})], setup
        assert component.released_by_predbat == set()
        assert storage.data[("hypervolt", "control_state")]["released"] == []
    print("  ✓ Release on read-only and switch off")


def test_control_state_survives_restart():
    """A new component with the same storage releases a charger an earlier one stopped, with control now off."""
    storage = _Storage()
    first = _control_component({0: PLAN_OUTSIDE}, [_charger(release_state="default", pilot_status="C", charging=True)], storage=storage)
    run_async(first.control_tick(CONTROL_NOW))
    assert storage.data[("hypervolt", "control_state")]["released"] == [V3_ID]
    apply_snapshot(first.transport.chargers[V3_ID], {"release_state": "released"})
    run_async(first.control_tick(CONTROL_NOW))
    assert not first.pending_stops
    second = _control_component({0: PLAN_OUTSIDE}, [_charger(release_state="released", pilot_status="B")], storage=storage, hypervolt_control=False)
    run_async(second.control_tick(CONTROL_NOW))
    assert _requests(second) == [(V3_ID, "sync.apply", {"release": False})]
    print("  ✓ Control state survives a restart")


def test_control_switch_published_only_when_available():
    """The control switch is published only while control can act."""
    component = _control_component({})
    run_async(component.publish_data())
    assert component.base.entities["switch.predbat_hypervolt_control"]["state"] == "on"
    component = _control_component({}, hypervolt_control=False)
    run_async(component.publish_data())
    assert "switch.predbat_hypervolt_control" not in component.base.entities
    print("  ✓ Control switch published only when available")


def test_control_switch_state_survives_restart():
    """Turning the control switch off is saved and loaded by the next component."""
    storage = _Storage()
    component = _control_component({}, storage=storage)
    run_async(component.switch_event_handler("switch.predbat_hypervolt_control", "turn_off"))
    assert component.charger_control_enabled is False
    again = _control_component({}, storage=storage)
    assert again.charger_control_enabled is False
    print("  ✓ Control switch state survives a restart")


def test_control_without_storage_still_works():
    """Without a Storage component, control still runs."""
    component = _control_component({0: PLAN_OUTSIDE}, [_charger(release_state="default", pilot_status="C", charging=True)])
    component.base.components = None
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
    print("  ✓ Control works without storage")


def test_control_state_load_is_retried():
    """A failed read of the saved state is tried again, and merged rather than replacing what is known."""
    storage = _Storage()
    storage.data[("hypervolt", "control_state")] = {"control_enabled": False, "released": [OTHER_ID]}
    storage.fail_loads = 1
    component = _make_component(hypervolt_control=True)
    component.base.components = _Components(storage)
    component.released_by_predbat.add(V3_ID)
    run_async(component.load_control_state())
    assert component.charger_control_enabled is True and component.control_state_loaded is False
    run_async(component.load_control_state())
    assert component.charger_control_enabled is False and component.released_by_predbat == {V3_ID, OTHER_ID}
    print("  ✓ Control state load is retried and merged")


def _force_charger(release_state="default", **fields):
    """A component with automatic configuration on and one plugged-in charger in the given release state, for the force hold hooks."""
    charger = _charger(release_state=release_state, pilot_status=fields.pop("pilot_status", "C"), **fields)
    component = _control_component({}, [charger], hypervolt_control=False)
    component.update_car_order([V3_ID])
    return component, charger


def test_hypervolt_force_hold_stops_then_releases():
    """A hold for an export records the release state, stops the charger, confirms it, then lets it charge again and confirms the hand-back."""
    component = _restart_hold_component(_Storage(), "default")
    charger = component.transport.chargers[V3_ID]
    run_async(component.control_tick(CONTROL_NOW))
    assert component.charger_control_can_force_hold(charger)
    saved = run_async(component.charger_control_force_pause(charger, None))
    assert saved == {"prepared": True}, saved
    assert _requests(component) == []
    assert not component.charger_control_force_stopped(charger, saved)
    saved = run_async(component.charger_control_force_pause(charger, saved))
    assert saved == {"release_state": "default"}
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
    assert V3_ID not in component.released_by_predbat, "the hold keeps its own record, not Predbat-led control's"
    charger.release_state = "released"
    assert component.charger_control_force_stopped(charger, saved)
    component.transport.calls.clear()
    run_async(component.charger_control_force_pause(charger, saved))
    assert _requests(component) == [], "nothing sent to a charger already stopped"
    run_async(component.charger_control_force_resume(charger, saved))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    assert not run_async(component.charger_control_force_handed_back(charger, saved))
    charger.release_state = "default"
    assert run_async(component.charger_control_force_handed_back(charger, saved))
    print("  ✓ A force hold stops the charger, then lets it charge again")


def test_hypervolt_force_hold_runs_without_control():
    """With hypervolt_control off - an Octopus-led car - a slot cancelled for an export still holds the charger off."""
    component, charger = _force_charger("default")
    assert component.charger_control_active is False
    component.base.args["car_charging_cancel_for_export"] = True
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot", "off", {"planned": [], "cancelled_for_export": PLAN_INSIDE})
    run_async(component.control_tick(CONTROL_NOW))
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})], _requests(component)
    assert V3_ID in component.charger_control_force_holds
    # With the switch off and no hold under way nothing is sent
    component, charger = _force_charger("default")
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot", "off", {"planned": [], "cancelled_for_export": PLAN_INSIDE})
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [] and component.charger_control_force_holds == {}
    print("  ✓ A force hold runs with hypervolt_control off")


def _restart_hold_component(storage, release_state, switch=True):
    """A component with hypervolt_control off on the given storage, its charger in release_state, and car 0's slot cancelled now."""
    component = _control_component({}, [_charger(release_state=release_state, pilot_status="C")], storage=storage, hypervolt_control=False)
    component.update_car_order([V3_ID])
    component.base.args["car_charging_cancel_for_export"] = switch
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot", "off", {"planned": [], "cancelled_for_export": PLAN_INSIDE})
    return component


def test_hypervolt_force_hold_survives_a_restart():
    """A hold is saved in Hypervolt's own document, so after a restart the charger the hold stopped is still let charge again."""
    storage = _Storage()
    component = _restart_hold_component(storage, "default")
    run_async(component.control_tick(CONTROL_NOW))
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})], _requests(component)
    apply_snapshot(component.transport.chargers[V3_ID], {"release_state": "released"})
    run_async(component.control_tick(CONTROL_NOW))
    assert component.charger_control_force_holds[V3_ID]["stopped"]
    document = storage.data[(HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)]
    assert document["force_holds"][V3_ID]["saved"] == {"release_state": "default"}, document
    assert "released" in document and "control_enabled" in document, "the hold is saved alongside the existing state"
    # Predbat restarts with the charger stopped, and the switch is turned off: the hold is handed back
    restarted = _restart_hold_component(storage, "released", switch=False)
    assert V3_ID in restarted.charger_control_force_holds, restarted.charger_control_force_holds
    run_async(restarted.control_tick(CONTROL_NOW))
    assert _requests(restarted) == [(V3_ID, "sync.apply", {"release": False})], _requests(restarted)
    print("  ✓ A force hold survives a restart and is handed back")


def test_hypervolt_force_hold_waits_for_the_release_state():
    """A charger fresh but whose release state is not known yet is left for the next cycle, so the hold records what it must undo."""
    component, charger = _force_charger(None)
    try:
        run_async(component.charger_control_force_pause(charger, None))
    except ChargerControlDeferred:
        pass
    else:
        assert False, "expected ChargerControlDeferred"
    assert _requests(component) == []
    print("  ✓ A force hold waits for the release state")


def test_hypervolt_force_hold_leaves_a_user_stop_alone():
    """A charger the user had stopped before the hold stays stopped after it."""
    component, charger = _force_charger("released")
    saved = run_async(component.charger_control_force_pause(charger, None))
    assert saved == {"release_state": "released"}, saved
    run_async(component.charger_control_force_pause(charger, saved))
    run_async(component.charger_control_force_resume(charger, saved))
    assert _requests(component) == []
    assert run_async(component.charger_control_force_handed_back(charger, saved))
    run_async(component.charger_control_force_resume(charger, {}))
    assert _requests(component) == [] and run_async(component.charger_control_force_handed_back(charger, {}))
    print("  ✓ A force hold leaves a charger the user stopped stopped")


def test_hypervolt_force_hold_needs_automatic():
    """Without automatic configuration charger N is not known to be car N, so no charger is held."""
    component, charger = _force_charger("default")
    component.automatic = False
    assert not component.charger_control_can_force_hold(charger)
    component.automatic = True
    component.car_order = []
    assert not component.charger_control_can_force_hold(charger)
    print("  ✓ A force hold needs automatic configuration")


def test_hypervolt_force_saved_is_json():
    """The saved state survives a JSON round trip, as the hold is stored, and still drives the hand-back."""
    component = _restart_hold_component(_Storage(), "default")
    charger = component.transport.chargers[V3_ID]
    run_async(component.control_tick(CONTROL_NOW))
    saved = json.loads(json.dumps(run_async(component.charger_control_force_pause(charger, None))))
    saved = json.loads(json.dumps(run_async(component.charger_control_force_pause(charger, saved))))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
    component.transport.calls.clear()
    charger.release_state = "released"
    run_async(component.charger_control_force_resume(charger, saved))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    print("  ✓ A force hold's saved state survives a restart")


def test_hypervolt_force_stale_defers():
    """A charger not heard from recently is left for the next cycle, and never read as stopped or handed back."""
    component, charger = _force_charger("released", last_message=time.time() - 3600)
    for step in (lambda: component.charger_control_force_pause(charger, None), lambda: component.charger_control_force_resume(charger, {"release_state": "default"})):
        try:
            run_async(step())
        except ChargerControlDeferred:
            pass
        else:
            assert False, "expected ChargerControlDeferred"
    assert not component.charger_control_force_stopped(charger, {"release_state": "default"})
    assert not run_async(component.charger_control_force_handed_back(charger, {"release_state": "default"}))
    assert _requests(component) == []
    print("  ✓ A stale charger defers its force hold steps")


def test_control_failure_does_not_fail_run():
    """A refused control command warns once and the run still succeeds."""
    component = _make_component([_charger(release_state="default", pilot_status="C", charging=True)], hypervolt_control=True)
    component.local_tz = CONTROL_TZ
    component.base.local_tz = CONTROL_TZ
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot", "off", {"planned": PLAN_OUTSIDE})
    with patch.object(HypervoltAPI, "now_utc_exact", new=CONTROL_NOW, create=True):
        component.transport.errors["request"] = HypervoltRefusedError("409 busy")
        assert run_async(component.run(0, True)) is True
        component.transport.errors["request"] = HypervoltRefusedError("409 busy")
        assert run_async(component.run(60, False)) is True
    assert len([message for message in component.log_messages if "409 busy" in message]) == 1
    print("  ✓ A control failure does not fail the run")


def test_released_charger_reads_connected_without_pilot():
    """A charger Predbat stopped, with no pilot status, still reads connected, so its car keeps a plan and can be started."""
    component = _make_component([_charger(release_state="released", pilot_status=None, charging=False)])
    component.released_by_predbat.add(V3_ID)
    run_async(component.run(0, True))
    entities = component.base.entities
    assert entities["binary_sensor.predbat_hypervolt_{}_connected".format(V3_ID)]["state"] == "on"
    assert entities["binary_sensor.predbat_hypervolt_{}_plugged".format(V3_ID)]["state"] == "unavailable"
    other = _make_component([_charger(release_state="released", pilot_status=None, charging=False)])
    run_async(other.run(0, True))
    assert other.base.entities["binary_sensor.predbat_hypervolt_{}_connected".format(V3_ID)]["state"] == "unavailable"
    print("  ✓ A charger Predbat stopped reads connected without a pilot status")


DISPATCH = "binary_sensor.octopus_energy_intelligent_dispatching"
# CONTROL_NOW (23:30 BST) is inside this dispatch
DISPATCH_NOW = [{"start": "2026-10-05T22:00:00+0000", "end": "2026-10-05T23:00:00+0000", "charge_in_kwh": 7.0}]


def _octopus_control_component(is_charger, plans, chargers, dispatches=None, follows_car=False):
    """A control component whose car 0 is on Octopus Intelligent, with a dispatch sensor saying whether Octopus drives the charger."""
    component = _control_component(plans, chargers)
    component.base.args["octopus_intelligent_slot"] = [DISPATCH]
    component.base.args["octopus_intelligent_charger_follows_car"] = follows_car
    attributes = {"planned_dispatches": dispatches or []}
    if is_charger is not None:
        attributes["is_charger"] = is_charger
    component.base.set_state_wrapper(DISPATCH, "on" if dispatches else "off", attributes)
    return component


def test_octopus_drives_car_leaves_charger_alone():
    """Octopus drives the car: by default the charger is left alone outside a window, with one Info line naming the switch."""
    component = _octopus_control_component(False, {0: PLAN_OUTSIDE}, [_charger(release_state="default", pilot_status="C", charging=True)])
    run_async(component.control_tick(CONTROL_NOW))
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == []
    assert len([message for message in component.log_messages if "drives car 0 itself" in message and "charger_follows_car" in message]) == 1, component.log_messages
    print("  ✓ Octopus drives the car: charger left alone")


def test_octopus_drives_car_follows_dispatches():
    """With octopus_intelligent_charger_follows_car on, the charger is stopped outside a dispatch and let charge inside one."""
    component = _octopus_control_component(False, {0: []}, [_charger(release_state="default", pilot_status="B")], follows_car=True)
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
    assert component.released_by_predbat == {V3_ID}
    component.transport.chargers[V3_ID].release_state = "released"
    component.transport.calls = []
    component.base.set_state_wrapper(DISPATCH, "on", {"is_charger": False, "planned_dispatches": DISPATCH_NOW})
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    assert component.released_by_predbat == set()
    print("  ✓ Octopus drives the car: charger follows the dispatches when asked")


def test_octopus_drives_charger_hands_it_back():
    """Octopus drives the charger: Predbat sends nothing, and a charger it had stopped is let charge and forgotten."""
    component = _octopus_control_component(True, {0: PLAN_OUTSIDE}, [_charger(release_state="default", pilot_status="C", charging=True)])
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == []
    component = _octopus_control_component(True, {0: PLAN_OUTSIDE}, [_charger(release_state="released", pilot_status="B")])
    component.released_by_predbat.add(V3_ID)
    run_async(component.control_tick(CONTROL_NOW))
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    assert component.released_by_predbat == set() and V3_ID not in component.charger_control_state
    print("  ✓ Octopus drives the charger: handed back")


def test_octopus_cannot_tell_drives_charger_with_control_true():
    """A dispatch sensor that does not say which device Octopus drives: hypervolt_control true means the charger is not it."""
    component = _octopus_control_component(None, {0: PLAN_OUTSIDE}, [_charger(release_state="default", pilot_status="C", charging=True)])
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
    print("  ✓ Cannot tell, with hypervolt_control true: driven")


def test_guest_charging_releases_and_publishes():
    """The guest charging switch is published with control, and turning it on releases a charger Predbat stopped."""
    component = _control_component({0: PLAN_OUTSIDE}, [_charger(release_state="released", pilot_status="B")])
    component.released_by_predbat.add(V3_ID)
    run_async(component.publish_data())
    assert component.base.entities["switch.predbat_hypervolt_guest_charging"]["state"] == "off"
    run_async(component.switch_event_handler("switch.predbat_hypervolt_guest_charging", "turn_on"))
    assert component.charger_control_guest is True
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    assert component.released_by_predbat == set()
    print("  ✓ Guest charging releases the charger")


def test_drift_is_reapplied():
    """A charger Predbat stopped that is let charge from the app outside a window is stopped again."""
    component = _control_component({0: PLAN_OUTSIDE}, [_charger(release_state="default", pilot_status="C", charging=True)])
    run_async(component.control_tick(CONTROL_NOW))
    component.transport.chargers[V3_ID].release_state = "released"
    run_async(component.control_tick(CONTROL_NOW))
    assert len(_requests(component)) == 1
    component.transport.chargers[V3_ID].release_state = "default"
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})] * 2
    print("  ✓ A charger changed from the app outside a window is stopped again")


def test_release_retried_after_stale_charger():
    """A charger that is stale when guest charging releases is not dropped: once it is heard from, it is released."""
    component = _control_component({0: PLAN_OUTSIDE}, [_charger(release_state="released", pilot_status="B", last_message=time.time() - 600)])
    component.released_by_predbat.add(V3_ID)
    run_async(component.switch_event_handler("switch.predbat_hypervolt_guest_charging", "turn_on"))
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [] and component.released_by_predbat == {V3_ID}
    component.transport.chargers[V3_ID].last_message = time.time()
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    assert component.released_by_predbat == set()
    print("  ✓ A release missed while a charger was stale is retried")


def test_release_with_unknown_state_is_sent():
    """After a restart, a charger owed a release whose state is not reported yet is sent the release, plugged in or not."""
    for pilot in ("B", "A", None):
        component = _control_component({0: PLAN_OUTSIDE}, [_charger(release_state=None, pilot_status=pilot)])
        component.released_by_predbat.add(V3_ID)
        component.base.args["set_read_only"] = True
        run_async(component.control_tick(CONTROL_NOW))
        assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})], pilot
        assert component.released_by_predbat == set(), pilot
    print("  ✓ A release is sent when the charger's state is not known yet")


def test_stale_release_is_quiet_and_kept_owed():
    """A charger that stays offline is retried without a line every cycle, and stays owed even if it last read default -
    a stop whose reply was lost may still have landed."""
    component = _control_component({0: PLAN_OUTSIDE}, [_charger(release_state="released", pilot_status="B", last_message=time.time() - 600)])
    component.released_by_predbat.add(V3_ID)
    component.base.args["set_read_only"] = True
    for _ in range(3):
        run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [] and component.released_by_predbat == {V3_ID}
    assert len([message for message in component.log_messages if "releasing the Hypervolt because" in message or "control failed" in message]) <= 1, component.log_messages
    component = _control_component({0: PLAN_OUTSIDE}, [_charger(release_state="default", pilot_status="B", last_message=time.time() - 600)])
    component.released_by_predbat.add(V3_ID)
    component.base.args["set_read_only"] = True
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [] and component.released_by_predbat == {V3_ID}
    component.transport.chargers[V3_ID].last_message = time.time()
    component.transport.chargers[V3_ID].release_state = "released"
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})] and component.released_by_predbat == set()
    print("  ✓ An offline charger is retried quietly")


def test_axle_read_only_releases():
    """Axle's VPP read only, which sets only the base flag, releases the chargers too."""
    component = _control_component({0: PLAN_OUTSIDE}, [_charger(release_state="released", pilot_status="B")])
    component.released_by_predbat.add(V3_ID)
    component.base.set_read_only_axle = True
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    print("  ✓ Axle read only releases")


def test_string_error_reply_fails_caller_and_reader_survives():
    """An error that is a bare string fails its caller at once and the reader carries on."""
    socket = FakeSocket()
    session, _ = _ws_session([socket])

    async def scenario():
        """Answer a command with a string error, then push."""
        transport = _signed_in_transport()
        await _logged_in(transport, socket)
        task = asyncio.ensure_future(transport.request(V3_ID, "plugncharge.set", {"mode": "eco"}))
        await _settle()
        socket.queue({"jsonrpc": "2.0", "id": socket.last("plugncharge.set")["id"], "error": "plugncharge.set not allowed"})
        started = time.time()
        try:
            await task
            raise AssertionError("Expected HypervoltRefusedError")
        except HypervoltRefusedError as exc:
            assert "not allowed" in str(exc)
        assert time.time() - started < 1
        socket.queue({"jsonrpc": "2.0", "method": "get.pilot_status", "params": {"pilot_status": "B"}})
        await _settle()
        assert transport.chargers[V3_ID].pilot_status == "B"
        assert not any(task.done() for task in transport.links[V3_ID].tasks)
        await transport.close()

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"), patch("hypervolt.COMMAND_TIMEOUT_SECONDS", 5):
        run_async(scenario())
    print("  ✓ String error fails the caller and the reader survives")


def test_reader_survives_a_handler_exception():
    """An unexpected exception handling one frame is logged and the next frame is still read."""
    socket = FakeSocket()
    session, _ = _ws_session([socket])

    async def scenario():
        """Make on_message raise once."""
        transport = _signed_in_transport()
        await _logged_in(transport, socket)
        original = transport.on_message
        state = {"raised": False}

        def _flaky(charger_id, method, body):
            """Raise on the first push only."""
            if not state["raised"]:
                state["raised"] = True
                raise KeyError("boom")
            original(charger_id, method, body)

        transport.on_message = _flaky
        socket.queue({"jsonrpc": "2.0", "method": "get.pilot_status", "params": {"pilot_status": "A"}})
        socket.queue({"jsonrpc": "2.0", "method": "get.pilot_status", "params": {"pilot_status": "C"}})
        await _settle()
        assert transport.chargers[V3_ID].pilot_status == "C"
        await transport.close()

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        run_async(scenario())
    print("  ✓ Reader survives a handler exception")


def test_link_alive_and_dead_link_restarted():
    """link_alive() reports a finished reader, and run() restarts a dead link unless the sign in has failed."""
    socket = FakeSocket()
    session, _ = _ws_session([socket])

    async def scenario():
        """Kill the reader and check link_alive."""
        transport = _signed_in_transport()
        await _logged_in(transport, socket)
        assert transport.link_alive(V3_ID) is True
        for task in transport.links[V3_ID].tasks:
            task.cancel()
        await _settle()
        assert transport.link_alive(V3_ID) is False
        await transport.close()

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        run_async(scenario())

    component = _make_component()
    run_async(component.run(0, True))
    component.transport.dead.add(V3_ID)
    run_async(component.run(60, False))
    assert ("reconnect", V3_ID) in component.transport.calls
    component.transport.calls.clear()
    component.transport.auth_failed = True
    component.transport.errors["authenticate"] = HypervoltAuthError("refused")
    run_async(component.run(120, False))
    assert ("reconnect", V3_ID) not in component.transport.calls
    print("  ✓ Dead link detected and restarted")


def test_login_error_reply_is_a_refusal():
    """An error reply to the login is treated as a refused login: the socket is closed and the token renewed."""
    socket = FakeSocket()
    session, _ = _ws_session([socket])

    async def scenario():
        """Answer the login with an error."""
        transport = _signed_in_transport()
        await transport.connect(V3_ID)
        await _settle()
        socket.queue({"jsonrpc": "2.0", "id": socket.last("login")["id"], "error": {"code": 401, "error": "invalid token"}})
        await _settle()
        assert socket.closed and transport.token_expiry == 0
        await transport.close()

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        run_async(scenario())
    print("  ✓ Login error reply is a refusal")


def test_request_send_failure_is_api_error():
    """A send on a closing socket raises HypervoltApiError, not a raw connection error."""
    socket = FakeSocket()
    session, _ = _ws_session([socket])

    async def scenario():
        """Make the send fail."""
        transport = _signed_in_transport()
        await _logged_in(transport, socket)
        socket.send_str = AsyncMock(side_effect=ConnectionResetError("closing"))
        try:
            await transport.request(V3_ID, "sync.apply", {"release": True})
            raise AssertionError("Expected HypervoltApiError")
        except HypervoltApiError:
            pass
        assert transport.links[V3_ID].pending == {}
        await transport.close()

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        run_async(scenario())
    print("  ✓ Send failure is an API error")


def test_sign_in_backs_off_after_auth_failure():
    """After a refused sign in, attempts back off (logged and failed every run), so the account is not locked out."""
    component = _make_component()
    run_async(component.run(0, True))
    component.transport.due = True
    component.transport.errors["authenticate"] = HypervoltAuthError("refused")
    assert run_async(component.run(60, False)) is False
    assert component.transport.count("authenticate") == 2
    component.log_messages.clear()
    assert run_async(component.run(120, False)) is False
    assert component.transport.count("authenticate") == 2, "No sign in attempt during the back-off"
    assert len([message for message in component.log_messages if message.startswith("Error: hypervolt:")]) == 1
    component.auth_retry_at = 0
    component.transport.errors["authenticate"] = HypervoltAuthError("refused")
    run_async(component.run(180, False))
    assert component.transport.count("authenticate") == 3
    assert component.auth_backoff_seconds == 240, component.auth_backoff_seconds
    component.auth_retry_at = 0
    assert run_async(component.run(240, False)) is True
    assert component.auth_backoff_seconds == 0
    print("  ✓ Sign in backs off after a refusal")


def test_quiet_charger_probed_before_stale():
    """A charger quiet for two and a half minutes is probed while still fresh, so the run still succeeds."""
    component = _make_component([_charger(last_message=time.time() - 150)])
    assert run_async(component.run(0, True)) is True
    assert ("probe", V3_ID) in component.transport.calls
    print("  ✓ Quiet charger probed before it goes stale")


def test_unplugged_released_charger_is_released():
    """A charger Predbat stopped that is unplugged while still stopped is released before it is forgotten."""
    component = _control_component({0: PLAN_OUTSIDE}, [_charger(release_state="released", pilot_status="A")])
    component.released_by_predbat.add(V3_ID)
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    assert component.released_by_predbat == set()
    component = _control_component({0: PLAN_OUTSIDE}, [_charger(release_state="released", pilot_status="A")], hypervolt_control=False)
    component.released_by_predbat.add(V3_ID)
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    assert component.released_by_predbat == set()
    print("  ✓ Unplugged but still stopped charger is released")


def test_read_only_comes_from_get_arg():
    """Read only is read with get_arg, not from the base attribute that reset() leaves True until the first update_pred()."""
    component = _control_component({0: PLAN_OUTSIDE}, [_charger(release_state="released", pilot_status="B")])
    component.released_by_predbat.add(V3_ID)
    component.base.set_read_only = True
    component.base.args["set_read_only"] = False
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [], "A restart must not release the chargers Predbat stopped"
    assert component.released_by_predbat == {V3_ID}
    component.base.args["set_read_only"] = True
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    print("  ✓ Read only comes from get_arg")


def test_refused_stop_does_not_hold_connected():
    """A charger whose stop never took effect does not read connected, and is forgotten inside a window."""
    component = _make_component([_charger(release_state="default", pilot_status=None, charging=False)])
    component.released_by_predbat.add(V3_ID)
    run_async(component.run(0, True))
    assert component.base.entities["binary_sensor.predbat_hypervolt_{}_connected".format(V3_ID)]["state"] == "unavailable"
    component = _control_component({0: PLAN_INSIDE}, [_charger(release_state="default", pilot_status=None)])
    component.released_by_predbat.add(V3_ID)
    run_async(component.control_tick(CONTROL_NOW))
    assert _requests(component) == [] and component.released_by_predbat == set()
    print("  ✓ A stop that never took effect does not hold the charger connected")


def test_refused_sign_in_not_retried_by_readers():
    """After a refused password, readers get the refusal without a request; only an explicit retry signs in again."""
    session, calls = _session([_response({"error": "invalid_grant"}, status=401), _response(_token_payload())])
    transport = HypervoltTransport(print, "user@example.com", "secret")
    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        for _ in range(2):
            try:
                run_async(transport.authenticate())
                raise AssertionError("Expected HypervoltAuthError")
            except HypervoltAuthError:
                pass
        assert transport.auth_failed is True and len(calls) == 1
        assert run_async(transport.authenticate(retry_refused=True)) == "jwt-1"
    assert len(calls) == 2 and transport.auth_failed is False
    print("  ✓ Readers do not retry a refused sign in")


def test_session_reader_does_not_sign_in():
    """The V2 session socket carries no login, so its reader does not sign in."""
    sync, sess = FakeSocket(), FakeSocket()
    session, connects = _ws_session({"sync": [sync], "session/in-progress": [sess]})

    async def scenario():
        """Connect a V2 charger and count the sign ins."""
        transport = _signed_in_transport()
        transport.authenticate = AsyncMock(return_value="jwt-1")
        await transport.connect(V2_ID)
        await _settle()
        assert len(connects) == 2
        count = transport.authenticate.await_count
        await transport.close()
        return count

    with patch("aiohttp.ClientSession", return_value=session), patch("hypervolt.record_api_call"):
        count = run_async(scenario())
    assert count == 1, count
    print("  ✓ Session reader does not sign in")


def test_empty_account_reports_started():
    """An account with no chargers yet reports started, as Wallbox does, without stamping a success or failing later runs."""
    component = _make_component([])
    assert run_async(component.run(0, True)) is True
    assert _logged(component, "no chargers were found")
    assert component.last_success_timestamp is None
    assert run_async(component.run(60, False)) is True
    assert not [name for name in component.base.entities if "_hypervolt_" in name]
    print("  ✓ An empty account reports started")


# Discovery catalogue reporter


def _capture_reports(component):
    """Capture every report this component files, in order."""
    component.filed_reports = []
    component.report_discovery = component.filed_reports.append
    return component.filed_reports


def test_discovery_record():
    """A charger keyed by its hardware id, with its model, a stub car and the four bound entities."""
    component = _started_component()
    report = component.build_discovery()
    assert report["automatic"] is True
    charger, car = report["chargers"][0], report["cars"][0]
    assert charger["device_id"] == "hypervolt:{}".format(V3_ID), charger
    assert charger["hardware_ids"] == {"serial": V3_ID}, charger
    assert charger["info"] == {"vendor": "Hypervolt", "model": "Home 3 Pro"}, charger
    assert set(charger["entities"]) == {"car_charging_planned", "car_charging_plugged", "car_charging_energy", "car_charging_power"}, charger["entities"]
    assert charger["entities"]["car_charging_planned"]["entity_id"] == "binary_sensor.predbat_hypervolt_{}_connected".format(V3_ID)
    assert car == {"device_id": "hypervolt:{}:car".format(V3_ID), "charged_by": "hypervolt:{}".format(V3_ID), "flags": ["stub"]}, car
    print("  ✓ Discovery reports a Hypervolt charger with a stub car")


def test_discovery_firmware_reported_when_known():
    """The firmware version is reported once the charger has sent it."""
    component = _started_component()
    component.transport.chargers[V3_ID].firmware_version = "1.2.3"
    assert component.build_discovery()["chargers"][0]["info"]["firmware"] == "1.2.3"
    print("  ✓ Discovery reports the firmware version")


def test_discovery_name_never_reported():
    """The user-chosen charger name never reaches the report."""
    component = _started_component()
    assert component.transport.chargers[V3_ID].name == "Driveway"
    assert "Driveway" not in str(component.build_discovery())
    print("  ✓ Discovery never reports the charger name")


def test_discovery_empty_account_files_nothing():
    """Signed in with no charger: nothing to describe, and the cycle still succeeds."""
    component = _make_component([])
    reports = _capture_reports(component)
    assert run_async(component.run(0, True)) is True
    assert component.build_discovery() is None
    assert reports == []
    print("  ✓ Discovery files nothing for an empty account")


def test_discovery_second_charger_refiles():
    """A charger added to the account later is reported after the first, in car order."""
    component = _make_component()
    reports = _capture_reports(component)
    assert run_async(component.run(0, True)) is True
    added = str(int("1" * 16, 16))
    component.transport.chargers[added] = HypervoltCharger(added, model="Home 3 Pro", last_message=time.time())
    component.transport.listed.append(added)
    assert run_async(component.run(CHARGER_LIST_SECONDS, False)) is True
    assert len(reports) == 2, reports
    assert [charger["device_id"] for charger in reports[-1]["chargers"]] == ["hypervolt:{}".format(V3_ID), "hypervolt:{}".format(added)], reports[-1]
    print("  ✓ Discovery re-files when a second charger appears")


def test_discovery_filed_when_chargers_stale():
    """The report is still filed on a cycle that fails because every charger has gone quiet."""
    component = _make_component()
    reports = _capture_reports(component)
    component.transport.chargers[V3_ID].last_message = time.time() - 10 * STALE_SECONDS
    run_async(component.run(0, True))
    assert len(reports) == 1, "a quiet charger is still hardware worth describing"
    print("  ✓ Discovery is filed even when the chargers are stale")


def test_discovery_round_trip():
    """Through the real Coordinator and Redactor: entities and the stub flag survive, the hardware id stays readable."""
    from coordinator import Coordinator

    component = _started_component()
    logs = []
    coordinator = Coordinator(MockBase())
    coordinator.log = logs.append
    coordinator.report("hypervolt", component.build_discovery())
    cleaned = coordinator.reports["hypervolt"]
    assert len(cleaned["chargers"][0]["entities"]) == 4, cleaned
    assert cleaned["cars"][0]["flags"] == ["stub"], cleaned
    assert not [line for line in logs if line.startswith("Warn")], logs
    coordinator.assemble()
    assert V3_ID in str(coordinator.catalogue()), "the charger id is hardware, and stays readable"
    print("  ✓ Discovery report round-trips through the Coordinator and Redactor")


def test_hypervolt_late_pause_supersedes_queued_allow():
    """Run P1 on the component clock. Observe requests, apply replies and boot again from the saved file."""
    import tempfile
    from storage import StorageLocalFiles

    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    for stage in ("current", "allow", "after", "rapid", "disable", "read_only"):
        with tempfile.TemporaryDirectory() as directory:
            store = StorageLocalFiles(directory, print)
            assert run_async(store.save(*key, {"manual_pauses": [V3_ID], "released": [], "control_enabled": True}))
            charger = _charger(pilot_status="C", release_state="released")
            component = _scheduled_hypervolt(charger, store)
            wire = []
            request = component.transport.request
            start = CONTROL_NOW + datetime.timedelta(minutes=4, seconds=40)
            elapsed = 0

            async def advance(seconds):
                """Pause during a delayed reply or just after the run returns."""
                nonlocal elapsed
                elapsed += seconds
                if elapsed == 20:
                    _publish_fresh_hypervolt_plan(component)
                if elapsed == 35 and stage not in ("allow", "after"):
                    await component.number_event(NUMBER, 10)
                if elapsed == 40:
                    await component.switch_event(SWITCH, "turn_on")
                if elapsed == (75 if stage == "after" else 61):
                    if stage == "read_only":
                        component.base.args["set_read_only"] = True
                    await component.switch_event("switch.predbat_hypervolt_control" if stage == "disable" else SWITCH, "turn_off")
                    if stage == "rapid":
                        await component.switch_event(SWITCH, "turn_on")
                        await component.switch_event(SWITCH, "turn_off")
                if elapsed >= (100 if stage == "after" else 67):
                    component.api_stop = True

            async def reply(identity, method, params):
                """Model the socket separately from the durable ledger."""
                wire.append((elapsed, identity, method, params))
                if "max_current" in params or (stage == "allow" and params.get("release") is False):
                    await asyncio.sleep(1)
                    await asyncio.sleep(1)
                if "release" in params:
                    apply_snapshot(charger, {"release_state": "released" if params["release"] else "default"})
                return await request(identity, method, params)

            with patch("asyncio.sleep", side_effect=advance), patch.object(HypervoltAPI, "now_utc_exact", new_callable=PropertyMock, side_effect=lambda: start + datetime.timedelta(seconds=elapsed)):
                with patch.object(component.transport, "request", side_effect=reply):
                    run_async(component.start())
            allow = (60, V3_ID, "sync.apply", {"release": False})
            stop = (62, V3_ID, "sync.apply", {"release": True})
            current = (60, V3_ID, "sync.apply", {"max_current": 10000})
            expected = [allow] if stage in ("allow", "after") else [current]
            if stage in ("current", "allow"):
                expected.append(stop)
            if stage == "rapid" and not component.queued_events:
                expected.append(stop)
            assert wire == expected, (stage, wire)
            assert run_async(store.load(*key))["manual_pauses"] == [V3_ID], stage
            fresh = _charger(release_state=charger.release_state, pilot_status="C")
            boot = _control_component({1: PLAN_INSIDE}, [fresh], storage=StorageLocalFiles(directory, print), hypervolt_car_index=1)
            _tick_at(boot, CONTROL_NOW)
            _publish_fresh_hypervolt_plan(boot)
            _tick_at(boot, boot.base.plan_last_updated)
            assert boot.manual_pauses == {V3_ID}
            assert _requests(boot) == ([stop[1:]] if stage == "after" else []), (stage, _requests(boot))


def test_hypervolt_manual_order_and_interruption():
    """Only later pauses for this switch supersede ALLOW. A cancelled write leaves no batch cursor."""
    storage = _Storage()
    units = [_charger(pilot_status="C", release_state="default"), _charger(OTHER_ID, pilot_status="C", release_state="default")]
    component = _control_component({}, units, storage=storage)
    peer = SWITCH.replace(V3_ID, OTHER_ID)
    for entity, action in [(SWITCH, "turn_on"), (SWITCH, "turn_off"), (peer, "turn_off"), (SWITCH, "turn_on")]:
        run_async(component.switch_event(entity, action))
    run_async(component.process_events())
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True}), (OTHER_ID, "sync.apply", {"release": True}), (V3_ID, "sync.apply", {"release": False})]
    assert component.manual_pauses == {OTHER_ID}
    run_async(component.switch_event(SWITCH, "turn_off"))
    with patch.object(component.transport, "request", side_effect=asyncio.CancelledError):
        try:
            run_async(component.process_events())
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("STOP did not reach the transport")
    assert not component.pause_saves and not component.queued_events and component.state_writer is None
    _manual_hypervolt_switch(component, "turn_on")
    assert component.manual_pauses == {OTHER_ID} and not component.manual_stop_due
    assert _requests(component)[-1] == (V3_ID, "sync.apply", {"release": False})


def test_hypervolt_interrupted_ownership_round_trip():
    """Interrupt the real file save before transmission. No later process can attribute an external pause."""
    import tempfile
    from storage import StorageLocalFiles

    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    for route in ("explicit", "positional", "export"):
        with tempfile.TemporaryDirectory() as directory:
            store = StorageLocalFiles(directory, print)
            settings = {"hypervolt_car_index": 1} if route == "explicit" else {}
            car = 1 if settings else 0
            if route == "export":
                component = _restart_hold_component(store, "default")
            else:
                component = _control_component({car: PLAN_OUTSIDE}, storage=store, **settings)
            if route != "positional":
                _tick_at(component, CONTROL_NOW)
                _publish_fresh_hypervolt_plan(component)
            save = store.save

            async def interrupt(*args, **kwargs):
                """Simulate loss of the writer after the durable snapshot, before the socket call."""
                assert await save(*args, **kwargs)
                raise asyncio.CancelledError

            with patch.object(store, "save", side_effect=interrupt):
                try:
                    _tick_at(component, CONTROL_NOW + datetime.timedelta(minutes=5))
                except asyncio.CancelledError:
                    pass
                else:
                    raise AssertionError(("no write-ahead save", route))
            assert not _requests(component)
            # Restart outside the window first. An observed pause must not be promoted by settlement.
            for boot, permission in enumerate(("released", "released", "default", "released")):
                charger = _charger(release_state=permission, pilot_status="B")
                plan = PLAN_INSIDE if boot in (1, 3) else PLAN_OUTSIDE
                component = _control_component({car: plan}, [charger], storage=StorageLocalFiles(directory, print), hypervolt_control=route != "export", **settings)
                now = CONTROL_NOW + datetime.timedelta(minutes=5)
                if settings:
                    _tick_at(component, CONTROL_NOW)
                    _publish_fresh_hypervolt_plan(component)
                for delta in (0, 1, 2):
                    _tick_at(component, now + datetime.timedelta(minutes=delta))
                assert not _requests(component), (route, boot, _requests(component))
                disk = run_async(store.load(*key))
                assert disk.get("uncertain_stops") == [V3_ID], (route, boot, disk)
                assert _logged(component, "could not verify who paused") is (boot == 0)
                for entity in ("status", "charging_switch"):
                    attrs = component.charger_attributes(charger, entity)
                    assert attrs["ownership_uncertain"] and attrs["automatic_release_blocked"] and attrs["recovery_required"]
                    assert SWITCH in attrs["recovery_instructions"] and "immediately" in attrs["recovery_instructions"]
                component.forget(charger)
                assert component.uncertain_stops == {V3_ID}
                if route != "export":
                    assert component.stop_unconfirmed(charger) and disk["pending_stops"] == [V3_ID]
                    assert component.released_by_predbat == {V3_ID}
            _manual_hypervolt_switch(component, "turn_on")
            assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})], route
            assert not component.uncertain_stops and not component.released_by_predbat
            restart = _control_component({car: PLAN_INSIDE}, [charger], storage=StorageLocalFiles(directory, print), **settings)
            _tick_at(restart, CONTROL_NOW)
            assert not restart.uncertain_stops and not _requests(restart), route


def _recoverable_unit():
    """Start a new writer with the exact provisional record left by an interrupted explicit stop."""
    store = _Storage()
    store.data[HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE] = {"released": [V3_ID], "pending_stops": [V3_ID], "held_cars": {V3_ID: 1}}
    charger = _charger(pilot_status="C", release_state="released")
    component = _control_component({1: PLAN_INSIDE}, [charger], storage=store, hypervolt_car_index=1)
    _tick_at(component, CONTROL_NOW)
    _publish_fresh_hypervolt_plan(component)
    return component, charger, store


def test_hypervolt_recovery_gates():
    """A refused, blocked or ambiguous recovery has no authority to surrender the old reservation."""
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    for failure in ("stale", "missing", "contradiction", "unplug", "shutdown", "read_only", "guest", "replace", "supplier", "unloaded", HypervoltTimeoutError("lost"), HypervoltDisconnectedError("unsent"), HypervoltRefusedError("refused")):
        component, charger, store = _recoverable_unit()
        run_async(component.switch_event(SWITCH, "turn_on"))
        if failure == "stale":
            charger.permission_at = time.time() - 600
            apply_session(charger, {"charging": False})
            charger.last_message = time.time()
        elif failure == "unplug":
            charger.pilot_status = "A"
        elif failure == "missing":
            charger.release_state = None
        elif failure == "contradiction":
            apply_session(charger, {"charging": True})
        elif failure == "replace":
            replacement = _charger(OTHER_ID, release_state="released", name=charger.name)
            component.transport.chargers = {OTHER_ID: replacement}
            component.update_car_order([OTHER_ID])
        elif failure == "supplier":
            _set_supplier_dispatch(component, 1, CONTROL_NOW, CONTROL_NOW + datetime.timedelta(minutes=20))
        elif failure == "guest":
            component.charger_control_guest = True
        elif failure == "shutdown":
            component.api_stop = True
        elif failure == "read_only":
            component.base.args["set_read_only"] = True
        elif failure == "unloaded":
            component.control_state_loaded = False
        else:
            component.transport.errors["request"] = failure
        run_async(component.process_events())
        expected = [(V3_ID, "sync.apply", {"release": False})] if isinstance(failure, Exception) else []
        assert _requests(component) == expected, (failure, _requests(component))
        assert store.data[key]["uncertain_stops"] == [V3_ID] and component.uncertain_stops == {V3_ID}
        assert not component.queued_events
        if failure != "replace":
            assert component.charger_attributes(charger, "status")["manual_command_error"], failure


def test_hypervolt_recovery_commit_and_new_pause():
    """An intervening pause wins. A lost cleanup must neither unlock nor replay an acknowledged ALLOW."""
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    allow = (V3_ID, "sync.apply", {"release": False})
    stop = (V3_ID, "sync.apply", {"release": True})
    for phase in ("ack", "commit", "storage", "supplier"):
        component, charger, store = _recoverable_unit()
        request, save = component.transport.request, store.save

        async def response(identity, method, params):
            """Report the permission change separately from the wire response."""
            if params.get("release") is False:
                assert component.charger_attributes(charger, "status")["recovery_in_progress"]
                apply_snapshot(charger, {"release_state": "default"})
                if phase == "ack":
                    await component.switch_event(SWITCH, "turn_off")
                if phase == "supplier":
                    _set_supplier_dispatch(component, 1, CONTROL_NOW, CONTROL_NOW + datetime.timedelta(minutes=20))
            return await request(identity, method, params)

        async def persist(module, filename, data):
            """An external event may arrive while a cleanup write is being awaited."""
            if phase == "storage":
                return False
            if phase == "commit" and not data.get("uncertain_stops") and not data.get("manual_pauses"):
                await component.switch_event(SWITCH, "turn_off")
            return await save(module, filename, data)

        with patch.object(component.transport, "request", side_effect=response), patch.object(store, "save", side_effect=persist):
            _manual_hypervolt_switch(component, "turn_on")
        assert not component.recovering
        if phase in ("ack", "commit"):
            assert store.data[key]["manual_pauses"] == [V3_ID]
            run_async(component.process_events())
            assert _requests(component) == [allow, stop] and component.manual_pauses == {V3_ID}
            assert not component.uncertain_stops and not component.released_by_predbat
        else:
            assert component.uncertain_stops == {V3_ID} and store.data[key]["uncertain_stops"] == [V3_ID]
            assert component.charger_attributes(charger, "status")["manual_command_error"]
            if phase == "storage":
                _manual_hypervolt_switch(component, "turn_on")
                assert not component.uncertain_stops and not store.data[key].get("uncertain_stops")
            assert _requests(component) == [allow]


def test_hypervolt_uncertain_current_plan_and_peer():
    """A current plan may stop actual charging without claiming ownership or repeatedly opposing an app resume."""
    component, charger, store = _recoverable_unit()
    apply_snapshot(charger, {"release_state": "default"})
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "off", {"planned": PLAN_OUTSIDE})
    now = component.base.plan_last_updated
    for offset in range(3):
        _tick_at(component, now + datetime.timedelta(minutes=offset))
    assert not _requests(component)
    apply_session(charger, {"charging": True})
    for offset in range(3, 6):
        _tick_at(component, now + datetime.timedelta(minutes=offset))
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
    assert component.uncertain_stops == {V3_ID}
    peer = _charger(OTHER_ID, pilot_status="B", release_state="default", name=charger.name)
    apply_snapshot(charger, {"release_state": "released"})
    charger.charging = False
    component = _control_component({0: PLAN_INSIDE, 1: PLAN_OUTSIDE}, [peer, charger], storage=store)
    _tick_at(component, now)
    assert _requests(component) == [(OTHER_ID, "sync.apply", {"release": True})], _requests(component)
    assert component.uncertain_stops == {V3_ID}
    run_async(component.switch_event(SWITCH.replace(V3_ID, OTHER_ID), "turn_off"))
    run_async(component.process_events())
    assert component.uncertain_stops == {V3_ID}
    assert not component.charger_attributes(peer, "status")["ownership_uncertain"]
    _manual_hypervolt_switch(component, "turn_off")
    assert not component.uncertain_stops and V3_ID in component.manual_pauses
    assert V3_ID not in component.pending_stops and V3_ID not in component.released_by_predbat


def test_hypervolt_shutdown_preserves_accepted_pause():
    """Check every file write and the replacement's first eligible command, including shutdown inside admission."""
    import tempfile
    from storage import StorageLocalFiles

    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    for prior in (False, True):
        for during in (True, False):
            for fatal in (False, True):
                with tempfile.TemporaryDirectory() as directory:
                    store = StorageLocalFiles(directory, print)
                    if prior:
                        assert run_async(store.save(*key, {"manual_pauses": [V3_ID]}))
                    device = _charger(release_state="released" if prior else "default", pilot_status="C", charging=not prior)
                    component = _control_component({1: PLAN_INSIDE}, [device], storage=store, hypervolt_car_index=1)
                    records = []
                    save = store.save
                    request = component.transport.request

                    def stop_component():
                        """Signal shutdown from inside the outstanding callback."""
                        if fatal:
                            component.fatal_error_occurred()
                        else:
                            component.api_stop = True

                    async def journal(*args):
                        """Observe each durable document before returning its receipt."""
                        assert await save(*args)
                        records.append(await store.load(*key))
                        if during:
                            stop_component()
                        return True

                    async def in_flight(*args):
                        """Admit a pause behind a transmitted ALLOW or a current adjustment."""
                        reply = await request(*args)
                        await component.switch_event(SWITCH, "turn_off")
                        if not during:
                            stop_component()
                        apply_snapshot(device, {"release_state": "default"})
                        apply_session(device, {"charging": True})
                        return reply

                    if prior:
                        run_async(component.switch_event(SWITCH, "turn_on"))
                    else:
                        run_async(component.number_event(NUMBER, 10))
                    with patch.object(store, "save", side_effect=journal), patch.object(component.transport, "request", side_effect=in_flight):
                        run_async(component.process_events())
                        run_async(component.process_events())
                    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False} if prior else {"max_current": 10000})]
                    assert records and all(s.get("manual_pauses") == s.get("manual_stop_due") == [V3_ID] for s in records), (prior, during, fatal, records)
                    assert not component.pause_saves
                    # A new request made after shutdown has begun cannot undo the accepted one.
                    run_async(component.switch_event(SWITCH, "turn_on"))
                    assert not component.queued_events and "stopping" in component.manual_command_errors[V3_ID]
                    fresh = _charger(release_state=device.release_state, pilot_status="C", charging=device.charging)
                    boot = _control_component({1: PLAN_INSIDE}, [fresh], storage=StorageLocalFiles(directory, print), hypervolt_car_index=1)
                    boot.base.args["set_read_only"] = True
                    _tick_at(boot, CONTROL_NOW)
                    assert not _requests(boot) and boot.manual_stop_due == {V3_ID}
                    boot.base.args["set_read_only"] = False
                    _tick_at(boot, CONTROL_NOW)
                    assert _requests(boot) == [(V3_ID, "sync.apply", {"release": True})]
                    latest = run_async(store.load(*key))
                    assert latest["manual_pauses"] == [V3_ID] and not latest.get("manual_stop_due")
                    apply_snapshot(fresh, {"release_state": "released"})
                    apply_session(fresh, {"charging": False})
                    _publish_fresh_hypervolt_plan(boot)
                    _tick_at(boot, boot.base.plan_last_updated)
                    assert len(_requests(boot)) == 1 and boot.manual_pauses == {V3_ID}


def test_hypervolt_pause_save_barrier():
    """The pending journal must block its own STOP and any queued follower without waiting on itself."""
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    store = _Storage([])
    store.data[key] = {"manual_pauses": [V3_ID]}
    component = _control_component({}, storage=store)
    save = store.save

    async def scenario():
        """Run a real concurrent consumer while the journal waits."""
        entered, finish = asyncio.Event(), asyncio.Event()

        async def saving(*args):
            """Release the receipt only after inspecting the independent consumer."""
            entered.set()
            await finish.wait()
            return await save(*args)

        with patch.object(store, "save", side_effect=saving) as writer:
            admission = asyncio.create_task(component.switch_event(SWITCH, "turn_off"))
            await entered.wait()
            await component.number_event(NUMBER, 10)
            consumer = asyncio.create_task(component.process_events())
            await asyncio.sleep(0)
            before = (_requests(component), writer.await_count, len(component.queued_events), consumer.done())
            finish.set()
            await asyncio.gather(admission, consumer)
            assert before == ([], 1, 2, True), before

    run_async(scenario())
    assert store.data[key]["manual_stop_due"] == [V3_ID]
    run_async(component.process_events())
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": True}), (V3_ID, "sync.apply", {"max_current": 10000})]
    assert not component.queued_events and "manual_stop_due" not in store.data[key]


def test_hypervolt_rediscovered_pause_rechecks_save():
    """The fallback journal on rediscovery must recheck read-only before sending a pause."""
    store = _Storage()
    component = _control_component({}, storage=store)
    unit = component.transport.chargers.pop(V3_ID)
    run_async(component.switch_event(SWITCH, "turn_off"))
    assert component.queued_events and not component.manual_stop_due
    component.transport.chargers[V3_ID] = unit
    save = store.save

    async def disable(*args):
        """Change permissions during the fallback save."""
        result = await save(*args)
        component.base.args["set_read_only"] = True
        return result

    with patch.object(store, "save", side_effect=disable):
        run_async(component.process_events())
    assert _requests(component) == [], _requests(component)
    assert not component.manual_pauses and not store.data[HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE].get("manual_pauses")
    assert "read-only" in component.manual_command_errors[V3_ID]


def test_hypervolt_shutdown_during_rediscovered_pause():
    """An event whose hardware is first resolved during dispatch still needs a durable STOP."""
    store = _Storage([])
    component = _control_component({}, storage=store)
    unit = component.transport.chargers.pop(V3_ID)
    run_async(component.switch_event(SWITCH, "turn_off"))
    component.transport.chargers[V3_ID] = unit
    save = store.save

    async def shutdown(*args):
        """Finish the fallback write before returning to a stopping component."""
        await save(*args)
        component.api_stop = True

    with patch.object(store, "save", side_effect=shutdown):
        run_async(component.process_events())
    assert _requests(component) == []
    assert store.log and all(state.get("manual_stop_due") == [V3_ID] for _, state in store.log), store.log
    boot = _control_component({0: PLAN_INSIDE}, storage=store)
    _tick_at(boot, CONTROL_NOW)
    assert _requests(boot) == [(V3_ID, "sync.apply", {"release": True})]


def test_hypervolt_current_session_stop_evidence():
    """An app pause after a lost STOP reply must not become our pause, even without a restart."""
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    stop = (V3_ID, "sync.apply", {"release": True})
    allow = (V3_ID, "sync.apply", {"release": False})
    for explicit in (True, False):
        index = int(explicit)
        for failure in (HypervoltTimeoutError, HypervoltApiError, asyncio.CancelledError, HypervoltDisconnectedError, HypervoltRefusedError, None):
            store = _Storage([])
            device = _charger(release_state="default", pilot_status="C", charging=True)
            component = _control_component({index: PLAN_OUTSIDE}, [device], storage=store, **({"hypervolt_car_index": 1} if explicit else {}))
            if explicit:
                _tick_at(component, CONTROL_NOW)
                _publish_fresh_hypervolt_plan(component)
            if failure:
                component.transport.errors["request"] = failure("injected")
            now = CONTROL_NOW + datetime.timedelta(minutes=5)
            try:
                _tick_at(component, now)
            except asyncio.CancelledError:
                assert failure is asyncio.CancelledError
            else:
                assert failure is not asyncio.CancelledError
            assert _requests(component) == [stop]
            ambiguous = failure in (HypervoltTimeoutError, HypervoltApiError, asyncio.CancelledError)
            saved = store.data[key]
            apply_snapshot(device, {"release_state": "released"})
            apply_session(device, {"charging": False})
            _tick_at(component, now)
            component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot" + ("_1" if explicit else ""), "on", {"planned": PLAN_INSIDE})
            _tick_at(component, now)
            assert _requests(component) == ([stop] if failure else [stop, allow]), (failure, _requests(component))
            if ambiguous:
                assert saved.get("uncertain_stops") == [V3_ID] and store.data[key]["pending_stops"] == [V3_ID]
                assert component.charger_attributes(device, "status")["ownership_uncertain"]
                component.charger_control_enabled = False
                _tick_at(component, now)
                assert _requests(component) == [stop]
                _manual_hypervolt_switch(component, "turn_on")
                assert _requests(component) == [stop, allow] and not store.data[key].get("uncertain_stops")
            else:
                assert not component.uncertain_stops and not store.data[key]["released"]


def test_hypervolt_lost_reply_round_trip():
    """Confirm that neither settlement nor a failed uncertainty save licenses a release across three boots."""
    import tempfile
    from storage import StorageLocalFiles

    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    for fail in (True, False):
        with tempfile.TemporaryDirectory() as directory:
            store = StorageLocalFiles(directory, print)
            device = _charger(release_state="default", pilot_status="C", charging=True)
            component = _control_component({1: PLAN_OUTSIDE}, [device], storage=store, hypervolt_car_index=1)
            _tick_at(component, CONTROL_NOW)
            _publish_fresh_hypervolt_plan(component)
            now = component.base.plan_last_updated
            save = store.save

            async def persist(module, name, data):
                """Fail only the receipt recording the ambiguity, keeping the earlier write-ahead file."""
                if fail and data.get("uncertain_stops"):
                    return False
                return await save(module, name, data)

            async def lost(*args):
                """Deliver a pause before the socket reports loss, while the STOP is still in flight."""
                apply_snapshot(device, {"release_state": "released"})
                apply_session(device, {"charging": False})
                await component.settle_released()
                raise HypervoltApiError("connection closed")

            with patch.object(component.transport, "request", side_effect=lost) as wire, patch.object(store, "save", side_effect=persist):
                _tick_at(component, now)
                wire.assert_awaited_once_with(V3_ID, "sync.apply", {"release": True})
                component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "on", {"planned": PLAN_INSIDE})
                _tick_at(component, now)
                assert wire.await_count == 1, wire.await_args_list
            assert component.pending_stops == component.uncertain_stops == {V3_ID}
            assert component.control_state_dirty == fail
            doc = run_async(store.load(*key))
            assert doc["pending_stops"] == [V3_ID] and bool(doc.get("uncertain_stops")) != fail
            for plan in (PLAN_OUTSIDE, PLAN_INSIDE, PLAN_INSIDE):
                boot = _control_component({1: plan}, [_charger(release_state="released", pilot_status="B")], storage=StorageLocalFiles(directory, print), hypervolt_car_index=1)
                _tick_at(boot, CONTROL_NOW)
                _publish_fresh_hypervolt_plan(boot)
                _tick_at(boot, now)
                assert not _requests(boot) and boot.uncertain_stops == {V3_ID}
                assert run_async(store.load(*key))["uncertain_stops"] == [V3_ID]


def _check_hypervolt_repeat_stop(outcome, pending=False):
    """Reassert a STOP on the cached window while the new plan is unavailable."""
    import shutil
    import tempfile
    from storage import StorageLocalFiles

    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    stop = (V3_ID, "sync.apply", {"release": True})
    end = CONTROL_TZ.localize(datetime.datetime(2026, 10, 6, 1, 0))
    with tempfile.TemporaryDirectory() as directory:
        live = os.path.join(directory, "live")
        snapshot = os.path.join(directory, "at_send")
        os.mkdir(live)
        store = StorageLocalFiles(live, print)
        device = _charger(release_state="default", charging=True, pilot_status="C")
        component = _control_component({1: PLAN_INSIDE}, [device], storage=store, hypervolt_car_index=1)
        _tick_at(component, CONTROL_NOW)
        _publish_fresh_hypervolt_plan(component)
        _tick_at(component, component.base.plan_last_updated)
        component.base.plan_valid = False
        component.base.prediction_started = False
        _tick_at(component, end)
        assert _requests(component) == [stop]
        if not pending:
            apply_snapshot(device, {"release_state": "released"})
            device.charging, device.pilot_status = False, "B"
            component.base.plan_valid = True
            _tick_at(component, end + datetime.timedelta(minutes=1))
            component.base.plan_valid = False
            _tick_at(component, end + datetime.timedelta(minutes=2))
            # The app permits charging again before ordinary settlement sees the change.
            apply_snapshot(device, {"release_state": "default"})
            device.charging, device.pilot_status = True, "C"
        before = run_async(store.load(*key))
        assert before["released"] == [V3_ID] and before["held_cars"] == {V3_ID: 1}
        assert bool(before.get("pending_stops")) == pending
        save, request = store.save, component.transport.request

        async def persist(module, name, data):
            """Fail either the write before transmission or only the later timeout record."""
            if outcome == "save" or (outcome == "lost" and data.get("uncertain_stops")):
                return False
            saved = await save(module, name, data)
            if outcome == "deferred" and data.get("pending_stops"):
                await component.number_event(NUMBER, 10)
            return saved

        async def transmit(*args):
            """Keep only the ledger available to a new process at transmission."""
            shutil.copytree(live, snapshot)
            return await request(*args)

        if outcome == "refused":
            component.transport.errors["request"] = HypervoltRefusedError("refused")
        elif outcome == "lost":
            component.transport.errors["request"] = HypervoltTimeoutError("lost reply")
        elif outcome == "deferred" and pending:
            run_async(component.number_event(NUMBER, 10))
        with patch.object(store, "save", side_effect=persist), patch.object(component.transport, "request", side_effect=transmit):
            _tick_at(component, end + datetime.timedelta(minutes=3))
        assert _requests(component) == [stop] * (1 if outcome in ("save", "deferred") else 2), (outcome, _requests(component))
        assert component.released_by_predbat == {V3_ID} and component.held_cars == {V3_ID: 1}
        if outcome in ("save", "deferred", "refused"):
            assert component.pending_stops == ({V3_ID} if pending else set()), (outcome, pending)
            assert run_async(store.load(*key)) == before
            return

        at_send = run_async(StorageLocalFiles(snapshot, print).load(*key))
        assert at_send.get("pending_stops") == [V3_ID], at_send
        if outcome == "confirmed":
            apply_snapshot(device, {"release_state": "released"})
            device.charging, device.pilot_status = False, "B"
            component.base.plan_valid = True
            _tick_at(component, end + datetime.timedelta(minutes=4))
            assert not run_async(store.load(*key)).get("pending_stops")
        elif outcome == "lost":
            assert component.uncertain_stops == {V3_ID} and component.control_state_dirty
            assert run_async(store.load(*key)) == at_send
        restored = StorageLocalFiles(snapshot if outcome == "interrupted" else live, print)
        boot = _control_component({1: PLAN_OUTSIDE}, [_charger(release_state="released", pilot_status="B")], storage=restored, hypervolt_car_index=1)
        _tick_at(boot, CONTROL_NOW)
        _publish_fresh_hypervolt_plan(boot)
        _tick_at(boot, boot.base.plan_last_updated)
        boot.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "on", {"planned": PLAN_INSIDE})
        _tick_at(boot, CONTROL_NOW + datetime.timedelta(minutes=8))
        assert _requests(boot) == ([(V3_ID, "sync.apply", {"release": False})] if outcome == "confirmed" else []), _requests(boot)
        assert (V3_ID in boot.uncertain_stops) == (outcome != "confirmed")


def test_hypervolt_repeat_stop_ownership():
    """Each new STOP needs durable evidence. A failed retry must preserve earlier evidence."""
    for outcome in ("interrupted", "lost", "confirmed", "save", "deferred", "refused"):
        _check_hypervolt_repeat_stop(outcome)
    for outcome in ("deferred", "refused"):
        _check_hypervolt_repeat_stop(outcome, pending=True)


async def _cancel_stop_save(component, when, stage):
    """Cancel a real tick at the writer lock or either side of the file write, without freeing the obstruction."""
    store = component.storage
    save = store.save
    waiting = asyncio.Event()

    async def stall(*args):
        """Keep a second write blocked too, to catch a second wait in cancellation cleanup."""
        if stage == "after":
            assert await save(*args)
        waiting.set()
        await asyncio.Event().wait()

    if stage == "lock":
        await component.state_lock.acquire()
    try:
        with patch.object(store, "save", side_effect=stall) as writes, patch.object(HypervoltAPI, "now_utc_exact", new_callable=PropertyMock, return_value=when):
            tick = asyncio.create_task(component.control_tick(when))
            try:
                if stage == "lock":
                    await asyncio.sleep(0)
                else:
                    await asyncio.wait_for(waiting.wait(), timeout=2)
                assert not tick.done()
                tick.cancel()
                done, _ = await asyncio.wait({tick}, timeout=0.5)
                assert done and tick.cancelled(), "STOP cancellation waited on the blocked writer again"
                assert writes.await_count == (0 if stage == "lock" else 1)
            finally:
                if not tick.done():
                    tick.cancel()
                await asyncio.gather(tick, return_exceptions=True)
    finally:
        if stage == "lock":
            component.state_lock.release()


def _check_cancelled_stop(repeat, stage, action):
    """An app pause between preparation and retry is not evidence of an acknowledged STOP."""
    import shutil
    import tempfile
    from storage import StorageLocalFiles

    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    stop = (V3_ID, "sync.apply", {"release": True})
    allow = (V3_ID, "sync.apply", {"release": False})
    end = CONTROL_NOW + datetime.timedelta(minutes=90)
    minute = datetime.timedelta(minutes=1)
    with tempfile.TemporaryDirectory() as directory:
        store_path = os.path.join(directory, "live")
        os.mkdir(store_path)
        store = StorageLocalFiles(store_path, print)
        device = _charger(release_state="default", charging=True, pilot_status="C")
        component = _control_component({1: PLAN_INSIDE}, [device], storage=store, hypervolt_car_index=1)
        _tick_at(component, CONTROL_NOW)
        _publish_fresh_hypervolt_plan(component)
        _tick_at(component, component.base.plan_last_updated)
        component.base.plan_valid = component.base.prediction_started = False
        if repeat:
            _tick_at(component, end)
            apply_snapshot(device, {"release_state": "released"})
            device.charging, device.pilot_status = False, "B"
            component.base.plan_valid = True
            _tick_at(component, end + minute)
            component.base.plan_valid = False
            _tick_at(component, end + 2 * minute)
            apply_snapshot(device, {"release_state": "default"})
            device.charging, device.pilot_status = True, "C"
        prior = [stop] if repeat else []
        before = run_async(store.load(*key))
        component.control_state_dirty = action == "dirty"
        run_async(_cancel_stop_save(component, end + 3 * minute, stage))
        assert _requests(component) == prior and component.held_cars == {V3_ID: 1}
        assert component.pending_stops == {V3_ID}
        document = run_async(store.load(*key))
        if stage == "after":
            assert document["pending_stops"] == [V3_ID] and document["held_cars"] == {V3_ID: 1}
            # Restart on a copy. Its own uncertainty save must not repair the original session.
            snapshot = shutil.copytree(store_path, os.path.join(directory, "snapshot"))
            restored = _control_component({1: PLAN_INSIDE}, [_charger(release_state="released", pilot_status="B")], storage=StorageLocalFiles(snapshot, print), hypervolt_car_index=1)
            _tick_at(restored, CONTROL_NOW)
            _publish_fresh_hypervolt_plan(restored)
            _tick_at(restored, restored.base.plan_last_updated)
            assert restored.uncertain_stops == {V3_ID} and not _requests(restored)
        else:
            assert document == before
        if action == "retry":
            # Neither a successful unrelated save nor a second interruption authorises a command.
            assert run_async(component.save_control_state())
            with patch.object(store, "save", return_value=False):
                _tick_at(component, end + 5 * minute)
            assert _requests(component) == prior, "failed preparation sent a STOP"
            assert component.pending_stops == {V3_ID} and component.held_cars == {V3_ID: 1}
            run_async(_cancel_stop_save(component, end + 5 * minute, "before"))
            assert run_async(component.save_control_state())
            save = store.save

            async def withdraw(*args):
                """Withdraw control while the retry's marker is being written."""
                result = await save(*args)
                component.charger_control_enabled = False
                return result

            with patch.object(store, "save", side_effect=withdraw):
                _tick_at(component, end + 6 * minute)
            assert _requests(component) == prior and not component.charger_control_enabled
            component.charger_control_enabled = True
            device.permission_at = time.time() - STALE_SECONDS - 1
            _tick_at(component, end + 7 * minute)
            assert _requests(component) == prior, "session traffic cannot refresh permission"
            apply_snapshot(device, {"release_state": "default"})
            run_async(_cancel_stop_save(component, end + 8 * minute, "lock"))
            with patch.object(store, "save", wraps=store.save) as writes:
                _tick_at(component, end + 9 * minute)
            assert writes.await_count == 1 and run_async(store.load(*key))["pending_stops"] == [V3_ID]
            prior.append(stop)
            assert _requests(component) == prior
        apply_snapshot(device, {"release_state": "released"})
        device.charging, device.pilot_status = False, "B"
        component.base.plan_valid = True
        component.base.plan_last_updated = end + 10 * minute
        _tick_at(component, component.base.plan_last_updated)
        assert _requests(component) == prior
        run_async(component.publish_data())
        for entity in (SWITCH, "sensor.{}_status".format(component.entity_prefix(device))):
            attributes = component.base.entities[entity]["attributes"]
            assert attributes["automatic_stop_confirmed"] == (action == "retry"), "a cancelled save cannot confirm a STOP"
            assert attributes["ownership_uncertain"] == attributes["automatic_release_blocked"] == (action != "retry")
        component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot_1", "on", {"planned": PLAN_OUTSIDE})
        _tick_at(component, end + 61 * minute)
        if action != "retry":
            assert _requests(component) == prior, "automatic ALLOW over an external pause"
            assert run_async(store.load(*key))["uncertain_stops"] == [V3_ID]
            _manual_hypervolt_switch(component, "turn_on")
        assert _requests(component) == prior + [allow]
        assert not component.pending_stops and not component.uncertain_stops
        assert not run_async(store.load(*key)).get("pending_stops")


def test_hypervolt_cancelled_stop_preparation():
    """Both first and repeated stops need durable preparation, a reply and a fresh pause."""
    for repeat in (False, True):
        for stage in ("before", "after", "lock"):
            for action in ("pause", "dirty", "retry"):
                _check_cancelled_stop(repeat, stage, action)


def test_hypervolt_queued_control_ownership():
    """Keep other chargers independent while saving a STOP or handing a confirmed stop back."""
    stop = (V3_ID, "sync.apply", {"release": True})
    allow = (V3_ID, "sync.apply", {"release": False})
    for hand_back in (False, True):
        for target in ("peer", "same", "global", "unknown", "removed", "mixed"):
            first, peer = [_charger(key, release_state="default", pilot_status="C", charging=True) for key in (V3_ID, OTHER_ID)]
            store = _Storage()
            component = _control_component({0: PLAN_OUTSIDE, 1: PLAN_INSIDE}, [peer, first], storage=store)
            save = store.save

            async def queue_action():
                """Only a positively identified peer may be ignored by the automatic writer."""
                if target == "global":
                    await component.switch_event("switch.predbat_hypervolt_control", "turn_off")
                else:
                    key = {"same": V3_ID, "unknown": OTHER_ID + "1"}.get(target, OTHER_ID)
                    if target == "removed":
                        component.update_car_order([V3_ID])
                    await component.number_event(NUMBER.replace(V3_ID, key), 10)
                    if target == "mixed":
                        await component.switch_event(SWITCH, "turn_off")

            async def save_and_queue(*args):
                """Emulate a service call arriving while the ownership write is still outstanding."""
                if not component.queued_events:
                    await queue_action()
                return await save(*args)

            if hand_back:
                _tick_at(component, CONTROL_NOW)
                assert _requests(component) == [stop]
                apply_snapshot(first, {"release_state": "released"})
                first.charging, first.pilot_status = False, "B"
                _tick_at(component, CONTROL_NOW)
                component.charger_control_enabled = False
                run_async(queue_action())
                _tick_at(component, CONTROL_NOW)
                expected = [stop, allow] if target == "peer" else [stop]
            else:
                with patch.object(store, "save", side_effect=save_and_queue):
                    _tick_at(component, CONTROL_NOW)
                expected = [stop] if target == "peer" else []
            assert _requests(component) == expected, (hand_back, target, _requests(component))
            assert component.released_by_predbat == ({V3_ID} if hand_back != (target == "peer") else set())
            assert component.pending_stops == ({V3_ID} if not hand_back and target == "peer" else set())
            assert len(component.queued_events) == (2 if target == "mixed" else 1)
            if target == "peer":
                run_async(component.process_events())
                assert _requests(component) == expected + [(OTHER_ID, "sync.apply", {"max_current": 10000})]


def test_hypervolt_cancelled_stop_peer():
    """A positional peer can still stop, confirm and resume while the first charger needs manual recovery."""
    store = _Storage()
    first, peer = [_charger(key, release_state="default", pilot_status="C", charging=True) for key in (V3_ID, OTHER_ID)]
    component = _control_component({0: PLAN_OUTSIDE, 1: PLAN_OUTSIDE}, [peer, first], storage=store)
    run_async(_cancel_stop_save(component, CONTROL_NOW, "before"))
    assert not _requests(component)
    apply_snapshot(first, {"release_state": "released"})
    first.charging, first.pilot_status = False, "B"
    _tick_at(component, CONTROL_NOW)
    stop = (OTHER_ID, "sync.apply", {"release": True})
    assert _requests(component) == [stop]
    apply_snapshot(peer, {"release_state": "released"})
    peer.charging, peer.pilot_status = False, "B"
    _tick_at(component, CONTROL_NOW)
    assert component.charger_attributes(peer, "status")["automatic_stop_confirmed"]
    for suffix in ("", "_1"):
        component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot" + suffix, "on", {"planned": PLAN_INSIDE})
    _tick_at(component, CONTROL_NOW)
    assert _requests(component) == [stop, (OTHER_ID, "sync.apply", {"release": False})], _requests(component)
    assert component.uncertain_stops == {V3_ID}
    _manual_hypervolt_switch(component, "turn_off")
    assert component.manual_pauses == {V3_ID} and not component.pending_stops and not component.uncertain_stops


def test_hypervolt_cancelled_export_preparation():
    """An interrupted export save cannot confer release authority over a later app pause."""
    import tempfile
    from storage import StorageLocalFiles

    for stage in ("before", "after", "lock"):
        with tempfile.TemporaryDirectory() as directory:
            component = _restart_hold_component(StorageLocalFiles(directory, print), "default")
            _tick_at(component, CONTROL_NOW)
            run_async(_cancel_stop_save(component, CONTROL_NOW, stage))
            apply_snapshot(component.transport.chargers[V3_ID], {"release_state": "released"})
            _tick_at(component, CONTROL_NOW)
            component.base.args["car_charging_cancel_for_export"] = False
            _tick_at(component, CONTROL_NOW)
            assert not _requests(component), "cancelled preparation must not release a user pause at export end"


def test_hypervolt_refused_first_export_stop():
    """A refused first STOP leaves only a prepared hold, with nothing to release or recover."""
    import tempfile
    from storage import StorageLocalFiles

    with tempfile.TemporaryDirectory() as directory:
        store = StorageLocalFiles(directory, print)
        component = _restart_hold_component(store, "default")
        _tick_at(component, CONTROL_NOW)
        component.transport.errors["request"] = HypervoltRefusedError("refused")
        _tick_at(component, CONTROL_NOW)
        assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})]
        doc = run_async(store.load(HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE))
        for hold in (component.charger_control_force_holds[V3_ID], doc["force_holds"][V3_ID]):
            assert hold["saved"] == {"prepared": True} and hold["stopped"] is False, hold
        boot = _restart_hold_component(StorageLocalFiles(directory, print), "default", switch=False)
        assert not boot.uncertain_stops
        _tick_at(boot, CONTROL_NOW)
        assert not boot.uncertain_stops and not _requests(boot)


def test_hypervolt_export_stop_evidence():
    """A lost export STOP reply cannot earn release authority on either side of the next observation."""
    import tempfile
    from storage import StorageLocalFiles

    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    for history in ("session", "restart_after", "restart_before", "confirmed", "already_paused"):
        with tempfile.TemporaryDirectory() as directory:
            store = StorageLocalFiles(directory, print)
            component = _restart_hold_component(store, "released" if history == "already_paused" else "default")
            ambiguous = history not in ("confirmed", "already_paused")
            if ambiguous:
                component.transport.errors["request"] = HypervoltTimeoutError("lost export stop")
            _tick_at(component, CONTROL_NOW)
            _tick_at(component, CONTROL_NOW)
            expected = [] if history == "already_paused" else [(V3_ID, "sync.apply", {"release": True})]
            assert _requests(component) == expected
            if history != "restart_before":
                apply_snapshot(component.transport.chargers[V3_ID], {"release_state": "released"})
                _tick_at(component, CONTROL_NOW)
            before = run_async(store.load(*key))
            if history in ("restart_before", "restart_after", "confirmed"):
                component = _restart_hold_component(StorageLocalFiles(directory, print), "released", switch=False)
                expected = []
            component.base.args["car_charging_cancel_for_export"] = False
            _tick_at(component, CONTROL_NOW)
            if history == "confirmed":
                expected.append((V3_ID, "sync.apply", {"release": False}))
            assert _requests(component) == expected, (history, _requests(component))
            if ambiguous:
                hold = before["force_holds"][V3_ID]
                assert before["uncertain_stops"] == [V3_ID] and hold["saved"] == {"release_state": "default"}
                assert component.uncertain_stops == {V3_ID} and run_async(store.load(*key))["uncertain_stops"] == [V3_ID]
                _manual_hypervolt_switch(component, "turn_on")
                assert _requests(component) == expected + [(V3_ID, "sync.apply", {"release": False})]
                assert not component.uncertain_stops and not run_async(store.load(*key)).get("uncertain_stops")
            else:
                assert not component.uncertain_stops


def test_hypervolt_recovery_supplier_races():
    """A claim on the original car or during the request must never create an empty reservation on disk."""
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    store = _Storage()
    store.data[key] = {"pending_stops": [V3_ID], "released": [V3_ID], "held_cars": {V3_ID: 1}}
    device = _charger(release_state="released", pilot_status="B")
    component = _control_component({0: PLAN_INSIDE, 1: PLAN_INSIDE}, [device], storage=store)
    _tick_at(component, CONTROL_NOW)
    assert component.manual_car(device) == 0 and component.held_cars[V3_ID] == 1
    end = CONTROL_NOW + datetime.timedelta(minutes=20)
    _set_supplier_dispatch(component, 1, CONTROL_NOW, end)
    _manual_hypervolt_switch(component, "turn_on")
    assert not _requests(component) and component.uncertain_stops == {V3_ID}, _requests(component)
    component, device, store = _recoverable_unit()
    request = component.transport.request
    store.log = []

    async def claim(*args):
        """Take over only after the permitted request is already in flight."""
        _set_supplier_dispatch(component, 1, CONTROL_NOW, end)
        return await request(*args)

    with patch.object(component.transport, "request", side_effect=claim):
        _manual_hypervolt_switch(component, "turn_on")
    assert _requests(component) == [(V3_ID, "sync.apply", {"release": False})]
    assert all(data.get("uncertain_stops") == [V3_ID] for _, data in store.log), store.log
    assert component.uncertain_stops == {V3_ID} and store.data[key]["uncertain_stops"] == [V3_ID]


def test_hypervolt_export_stop_reassertion():
    """An older export confirmation cannot vouch for a second STOP after charging resumed."""
    key = (HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
    for error in (HypervoltTimeoutError, HypervoltRefusedError, HypervoltDisconnectedError):
        store = _Storage([])
        component = _restart_hold_component(store, "default")
        _tick_at(component, CONTROL_NOW)
        _tick_at(component, CONTROL_NOW)
        charger = component.transport.chargers[V3_ID]
        apply_snapshot(charger, {"release_state": "released"})
        _tick_at(component, CONTROL_NOW)
        assert store.data[key]["force_holds"][V3_ID]["stopped"]
        apply_snapshot(charger, {"release_state": "default"})
        component.transport.errors["request"] = error("second stop")
        save = store.save

        async def fail_after_send(module, name, data):
            """Keep only the successful pre-send file when saving the lost reply fails."""
            if data.get("uncertain_stops"):
                return False
            return await save(module, name, data)

        with patch.object(store, "save", side_effect=fail_after_send):
            _tick_at(component, CONTROL_NOW)
        assert _requests(component) == [(V3_ID, "sync.apply", {"release": True})] * 2
        ambiguous = error is HypervoltTimeoutError
        assert store.data[key]["force_holds"][V3_ID]["stopped"] != ambiguous
        boot = _restart_hold_component(store, "released", switch=False)
        _tick_at(boot, CONTROL_NOW)
        assert _requests(boot) == ([] if ambiguous else [(V3_ID, "sync.apply", {"release": False})])
        assert (V3_ID in boot.uncertain_stops) == ambiguous


def test_hypervolt(my_predbat=None):
    """Run every Hypervolt test."""
    print("=" * 70)
    print("Hypervolt tests")
    print("=" * 70)
    test_hypervolt_shutdown_preserves_accepted_pause()
    test_hypervolt_pause_save_barrier()
    test_hypervolt_rediscovered_pause_rechecks_save()
    test_hypervolt_shutdown_during_rediscovered_pause()
    test_hypervolt_current_session_stop_evidence()
    test_hypervolt_lost_reply_round_trip()
    test_hypervolt_repeat_stop_ownership()
    test_hypervolt_cancelled_stop_preparation()
    test_hypervolt_cancelled_export_preparation()
    test_hypervolt_cancelled_stop_peer()
    test_hypervolt_queued_control_ownership()
    test_hypervolt_refused_first_export_stop()
    test_hypervolt_export_stop_evidence()
    test_hypervolt_recovery_supplier_races()
    test_hypervolt_export_stop_reassertion()
    test_api_version_from_id()
    test_sign_in()
    test_token_reused_then_refreshed()
    test_refresh_rejected_then_sign_in()
    test_bad_credentials()
    test_list_chargers()
    test_sync_login_and_state_requests()
    test_login_refused()
    test_request_reply()
    test_request_error_reply()
    test_request_error_reply_v3_shape()
    test_request_timeout()
    test_late_reply_is_ignored()
    test_reader_skips_bad_json()
    test_replies_and_pushes_reach_on_message()
    test_raw_log_redacts_token()
    test_close_cancels_readers()
    test_apply_snapshot()
    test_apply_snapshot_ignores_bad_items()
    test_apply_session_power()
    test_session_energy_holds_and_resets()
    test_session_energy_v3_without_session_id()
    test_session_key()
    test_session_energy_unknown_after_restart()
    test_restart_history_counts_session_once()
    test_publishes_unavailable_session_energy_until_known()
    test_apply_pilot()
    test_connected_state_unknown_until_pilot()
    test_apply_plugncharge()
    test_status_text()
    test_charge_mode_options()
    test_captured_payloads()
    test_captured_v3_payloads()
    test_on_message_updates_charger()
    test_backoff_sequence()
    test_reconnects_with_backoff()
    test_drop_fails_pending_commands()
    test_reconnect_stops_on_auth_failure()
    test_successful_sign_in_clears_auth_failed()
    test_session_socket_only_for_api_2()
    test_promotion_to_api_3()
    test_reconnect_all_uses_new_token()
    test_probe_and_reconnect_one()
    test_command_builders()
    test_component_registration()
    test_component_missing_credentials()
    test_run_first_signs_in_lists_and_connects()
    test_run_refreshes_token()
    test_run_restarts_readers_after_auth_recovery()
    test_short_lived_token_not_due()
    test_concurrent_authenticate_makes_one_request()
    test_run_probes_then_reconnects_stale()
    test_run_lists_chargers_every_30_minutes()
    test_run_auth_failure_after_start()
    test_publishes_one_charger()
    test_publishes_two_chargers()
    test_update_success_only_when_fresh()
    test_final_closes_transport()
    test_controls_queue_rather_than_call()
    test_switch_charging()
    test_hypervolt_interrupted_ownership_round_trip()
    test_hypervolt_recovery_gates()
    test_hypervolt_recovery_commit_and_new_pause()
    test_hypervolt_uncertain_current_plan_and_peer()
    test_hypervolt_late_pause_supersedes_queued_allow()
    test_hypervolt_manual_order_and_interruption()
    test_number_current_clamps_and_ignores_junk()
    test_select_charge_mode_by_api_version()
    test_control_refused_logged_with_reason()
    test_charger_for_entity_requires_whole_id()
    test_automatic_config_two_chargers()
    test_automatic_config_keeps_user_values()
    test_automatic_config_disabled()
    test_automatic_config_runs_once_per_order()
    test_automatic_config_api_2_info()
    test_hypervolt_minute_stop_cancellation()
    test_explicit_car_wiring_and_control()
    test_explicit_car_rejects_unsafe_assignments()
    test_explicit_car_cancellation_and_reassignment()
    test_explicit_car_late_dispatch_conflict()
    test_explicit_supplier_hand_back_waits_for_dispatch()
    test_explicit_stop_survives_delayed_telemetry_and_restart()
    test_explicit_normal_settlement_waits_for_stop_confirmation()
    test_explicit_plan_preserves_manual_pause()
    test_explicit_read_only_blocks_held_and_manual_writes()
    test_explicit_car_keeps_configured_monitoring_sensors()
    test_explicit_car_ct_power_keeps_control_on_assigned_hardware()
    test_explicit_car_ct_power_keeps_wiring_guards()
    test_explicit_ownership_requires_writable_storage()
    test_manual_pause_late_permission()
    test_manual_pause_definite_failure()
    test_manual_pause_export_and_supplier()
    test_manual_pause_interrupted_transfer()
    test_manual_pause_hardware_and_storage()
    test_manual_pause_visible_recovery()
    test_manual_switch_gate_timing()
    test_manual_switch_rejection_visible()
    test_manual_resume_feedback()
    test_explicit_manual_switch_takes_ownership_of_owned_stop()
    test_legacy_explicit_hold_waits_for_unambiguous_hardware()
    test_supplier_normal_hand_back_respects_cancellation()
    test_supplier_export_hand_back_respects_cancellation()
    test_supplier_export_hand_back_respects_restored_deadline()
    test_supplier_hand_back_defers_after_car_index_changes()
    test_explicit_rebind_plan_lifecycle()
    test_pending_stop_rebind()
    test_pending_stop_late_snapshot()
    test_pending_stop_replacement()
    test_pending_stop_changed_car()
    test_invalid_idle_plan_stop()
    test_invalid_plan_loses_assignment()
    test_explicit_read_only_event_reason()
    test_explicit_export_pause_ownership()
    test_explicit_export_storage_failure()
    test_explicit_manual_pause_during_export()
    test_explicit_restored_export_clears_ledger()
    test_explicit_stop_not_sent()
    test_explicit_stop_rechecks_binding_after_save()
    test_explicit_car_owned_charge_stops_while_planner_busy()
    test_explicit_replacement_after_component_restart()
    test_suspended_hypervolt_hands_back_restored_export_hold()
    test_explicit_car_recovers_when_second_charger_is_removed()
    test_explicit_car_replacement_and_rediscovery()
    test_explicit_zero_and_guest_assignment()
    test_explicit_car_conflicts_with_another_controller()
    if my_predbat is not None:
        test_explicit_car_two_car_planning(my_predbat)
        test_explicit_car_ct_power_combines_watts_and_kilowatts(my_predbat)
    test_control_needs_automatic()
    test_control_starts_inside_window()
    test_control_stops_outside_window()
    test_control_stops_waiting_car()
    test_control_waits_for_pilot_status()
    test_control_forgets_unplugged()
    test_control_skips_stale_and_unplanned()
    test_control_is_per_car()
    test_control_one_command_per_run()
    test_control_releases_on_read_only_and_switch_off()
    test_control_state_survives_restart()
    test_control_switch_published_only_when_available()
    test_control_switch_state_survives_restart()
    test_control_without_storage_still_works()
    test_control_state_load_is_retried()
    test_control_failure_does_not_fail_run()
    test_hypervolt_force_hold_stops_then_releases()
    test_hypervolt_force_hold_leaves_a_user_stop_alone()
    test_hypervolt_force_hold_needs_automatic()
    test_hypervolt_force_hold_runs_without_control()
    test_hypervolt_force_hold_survives_a_restart()
    test_hypervolt_force_hold_waits_for_the_release_state()
    test_hypervolt_force_saved_is_json()
    test_hypervolt_force_stale_defers()
    test_released_charger_reads_connected_without_pilot()
    test_octopus_drives_car_leaves_charger_alone()
    test_octopus_drives_car_follows_dispatches()
    test_octopus_drives_charger_hands_it_back()
    test_octopus_cannot_tell_drives_charger_with_control_true()
    test_guest_charging_releases_and_publishes()
    test_drift_is_reapplied()
    test_release_retried_after_stale_charger()
    test_release_with_unknown_state_is_sent()
    test_stale_release_is_quiet_and_kept_owed()
    test_axle_read_only_releases()
    test_string_error_reply_fails_caller_and_reader_survives()
    test_reader_survives_a_handler_exception()
    test_link_alive_and_dead_link_restarted()
    test_login_error_reply_is_a_refusal()
    test_request_send_failure_is_api_error()
    test_sign_in_backs_off_after_auth_failure()
    test_quiet_charger_probed_before_stale()
    test_unplugged_released_charger_is_released()
    test_read_only_comes_from_get_arg()
    test_refused_stop_does_not_hold_connected()
    test_refused_sign_in_not_retried_by_readers()
    test_session_reader_does_not_sign_in()
    test_empty_account_reports_started()
    test_discovery_record()
    test_discovery_firmware_reported_when_known()
    test_discovery_name_never_reported()
    test_discovery_empty_account_files_nothing()
    test_discovery_second_charger_refiles()
    test_discovery_filed_when_chargers_stale()
    test_discovery_round_trip()
    print("=" * 70)
    return False
