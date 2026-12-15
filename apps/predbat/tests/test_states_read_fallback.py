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
The full state read falls back to the web socket, and is retried when it fails (#6622).

Home Assistant answers GET /api/states with a 500 when any one entity's state cannot be serialised. Predbat's
only full read was that one request at start-up, never retried, so the cache held only the entities that
changed afterwards and every other one read as missing ('None'), which also disabled every re: setting.
"""

import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import WSMsgType

from ha import HA_WS_MAX_MSG_BYTES, STATES_REFRESH_RETRY_SECONDS
from http_sync import HttpTimeout, run_async
from tests.test_hainterface_common import MockBase, create_ha_interface, create_mock_requests_response
from tests.test_hainterface_websocket import create_mock_websocket_message

STATES = [
    {"entity_id": "sensor.battery", "state": "50", "attributes": {"unit_of_measurement": "%"}},
    {"entity_id": "sensor.car_energy", "state": "27.4", "attributes": {"unit_of_measurement": "kWh"}},
]


def _interface():
    """An HAInterface with a key and no outstanding read."""
    interface = create_ha_interface(MockBase(), ha_key="test_key", ha_url="http://localhost:8123")
    interface.state_data = {}
    return interface


def _rest_500():
    """The reply Home Assistant gave in #6622: a 500 whose body is not JSON."""
    return create_mock_requests_response(500, json_error=True, text="500 Internal Server Error\n\nServer got itself in trouble")


def test_update_states_websocket_fallback(my_predbat=None):
    """update_states() reads the states over the web socket when /api/states fails"""
    print("*** Running test: update_states() falls back to the web socket get_states (#6622)")
    failed = 0

    interface = _interface()
    interface.get_states_websocket = lambda: list(STATES)
    with patch("ha.http_get", return_value=_rest_500()):
        result = interface.update_states()
    if result is not True:
        print("ERROR: a read the web socket answered should succeed, got {}".format(result))
        failed = 1
    elif set(interface.state_data) != {"sensor.battery", "sensor.car_energy"}:
        print("ERROR: the web socket's states should fill the cache, got {}".format(sorted(interface.state_data)))
        failed = 1
    elif interface.states_refresh_pending:
        print("ERROR: a read that succeeded should not owe another")
        failed = 1
    elif not any("over the web socket" in log for log in interface.base.log_messages):
        print("ERROR: the fallback should be logged")
        failed = 1

    # The web socket is not asked when /api/states works
    interface = _interface()
    asked = []
    interface.get_states_websocket = lambda: asked.append(True)
    with patch("ha.http_get", return_value=create_mock_requests_response(200, list(STATES))):
        result = interface.update_states()
    if result is not True or asked or len(interface.state_data) != 2:
        print("ERROR: a working /api/states should be used alone, result {} web socket asked {}".format(result, bool(asked)))
        failed = 1

    # With no answer, or a gateway's restart status, the web socket is down too and is not asked
    for name, reply in [("502", create_mock_requests_response(502)), ("timeout", None)]:
        interface = _interface()
        asked = []
        interface.get_states_websocket = lambda: asked.append(True)
        if reply is None:
            with patch("ha.http_get", side_effect=HttpTimeout("Mocked timeout")):
                interface.update_states()
        else:
            with patch("ha.http_get", return_value=reply):
                interface.update_states()
        if asked:
            print("ERROR: a {} from /api/states should not ask the web socket".format(name))
            failed = 1

    # A 500 answered over the web socket is not an outage
    interface = _interface()
    interface.get_states_websocket = lambda: list(STATES)
    with patch("ha.http_get", return_value=_rest_500()):
        interface.update_states()
    if interface.outage.since is not None:
        print("ERROR: a read the web socket answered should end the outage the 500 started")
        failed = 1

    if not failed:
        print("OK: web socket fallback fills the cache, and is only used when Home Assistant answered /api/states with an error")
    return failed


def test_update_states_failure_owes_read(my_predbat=None):
    """A read that fails both ways is owed, so the 15-second loop retries it, spaced out"""
    print("*** Running test: a failed full state read is retried (#6622)")
    failed = 0

    interface = _interface()
    interface.get_states_websocket = lambda: None
    before = time.monotonic()
    with patch("ha.http_get", return_value=_rest_500()):
        result = interface.update_states()
    if result is not False:
        print("ERROR: a read that failed both ways should return False, got {}".format(result))
        failed = 1
    elif not interface.states_refresh_pending or interface.states_refresh_since is None:
        print("ERROR: a failed read should be owed, so it is retried")
        failed = 1
    elif not interface.states_refresh_retry_at or interface.states_refresh_retry_at < before + STATES_REFRESH_RETRY_SECONDS:
        print("ERROR: the retry should wait {} seconds, retry_at {}".format(STATES_REFRESH_RETRY_SECONDS, interface.states_refresh_retry_at))
        failed = 1

    # An already-owed read keeps its start time, so its wait for Home Assistant to start still ends
    interface = _interface()
    interface.get_states_websocket = lambda: None
    interface.states_refresh_pending = True
    interface.states_refresh_since = 123.0
    with patch("ha.http_get", return_value=_rest_500()):
        interface.update_states()
    if interface.states_refresh_since != 123.0:
        print("ERROR: an owed read's start time should be kept, got {}".format(interface.states_refresh_since))
        failed = 1

    # Through the retry path, which clears pending before it reads, a failure still keeps the first failure's start
    interface = _interface()
    interface.get_states_websocket = lambda: None
    interface.ha_core_running = lambda: False
    interface.states_refresh_pending = True
    interface.states_refresh_since = 123.0
    with patch("ha.http_get", return_value=_rest_500()):
        interface.refresh_states_after_reconnect()
    if interface.states_refresh_since != 123.0 or not interface.states_refresh_pending:
        print("ERROR: a failed retry should keep the first failure's start time, got {}".format(interface.states_refresh_since))
        failed = 1

    # The retry is held until retry_at, then made, and a success clears the spacing
    interface = _interface()
    interface.ha_core_running = lambda: True
    reads = []

    def update_states():
        """Stand in for the full state read, succeeding."""
        reads.append(True)
        interface.states_refresh_retry_at = None
        return True

    interface.update_states = update_states
    interface.states_refresh_pending = True
    interface.states_refresh_since = time.monotonic()
    interface.states_refresh_retry_at = time.monotonic() + STATES_REFRESH_RETRY_SECONDS
    if interface.refresh_states_after_reconnect() or reads:
        print("ERROR: the retry should be held until retry_at")
        failed = 1
    interface.states_refresh_retry_at = time.monotonic() - 1
    if not interface.refresh_states_after_reconnect() or len(reads) != 1 or interface.states_refresh_pending:
        print("ERROR: once retry_at has passed the owed read should be made and cleared, reads {}".format(len(reads)))
        failed = 1

    # A read that raises is spaced out too
    interface = _interface()
    interface.ha_core_running = lambda: True

    def update_states_raises():
        """Stand in for a full state read that raises."""
        raise RuntimeError("bad item")

    interface.update_states = update_states_raises
    interface.states_refresh_pending = True
    interface.states_refresh_since = time.monotonic()
    interface.refresh_states_after_reconnect()
    if not interface.states_refresh_pending or not interface.states_refresh_retry_at or interface.states_refresh_retry_at <= time.monotonic():
        print("ERROR: a read that raises should stay owed and wait before the next try")
        failed = 1

    if not failed:
        print("OK: a failed read is owed, kept to its start time, and retried once a minute")
    return failed


def test_get_states_websocket(my_predbat=None):
    """get_states_websocket() queues a get_states command and returns its list"""
    print("*** Running test: get_states_websocket() (#6622)")
    failed = 0

    interface = _interface()
    interface.websocket_active = False
    interface.api_started = False
    if interface.get_states_websocket() is not None or interface.ws_command_queue:
        print("ERROR: without a connected web socket nothing should be queued")
        failed = 1

    def answer(interface, success, response, error=None):
        """Play socketLoop: take the queued command and answer it."""
        for _ in range(200):
            with interface.ws_pending_lock:
                if interface.ws_command_queue:
                    command = interface.ws_command_queue.pop(0)
                    break
            time.sleep(0.01)
        else:
            return
        domain, _service, _data, _return_response, event, result_holder = command
        result_holder["command"] = domain
        result_holder["success"] = success
        result_holder["response"] = response
        result_holder["error"] = error
        event.set()

    for success, response, error, expect in [(True, list(STATES), None, STATES), (False, None, None, None), (False, None, "connection_lost", None)]:
        interface = _interface()
        interface.websocket_active = True
        interface.api_started = True
        thread = threading.Thread(target=answer, args=(interface, success, response, error))
        thread.start()
        result = interface.get_states_websocket()
        thread.join()
        if result != expect:
            print("ERROR: a reply success={} error={} should give {}, got {}".format(success, error, expect, result))
            failed = 1

    if not failed:
        print("OK: get_states_websocket() returns the states, or None on failure")
    return failed


def test_socketloop_get_states(my_predbat=None):
    """socketLoop sends get_states, routes its list result, raises the message size limit, and a reconnect keeps the retry spacing"""
    print("*** Running test: socketLoop get_states command and list result (#6622)")
    failed = 0

    interface = _interface()
    interface.ws_connected_before = True
    interface.states_refresh_retry_at = time.monotonic() + 1000

    mock_ws = MagicMock()
    mock_ws.send_json = AsyncMock()
    queued_event = threading.Event()
    queued_result = {"response": None, "success": None, "error": None, "ha_error": None}
    call_count = [0]

    async def mock_receive():
        """Answer auth, then the get_states command with a list, then close."""
        call_count[0] += 1
        if call_count[0] == 1:
            with interface.ws_pending_lock:
                interface.ws_command_queue.append(("get_states", None, None, True, queued_event, queued_result))
            return create_mock_websocket_message(WSMsgType.TEXT, {"type": "auth_ok"})
        if call_count[0] == 2:
            sent_id = None
            for call in mock_ws.send_json.call_args_list:
                payload = call.args[0]
                if payload.get("type") == "get_states":
                    sent_id = payload.get("id")
            if sent_id is None:
                raise AssertionError("get_states was never sent by socketLoop")
            return create_mock_websocket_message(WSMsgType.TEXT, {"type": "result", "id": sent_id, "success": True, "result": list(STATES)})
        interface.api_stop = True
        return create_mock_websocket_message(WSMsgType.CLOSED, None)

    mock_ws.receive = mock_receive

    async def mock_sleep(delay):
        """Stop instead of waiting to reconnect."""
        interface.api_stop = True

    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock()
        mock_session.ws_connect.return_value.__aenter__ = AsyncMock(return_value=mock_ws)
        mock_session.ws_connect.return_value.__aexit__ = AsyncMock()
        mock_session_class.return_value = mock_session

        with patch("ha.asyncio.sleep", new=mock_sleep):
            run_async(interface.socketLoop())

    sent = [call.args[0] for call in mock_ws.send_json.call_args_list]
    if {"id": next((m["id"] for m in sent if m.get("type") == "get_states"), None), "type": "get_states"} not in sent:
        print("ERROR: socketLoop should send a bare get_states command, sent {}".format(sent))
        failed = 1
    if not queued_event.is_set() or queued_result.get("success") is not True or queued_result.get("response") != STATES:
        print("ERROR: the get_states list should reach the caller, got {}".format(queued_result))
        failed = 1
    if any("exception in update loop" in log for log in interface.base.log_messages):
        print("ERROR: a list result should not break the web socket loop")
        failed = 1
    if mock_session.ws_connect.call_args.kwargs.get("max_msg_size") != HA_WS_MAX_MSG_BYTES:
        print("ERROR: the web socket should accept messages up to {} bytes, got {}".format(HA_WS_MAX_MSG_BYTES, mock_session.ws_connect.call_args))
        failed = 1
    if interface.states_refresh_retry_at is None or not interface.states_refresh_pending:
        print("ERROR: a reconnect should owe a read but keep a failed read's retry spacing, so a get_states that breaks the socket is not retried every tick")
        failed = 1

    if not failed:
        print("OK: get_states sent and its list routed back; message size raised; reconnect keeps the retry spacing")
    return failed


def test_api_call_logs_error_body(my_predbat=None):
    """An error reply that is not JSON has its body logged, so Home Assistant's own reason is seen (#6622)"""
    print("*** Running test: api_call() logs an error reply's body (#6622)")
    failed = 0

    interface = _interface()
    with patch("ha.http_get", return_value=create_mock_requests_response(500, json_error=True, text="500 Internal Server Error\n\n" + "x" * 1000)):
        result = interface.api_call("/api/states")
    line = next((log for log in interface.base.log_messages if "Failed to decode response" in log), "")
    if result is not None:
        print("ERROR: an undecodable reply should give None, got {}".format(result))
        failed = 1
    elif "500 Internal Server Error x" not in line:
        print("ERROR: the error body should be logged on one line, got {}".format(line))
        failed = 1
    elif "x" * 400 in line:
        print("ERROR: the logged body should be cut short")
        failed = 1

    # A 200 that is not JSON is not dumped into the log
    interface = _interface()
    with patch("ha.http_get", return_value=create_mock_requests_response(200, json_error=True, text="<html>not json</html>")):
        interface.api_call("/api/states")
    line = next((log for log in interface.base.log_messages if "Failed to decode response" in log), "")
    if "not json" in line:
        print("ERROR: a successful reply's body should not be logged, got {}".format(line))
        failed = 1

    if not failed:
        print("OK: an error body is logged, cut short; a 200's is not")
    return failed
