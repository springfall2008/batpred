# fmt: off
"""
Unit tests for HAInterface websocket methods.

Tests cover:
- socketLoop() connection, auth, message processing
- Event handling (state_changed, call_service)
- Error handling and reconnection logic
"""

from unittest.mock import patch, MagicMock, AsyncMock
from aiohttp import ClientConnectionError, WSMsgType, WSServerHandshakeError
import json

import asyncio
import time

from ha import HA_OUTAGE_LIMIT_SECONDS
from hass import Hass

from tests.test_hainterface_common import MockBase, create_ha_interface, make_fake_time
from tests.test_infra import run_async


def create_mock_websocket_message(msg_type, data):
    """Helper to create mock websocket messages"""
    mock_msg = MagicMock()
    mock_msg.type = msg_type
    if msg_type == WSMsgType.TEXT:
        mock_msg.data = json.dumps(data) if isinstance(data, dict) else data
    return mock_msg


def test_hainterface_socketloop_auth_ok(my_predbat=None):
    """Test socketLoop() successful authentication"""
    print("\n=== Testing HAInterface socketLoop() auth_ok ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")

    mock_ws = MagicMock()
    mock_ws.send_json = AsyncMock()

    messages = [
        create_mock_websocket_message(WSMsgType.TEXT, {"type": "auth_ok"}),
        # Add CLOSED message to trigger exit from message loop
        create_mock_websocket_message(WSMsgType.CLOSED, None),
    ]

    # Mock receive() method instead of __aiter__
    message_index = [0]
    async def mock_receive():
        if message_index[0] < len(messages):
            msg = messages[message_index[0]]
            message_index[0] += 1
            return msg
        # If out of messages, trigger api_stop
        ha_interface.api_stop = True
        return create_mock_websocket_message(WSMsgType.CLOSED, None)

    mock_ws.receive = mock_receive

    # Track sleep calls - set api_stop on first sleep (reconnect attempt)
    async def mock_sleep(delay):
        ha_interface.api_stop = True

    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock()
        mock_session.ws_connect.return_value.__aenter__ = AsyncMock(return_value=mock_ws)
        mock_session.ws_connect.return_value.__aexit__ = AsyncMock()
        mock_session_class.return_value = mock_session

        with patch("ha.asyncio.sleep", new=mock_sleep):
            run_async(ha_interface.socketLoop())

    if not mock_ws.send_json.called:
        print("ERROR: send_json should be called")
        failed += 1
    else:
        # Check auth message
        auth_call = mock_ws.send_json.call_args_list[0][0][0]
        if auth_call.get("type") != "auth":
            print(f"ERROR: Expected auth type, got {auth_call.get('type')}")
            failed += 1
        elif auth_call.get("access_token") != "test_key":
            print(f"ERROR: Expected access_token 'test_key'")
            failed += 1
        else:
            print("✓ Auth message sent correctly")

        # Check subscriptions
        if len(mock_ws.send_json.call_args_list) < 3:
            print("ERROR: Expected subscription messages")
            failed += 1
        else:
            subscribe_state = mock_ws.send_json.call_args_list[1][0][0]
            if subscribe_state.get("type") != "subscribe_events":
                print(f"ERROR: Expected subscribe_events type")
                failed += 1
            elif subscribe_state.get("event_type") != "state_changed":
                print(f"ERROR: Expected state_changed event_type")
                failed += 1
            else:
                print("✓ State subscription sent correctly")

            subscribe_service = mock_ws.send_json.call_args_list[2][0][0]
            if subscribe_service.get("event_type") != "call_service":
                print(f"ERROR: Expected call_service event_type")
                failed += 1
            else:
                print("✓ Service subscription sent correctly")

    # Note: api_started is set after subscriptions, but since we exit early with api_stop,
    # it may not be set in test environment. In real operation, socketLoop continues running.

    return failed


def test_hainterface_socketloop_auth_invalid(my_predbat=None):
    """Test socketLoop() authentication failure"""
    print("\n=== Testing HAInterface socketLoop() auth_invalid ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="bad_key", ha_url="http://localhost:8123")

    mock_ws = MagicMock()
    mock_ws.send_json = AsyncMock()

    messages = [
        create_mock_websocket_message(WSMsgType.TEXT, {"type": "auth_invalid"}),
    ]

    # Mock receive() method instead of __aiter__
    message_index = [0]
    async def mock_receive():
        if message_index[0] < len(messages):
            msg = messages[message_index[0]]
            message_index[0] += 1
            return msg
        # Auth_invalid causes exception which breaks the loop
        ha_interface.api_stop = True
        return create_mock_websocket_message(WSMsgType.CLOSED, None)

    mock_ws.receive = mock_receive

    async def mock_sleep(delay):
        ha_interface.api_stop = True

    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock()
        mock_session.ws_connect.return_value.__aenter__ = AsyncMock(return_value=mock_ws)
        mock_session.ws_connect.return_value.__aexit__ = AsyncMock()
        mock_session_class.return_value = mock_session

        with patch("ha.asyncio.sleep", new=mock_sleep):
            run_async(ha_interface.socketLoop())

    if not any("auth failed" in log for log in mock_base.log_messages):
        print("ERROR: Should log auth failure")
        failed += 1
    else:
        print("✓ Auth failure logged")

    if ha_interface.websocket_active:
        print("ERROR: websocket_active should be False after auth failure")
        failed += 1
    else:
        print("✓ websocket_active set to False")

    return failed


def test_hainterface_socketloop_state_changed(my_predbat=None):
    """Test socketLoop() state_changed event handling"""
    print("\n=== Testing HAInterface socketLoop() state_changed ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")

    # Track trigger_watch_list calls
    mock_base.trigger_watch_list_calls = []
    async def mock_trigger_watch_list(entity_id, attribute, old_state, new_state):
        mock_base.trigger_watch_list_calls.append((entity_id, attribute, old_state, new_state))
    mock_base.trigger_watch_list = mock_trigger_watch_list

    mock_ws = MagicMock()
    mock_ws.send_json = AsyncMock()

    messages = [
        create_mock_websocket_message(WSMsgType.TEXT, {"type": "auth_ok"}),
        create_mock_websocket_message(WSMsgType.TEXT, {
            "type": "event",
            "event": {
                "event_type": "state_changed",
                "data": {
                    "old_state": {"entity_id": "sensor.test", "state": "100"},
                    "new_state": {"entity_id": "sensor.test", "state": "200", "attributes": {"unit": "W"}}
                }
            }
        }),
    ]

    # Mock receive() method instead of __aiter__
    message_index = [0]
    async def mock_receive():
        if message_index[0] < len(messages):
            msg = messages[message_index[0]]
            message_index[0] += 1
            return msg
        ha_interface.api_stop = True
        return create_mock_websocket_message(WSMsgType.CLOSED, None)

    mock_ws.receive = mock_receive

    async def mock_sleep(delay):
        ha_interface.api_stop = True

    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock()
        mock_session.ws_connect.return_value.__aenter__ = AsyncMock(return_value=mock_ws)
        mock_session.ws_connect.return_value.__aexit__ = AsyncMock()
        mock_session_class.return_value = mock_session

        with patch("ha.asyncio.sleep", new=mock_sleep):
            run_async(ha_interface.socketLoop())

    if "sensor.test" not in ha_interface.state_data:
        print("ERROR: State should be updated in state_data")
        failed += 1
    else:
        state = ha_interface.state_data["sensor.test"]
        if state.get("state") != "200":
            print(f"ERROR: Expected state '200', got '{state.get('state')}'")
            failed += 1
        else:
            print("✓ State updated correctly")

    if not mock_base.trigger_watch_list_calls:
        print("ERROR: trigger_watch_list should be called")
        failed += 1
    else:
        entity_id, attribute, old_state, new_state = mock_base.trigger_watch_list_calls[0]
        if entity_id != "sensor.test":
            print(f"ERROR: Expected entity_id 'sensor.test'")
            failed += 1
        elif new_state.get("state") != "200":
            print(f"ERROR: Expected new_state '200'")
            failed += 1
        else:
            print("✓ trigger_watch_list called correctly")

    return failed


def test_hainterface_socketloop_call_service(my_predbat=None):
    """Test socketLoop() call_service event handling"""
    print("\n=== Testing HAInterface socketLoop() call_service ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")

    # Track trigger_callback calls
    mock_base.trigger_callback_calls = []
    async def mock_trigger_callback(service_data):
        mock_base.trigger_callback_calls.append(service_data)
    mock_base.trigger_callback = mock_trigger_callback

    mock_ws = MagicMock()
    mock_ws.send_json = AsyncMock()

    messages = [
        create_mock_websocket_message(WSMsgType.TEXT, {"type": "auth_ok"}),
        create_mock_websocket_message(WSMsgType.TEXT, {
            "type": "event",
            "event": {
                "event_type": "call_service",
                "data": {
                    "domain": "switch",
                    "service": "turn_on",
                    "service_data": {"entity_id": "switch.test"}
                }
            }
        }),
    ]

    # Mock receive() method instead of __aiter__
    message_index = [0]
    async def mock_receive():
        if message_index[0] < len(messages):
            msg = messages[message_index[0]]
            message_index[0] += 1
            return msg
        ha_interface.api_stop = True
        return create_mock_websocket_message(WSMsgType.CLOSED, None)

    mock_ws.receive = mock_receive

    async def mock_sleep(delay):
        ha_interface.api_stop = True

    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock()
        mock_session.ws_connect.return_value.__aenter__ = AsyncMock(return_value=mock_ws)
        mock_session.ws_connect.return_value.__aexit__ = AsyncMock()
        mock_session_class.return_value = mock_session

        with patch("ha.asyncio.sleep", new=mock_sleep):
            run_async(ha_interface.socketLoop())

    if not mock_base.trigger_callback_calls:
        print("ERROR: trigger_callback should be called")
        failed += 1
    else:
        service_data = mock_base.trigger_callback_calls[0]
        if service_data.get("domain") != "switch":
            print(f"ERROR: Expected domain 'switch'")
            failed += 1
        elif service_data.get("service") != "turn_on":
            print(f"ERROR: Expected service 'turn_on'")
            failed += 1
        else:
            print("✓ trigger_callback called correctly")

    return failed


def test_hainterface_socketloop_result_failed(my_predbat=None):
    """Test socketLoop() result message with failure"""
    print("\n=== Testing HAInterface socketLoop() result failed ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")

    mock_ws = MagicMock()
    mock_ws.send_json = AsyncMock()

    messages = [
        create_mock_websocket_message(WSMsgType.TEXT, {"type": "auth_ok"}),
        create_mock_websocket_message(WSMsgType.TEXT, {
            "type": "result",
            "success": False,
            "result": {"error": "test error"}
        }),
    ]

    # Mock receive() method instead of __aiter__
    message_index = [0]
    async def mock_receive():
        if message_index[0] < len(messages):
            msg = messages[message_index[0]]
            message_index[0] += 1
            return msg
        ha_interface.api_stop = True
        return create_mock_websocket_message(WSMsgType.CLOSED, None)

    mock_ws.receive = mock_receive

    async def mock_sleep(delay):
        ha_interface.api_stop = True

    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock()
        mock_session.ws_connect.return_value.__aenter__ = AsyncMock(return_value=mock_ws)
        mock_session.ws_connect.return_value.__aexit__ = AsyncMock()
        mock_session_class.return_value = mock_session

        with patch("ha.asyncio.sleep", new=mock_sleep):
            run_async(ha_interface.socketLoop())

    if not any("result failed" in log for log in mock_base.log_messages):
        print("ERROR: Should log result failure")
        failed += 1
    else:
        print("✓ Result failure logged")

    return failed


def test_hainterface_socketloop_message_closed(my_predbat=None):
    """Test socketLoop() CLOSED message handling"""
    print("\n=== Testing HAInterface socketLoop() CLOSED message ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")

    mock_ws = MagicMock()
    mock_ws.send_json = AsyncMock()

    messages = [
        create_mock_websocket_message(WSMsgType.TEXT, {"type": "auth_ok"}),
        create_mock_websocket_message(WSMsgType.CLOSED, None),
    ]

    # Mock receive() method instead of __aiter__
    # CLOSED message breaks the loop, set api_stop to prevent reconnect
    message_index = [0]
    async def mock_receive():
        if message_index[0] < len(messages):
            msg = messages[message_index[0]]
            message_index[0] += 1
            return msg
        ha_interface.api_stop = True
        return create_mock_websocket_message(WSMsgType.CLOSED, None)

    mock_ws.receive = mock_receive

    async def mock_sleep(delay):
        ha_interface.api_stop = True

    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock()
        mock_session.ws_connect.return_value.__aenter__ = AsyncMock(return_value=mock_ws)
        mock_session.ws_connect.return_value.__aexit__ = AsyncMock()
        mock_session_class.return_value = mock_session

        with patch("ha.asyncio.sleep", new=mock_sleep):
            run_async(ha_interface.socketLoop())

    if not any("will try to reconnect" in log for log in mock_base.log_messages):
        print("ERROR: Should log reconnect attempt")
        failed += 1
    else:
        print("✓ Reconnect attempt logged")

    return failed


def test_hainterface_socketloop_error_limit(my_predbat=None):
    """Test socketLoop() keeps reconnecting after repeated dropped connections instead of stopping after 10 (#5437)"""
    print("\n=== Testing HAInterface socketLoop() repeated dropped connections ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")

    mock_ws = MagicMock()
    mock_ws.send_json = AsyncMock()

    # 15 connections, each authenticated and then dropped with an ERROR
    drops = 15
    messages = []
    for _ in range(drops):
        messages.append(create_mock_websocket_message(WSMsgType.TEXT, {"type": "auth_ok"}))
        messages.append(create_mock_websocket_message(WSMsgType.ERROR, None))

    async def mock_receive():
        if messages:
            return messages.pop(0)
        ha_interface.api_stop = True
        return create_mock_websocket_message(WSMsgType.CLOSED, None)

    mock_ws.receive = mock_receive

    async def mock_sleep(delay):
        pass

    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock()
        mock_session.ws_connect.return_value.__aenter__ = AsyncMock(return_value=mock_ws)
        mock_session.ws_connect.return_value.__aexit__ = AsyncMock()
        mock_session_class.return_value = mock_session

        with patch("ha.asyncio.sleep", new=mock_sleep):
            run_async(ha_interface.socketLoop())

    reconnects = len([log for log in mock_base.log_messages if "will try to reconnect" in log])
    if reconnects < drops:
        print(f"ERROR: expected at least {drops} reconnects, got {reconnects}")
        failed += 1
    else:
        print(f"✓ reconnected {reconnects} times")

    if mock_base.fatal_error_occurred_called:
        print("ERROR: dropped connections that recover should not be fatal")
        failed += 1
    else:
        print("✓ not fatal")

    return failed


def test_hainterface_socketloop_error_count_limit(my_predbat=None):
    """Test socketLoop() terminates when error_count reaches 10 at loop start"""
    print("\n=== Testing HAInterface socketLoop() error_count >= 10 termination ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")

    # Track connection attempts
    connection_attempts = [0]

    def ws_connect_side_effect(*args, **kwargs):
        connection_attempts[0] += 1
        # Fail first 10 connections to build up error_count to 10
        # After 10 failures, error_count will be 10
        # On 11th iteration (top of while loop), it will check error_count >= 10
        # So we need to let it fail 10 times, then on the 11th call, it checks and exits
        if connection_attempts[0] > 10:
            # After check is made, set api_stop to exit cleanly
            ha_interface.api_stop = True
        raise Exception("Connection failed")

    async def mock_sleep(delay):
        # Don't set api_stop here - let error_count build up
        pass

    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock(side_effect=ws_connect_side_effect)
        mock_session_class.return_value = mock_session

        with patch("ha.asyncio.sleep", new=mock_sleep):
            run_async(ha_interface.socketLoop())

    # Check that it logged "failed 10 times"
    if not any("failed 10 times" in log for log in mock_base.log_messages):
        print(f"ERROR: Should log 'failed 10 times' (attempts: {connection_attempts[0]})")
        print(f"Logs: {[log for log in mock_base.log_messages if 'fail' in log.lower()]}")
        failed += 1
    else:
        print("✓ 'failed 10 times' logged")

    # Check that fatal_error_occurred was called
    if not mock_base.fatal_error_occurred_called:
        print("ERROR: fatal_error_occurred should be called")
        failed += 1
    else:
        print("✓ fatal_error_occurred called")

    # Verify it made around 10 connection attempts
    if connection_attempts[0] < 9:
        print(f"ERROR: Expected ~10 connection attempts, got {connection_attempts[0]}")
        failed += 1
    else:
        print(f"✓ Made {connection_attempts[0]} connection attempts")

    return failed


def test_hainterface_socketloop_exception_in_loop(my_predbat=None):
    """Test socketLoop() exception during message processing"""
    print("\n=== Testing HAInterface socketLoop() exception in loop ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")

    mock_ws = MagicMock()
    mock_ws.send_json = AsyncMock()

    messages = [
        create_mock_websocket_message(WSMsgType.TEXT, {"type": "auth_ok"}),
        create_mock_websocket_message(WSMsgType.TEXT, "invalid json"),  # Will cause JSON parse error
    ]

    # Mock receive() method instead of __aiter__
    # Exception breaks the loop, set api_stop to prevent reconnect
    message_index = [0]
    async def mock_receive():
        if message_index[0] < len(messages):
            msg = messages[message_index[0]]
            message_index[0] += 1
            return msg
        ha_interface.api_stop = True
        return create_mock_websocket_message(WSMsgType.CLOSED, None)

    mock_ws.receive = mock_receive

    async def mock_sleep(delay):
        ha_interface.api_stop = True

    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock()
        mock_session.ws_connect.return_value.__aenter__ = AsyncMock(return_value=mock_ws)
        mock_session.ws_connect.return_value.__aexit__ = AsyncMock()
        mock_session_class.return_value = mock_session

        with patch("ha.asyncio.sleep", new=mock_sleep):
            run_async(ha_interface.socketLoop())

    if not any("exception in update loop" in log for log in mock_base.log_messages):
        print("ERROR: Should log exception")
        failed += 1
    else:
        print("✓ Exception logged")

    return failed


def test_hainterface_socketloop_exception_in_startup(my_predbat=None):
    """Test socketLoop() exception during connection"""
    print("\n=== Testing HAInterface socketLoop() exception in startup ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")

    call_count = [0]
    def ws_connect_side_effect(*args, **kwargs):
        call_count[0] += 1
        if call_count[0] >= 2:  # After first attempt, stop
            ha_interface.api_stop = True
        raise Exception("Connection failed")

    async def mock_sleep(delay):
        ha_interface.api_stop = True

    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock(side_effect=ws_connect_side_effect)
        mock_session_class.return_value = mock_session

        with patch("ha.asyncio.sleep", new=mock_sleep):
            run_async(ha_interface.socketLoop())

    if not any("exception in startup" in log for log in mock_base.log_messages):
        print("ERROR: Should log startup exception")
        failed += 1
    else:
        print("✓ Startup exception logged")

    return failed


def test_hainterface_socketloop_update_pending(my_predbat=None):
    """Test socketLoop() sets update_pending on reconnect"""
    print("\n=== Testing HAInterface socketLoop() update_pending ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")
    mock_base.update_pending = False

    mock_ws = MagicMock()
    mock_ws.send_json = AsyncMock()

    messages = [
        create_mock_websocket_message(WSMsgType.TEXT, {"type": "auth_ok"}),
    ]

    async def mock_aiter(ws):
        for msg in messages:
            yield msg
        # Set api_stop then send final message to trigger the check
        ha_interface.api_stop = True
        yield create_mock_websocket_message(WSMsgType.TEXT, {"type": "result", "success": True})

    mock_ws.__aiter__ = lambda self: mock_aiter(mock_ws)

    async def mock_sleep(delay):
        ha_interface.api_stop = True

    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock()
        mock_session.ws_connect.return_value.__aenter__ = AsyncMock(return_value=mock_ws)
        mock_session.ws_connect.return_value.__aexit__ = AsyncMock()
        mock_session_class.return_value = mock_session

        with patch("ha.asyncio.sleep", new=mock_sleep):
            run_async(ha_interface.socketLoop())

    if not mock_base.update_pending:
        print("ERROR: update_pending should be True after connection")
        failed += 1
    else:
        print("✓ update_pending set to True")

    # The first connect is covered by startup's own state read; a reconnect owes a refresh, as Home Assistant
    # may have restarted and dropped every state Predbat posted (#6355)
    if ha_interface.states_refresh_pending:
        print("ERROR: the first connect should not owe a state refresh")
        failed += 1
    else:
        print("✓ no state refresh owed after the first connect")

    ha_interface.api_stop = False
    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock()
        mock_session.ws_connect.return_value.__aenter__ = AsyncMock(return_value=mock_ws)
        mock_session.ws_connect.return_value.__aexit__ = AsyncMock()
        mock_session_class.return_value = mock_session

        with patch("ha.asyncio.sleep", new=mock_sleep):
            run_async(ha_interface.socketLoop())

    if not ha_interface.states_refresh_pending or ha_interface.states_refresh_since is None:
        print("ERROR: a reconnect should owe a state refresh, with the time it was asked for")
        failed += 1
    else:
        print("✓ state refresh owed after a reconnect")

    return failed


def test_hainterface_socketloop_connection_drop_unblocks_queued_command(my_predbat=None):
    """Regression test for #3460: socketLoop cleanup sets events for items in ws_command_queue.

    Simulates a connection drop (CLOSED message) while there is a command sitting in
    ws_command_queue (not yet sent/dispatched).  Before the fix, the queue was cleared
    with .clear() and waiting callers were left blocked for the full 2-minute timeout.
    After the fix, each dropped entry has its event set with error='connection_lost'.
    """
    print("\n=== Testing #3460: socketLoop connection-drop unblocks queued command ===")
    failed = 0

    import threading

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")

    mock_ws = MagicMock()
    mock_ws.send_json = AsyncMock()

    # Inject a pre-queued command *before* socketLoop gets a chance to send it.
    # We do this by loading the queue before the CLOSED message is processed.
    pre_queued_event = threading.Event()
    pre_queued_result = {"response": None, "success": None, "error": None}
    pre_queued_cmd = ("notify", "notify", {"message": "test"}, False, pre_queued_event, pre_queued_result)

    # We'll inject the command after auth_ok so the queue infrastructure is live,
    # but before a CLOSED message triggers the cleanup.
    injected = [False]

    async def mock_receive():
        if not injected[0]:
            injected[0] = True
            # Inject the queued command
            with ha_interface.ws_pending_lock:
                ha_interface.ws_command_queue.append(pre_queued_cmd)
            # Return auth_ok to complete startup
            return create_mock_websocket_message(WSMsgType.TEXT, {"type": "auth_ok"})
        # Immediately return CLOSED to trigger the connection-drop cleanup
        return create_mock_websocket_message(WSMsgType.CLOSED, None)

    mock_ws.receive = mock_receive

    async def mock_sleep(delay):
        ha_interface.api_stop = True

    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock()
        mock_session.ws_connect.return_value.__aenter__ = AsyncMock(return_value=mock_ws)
        mock_session.ws_connect.return_value.__aexit__ = AsyncMock()
        mock_session_class.return_value = mock_session

        with patch("ha.asyncio.sleep", new=mock_sleep):
            run_async(ha_interface.socketLoop())

    # The event must have been set by the cleanup path
    if not pre_queued_event.is_set():
        print("ERROR: threading.Event for queued command was not set after connection drop")
        failed += 1
    else:
        print("✓ threading.Event set when connection dropped with command in queue")

    # The error must be 'connection_lost'
    if pre_queued_result.get("error") != "connection_lost":
        print(f"ERROR: Expected error='connection_lost', got {pre_queued_result.get('error')!r}")
        failed += 1
    else:
        print("✓ result_holder error set to 'connection_lost'")

    # success must be False
    if pre_queued_result.get("success") is not False:
        print(f"ERROR: Expected success=False, got {pre_queued_result.get('success')!r}")
        failed += 1
    else:
        print("✓ result_holder success set to False")

    # The queue must be empty after cleanup
    if ha_interface.ws_command_queue:
        print("ERROR: ws_command_queue should be empty after connection drop cleanup")
        failed += 1
    else:
        print("✓ ws_command_queue cleared after connection drop")

    return failed


def test_hainterface_socketloop_result_null_success(my_predbat=None):
    """Regression test for #3460 (second bug): a "result" message with "success" explicitly
    null (observed for notify.notify) must resolve to success=False, not None.

    Before the fix, result_holder["success"] = data.get("success", False) passed a present-but-null
    "success" straight through as None, since .get()'s default only covers a *missing* key. With
    success and error both still None, the caller couldn't tell this apart from a genuine 2-minute
    timeout and logged the misleading "failed or timed out" warning immediately.
    """
    print("\n=== Testing #3460: socketLoop result message with success=null ===")
    failed = 0

    import threading

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")

    mock_ws = MagicMock()
    mock_ws.send_json = AsyncMock()

    # Queue a notify.notify call before socketLoop gets a chance to send it, same injection
    # technique as the connection-drop regression test above - it gets sent (assigned sid=1) as
    # part of auth_ok's own iteration, so the next received message can reply to it by id.
    queued_event = threading.Event()
    queued_result = {"response": None, "success": None, "error": None}
    queued_cmd = ("notify", "notify", {"message": "test"}, False, queued_event, queued_result)

    call_count = [0]

    async def mock_receive():
        call_count[0] += 1
        if call_count[0] == 1:
            with ha_interface.ws_pending_lock:
                ha_interface.ws_command_queue.append(queued_cmd)
            return create_mock_websocket_message(WSMsgType.TEXT, {"type": "auth_ok"})
        if call_count[0] == 2:
            # Don't hardcode the id: socketLoop's startup sends subscribe_events (x2) and one
            # fire_event per SERVICE_REGISTER_LIST entry before any queued command, so the
            # notify/notify command's own sid depends on how many of those there are. Find it
            # from what was actually sent instead.
            sent_id = None
            for call in mock_ws.send_json.call_args_list:
                payload = call.args[0]
                if payload.get("type") == "call_service" and payload.get("domain") == "notify":
                    sent_id = payload.get("id")
                    break
            if sent_id is None:
                raise AssertionError("notify/notify call_service was never sent by socketLoop - test setup is wrong")
            # "success" present but null is the real-world shape that triggered #3460's second bug.
            return create_mock_websocket_message(WSMsgType.TEXT, {"type": "result", "id": sent_id, "success": None, "result": {}})
        ha_interface.api_stop = True
        return create_mock_websocket_message(WSMsgType.CLOSED, None)

    mock_ws.receive = mock_receive

    async def mock_sleep(delay):
        ha_interface.api_stop = True

    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock()
        mock_session.ws_connect.return_value.__aenter__ = AsyncMock(return_value=mock_ws)
        mock_session.ws_connect.return_value.__aexit__ = AsyncMock()
        mock_session_class.return_value = mock_session

        with patch("ha.asyncio.sleep", new=mock_sleep):
            run_async(ha_interface.socketLoop())

    if not queued_event.is_set():
        print("ERROR: threading.Event for the queued command was not set")
        failed += 1
    else:
        print("✓ threading.Event set on receiving the result message")

    # This is the actual regression: must be False, not None, so the caller can distinguish
    # "got a definitive failure response" from "genuinely still waiting/timed out".
    if queued_result.get("success") is not False:
        print(f"ERROR: Expected success=False for a null-success result, got {queued_result.get('success')!r}")
        failed += 1
    else:
        print("✓ result_holder success resolved to False, not None, for a null-success result")

    return failed


def test_hainterface_socketloop_service_register(my_predbat=None):
    """Test socketLoop() fires service_registered events"""
    print("\n=== Testing HAInterface socketLoop() service_registered ===")
    failed = 0

    mock_base = MockBase()
    mock_base.SERVICE_REGISTER_LIST = [
        {"service": "test_service", "domain": "test_domain"}
    ]
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")

    mock_ws = MagicMock()
    mock_ws.send_json = AsyncMock()

    messages = [
        create_mock_websocket_message(WSMsgType.TEXT, {"type": "auth_ok"}),
    ]

    async def mock_aiter(ws):
        for msg in messages:
            yield msg
        # Set api_stop then send final message to trigger the check
        ha_interface.api_stop = True
        yield create_mock_websocket_message(WSMsgType.TEXT, {"type": "result", "success": True})

    mock_ws.__aiter__ = lambda self: mock_aiter(mock_ws)

    async def mock_sleep(delay):
        ha_interface.api_stop = True

    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock()
        mock_session.ws_connect.return_value.__aenter__ = AsyncMock(return_value=mock_ws)
        mock_session.ws_connect.return_value.__aexit__ = AsyncMock()
        mock_session_class.return_value = mock_session

        with patch("ha.asyncio.sleep", new=mock_sleep):
            run_async(ha_interface.socketLoop())

    # Find service_registered message
    service_registered_found = False
    for call_args in mock_ws.send_json.call_args_list:
        msg = call_args[0][0]
        if msg.get("type") == "fire_event" and msg.get("event_type") == "service_registered":
            if msg.get("event_data", {}).get("service") == "test_service":
                service_registered_found = True
                break

    if not service_registered_found:
        print("ERROR: service_registered event should be fired")
        failed += 1
    else:
        print("✓ service_registered event fired")

    return failed


def test_hainterface_socketloop_call_service_target_field(my_predbat=None):
    """Regression test for #4662: a queued call_service command whose service_data carries a
    'target' key (the apps.yaml 'target: entity_id: ...' config style used for input_boolean
    bridges) must be sent with target as a sibling of service_data in the outgoing websocket
    frame, not left nested inside service_data. HA rejects a nested target with
    invalid_format: extra keys not allowed @ data['target'], which silently blocked every
    charge/discharge input_boolean service call.
    """
    print("\n=== Testing #4662: call_service queued command with target field ===")
    failed = 0

    import threading

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")

    mock_ws = MagicMock()
    mock_ws.send_json = AsyncMock()

    queued_event = threading.Event()
    queued_result = {"response": None, "success": None, "error": None}
    queued_service_data = {"target": {"entity_id": "input_boolean.predbat_charge_start"}}
    queued_cmd = ("input_boolean", "turn_on", queued_service_data, False, queued_event, queued_result)

    call_count = [0]

    async def mock_receive():
        call_count[0] += 1
        if call_count[0] == 1:
            with ha_interface.ws_pending_lock:
                ha_interface.ws_command_queue.append(queued_cmd)
            return create_mock_websocket_message(WSMsgType.TEXT, {"type": "auth_ok"})
        ha_interface.api_stop = True
        return create_mock_websocket_message(WSMsgType.CLOSED, None)

    mock_ws.receive = mock_receive

    async def mock_sleep(delay):
        ha_interface.api_stop = True

    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock()
        mock_session.ws_connect.return_value.__aenter__ = AsyncMock(return_value=mock_ws)
        mock_session.ws_connect.return_value.__aexit__ = AsyncMock()
        mock_session_class.return_value = mock_session

        with patch("ha.asyncio.sleep", new=mock_sleep):
            run_async(ha_interface.socketLoop())

    sent_frame = None
    for call in mock_ws.send_json.call_args_list:
        payload = call.args[0]
        if payload.get("type") == "call_service" and payload.get("domain") == "input_boolean":
            sent_frame = payload
            break

    if sent_frame is None:
        print("ERROR: input_boolean/turn_on call_service was never sent by socketLoop - test setup is wrong")
        failed += 1
    elif "target" in sent_frame.get("service_data", {}):
        print(f"ERROR: target should not be nested inside service_data, got {sent_frame.get('service_data')}")
        failed += 1
    elif sent_frame.get("target") != {"entity_id": "input_boolean.predbat_charge_start"}:
        print(f"ERROR: Expected top-level target with entity_id, got {sent_frame.get('target')}")
        failed += 1
    else:
        print("✓ target sent as a top-level sibling field, not nested inside service_data")

    # The queued service_data dict is the same object async_call_service_websocket_command() logs
    # on failure (ha.py's "Warn: Service call ... data ... failed" line) - socketLoop() must not
    # mutate it when building the outbound frame, or that failure log silently loses the target
    # that was actually part of the service definition.
    if "target" not in queued_service_data:
        print(f"ERROR: socketLoop() mutated the original queued service_data (target missing): {queued_service_data}")
        failed += 1
    else:
        print("✓ original queued service_data left unchanged (target still present)")

    return failed


def test_hainterface_socketloop_ws_command(my_predbat=None):
    """
    A queued "ws_command" entry (websocket_command(), used by get_statistics() for #6157) is sent as a raw frame whose type is
    the command and whose fields are its data, and the reply's "result" payload, which for recorder/statistics_during_period is
    a dict keyed by statistic id, reaches the caller's result holder whole.
    """
    print("\n=== Testing socketLoop() raw ws_command and its result payload ===")
    failed = 0

    import threading

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")

    mock_ws = MagicMock()
    mock_ws.send_json = AsyncMock()

    queued_event = threading.Event()
    queued_result = {"response": None, "success": None, "error": None, "ha_error": None, "result": None}
    queued_data = {"statistic_ids": ["sensor.ashp_energy"], "period": "hour", "types": ["change"]}
    queued_cmd = ("ws_command", "recorder/statistics_during_period", queued_data, False, queued_event, queued_result)
    payload = {"sensor.ashp_energy": [{"start": 1766188800000, "end": 1766192400000, "change": 1.25}]}

    call_count = [0]

    async def mock_receive():
        call_count[0] += 1
        if call_count[0] == 1:
            with ha_interface.ws_pending_lock:
                ha_interface.ws_command_queue.append(queued_cmd)
            return create_mock_websocket_message(WSMsgType.TEXT, {"type": "auth_ok"})
        if call_count[0] == 2:
            sent = [call.args[0] for call in mock_ws.send_json.call_args_list if call.args[0].get("type") == "recorder/statistics_during_period"]
            if sent:
                return create_mock_websocket_message(WSMsgType.TEXT, {"id": sent[0]["id"], "type": "result", "success": True, "result": payload})
        ha_interface.api_stop = True
        return create_mock_websocket_message(WSMsgType.CLOSED, None)

    mock_ws.receive = mock_receive

    async def mock_sleep(delay):
        ha_interface.api_stop = True

    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock()
        mock_session.ws_connect.return_value.__aenter__ = AsyncMock(return_value=mock_ws)
        mock_session.ws_connect.return_value.__aexit__ = AsyncMock()
        mock_session_class.return_value = mock_session

        with patch("ha.asyncio.sleep", new=mock_sleep):
            run_async(ha_interface.socketLoop())

    sent = [call.args[0] for call in mock_ws.send_json.call_args_list if call.args[0].get("type") == "recorder/statistics_during_period"]
    if not sent:
        print("ERROR: the raw command was never sent")
        failed += 1
    else:
        frame = sent[0]
        if frame.get("statistic_ids") != ["sensor.ashp_energy"] or frame.get("period") != "hour" or "domain" in frame or "service_data" in frame:
            print("ERROR: the frame should carry the command's own fields at the top level, got {}".format(frame))
            failed += 1
        else:
            print("✓ raw command sent with its own type and fields")
    if "id" in queued_data or "type" in queued_data:
        print("ERROR: socketLoop() mutated the queued data: {}".format(queued_data))
        failed += 1
    if not queued_event.is_set() or not queued_result.get("success") or queued_result.get("result") != payload:
        print("ERROR: the caller should get the whole result payload, got {}".format(queued_result))
        failed += 1
    else:
        print("✓ result payload routed to the caller")
    return failed


def test_hainterface_get_statistics(my_predbat=None):
    """get_statistics() builds the statistics_during_period request, and returns None without a web socket or on failure."""
    print("\n=== Testing get_statistics() request and fallbacks ===")
    failed = 0
    from datetime import datetime, timezone

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)
    end = datetime(2026, 12, 2, tzinfo=timezone.utc)

    ha_interface.websocket_active = False
    if ha_interface.get_statistics("sensor.ashp_energy", start, end) is not None:
        print("ERROR: get_statistics() should return None without a web socket")
        failed += 1

    calls = []
    ha_interface.websocket_active = True
    ha_interface.websocket_command = lambda command_type, data, timeout=None: calls.append((command_type, data)) or {"sensor.ashp_energy": []}
    result = ha_interface.get_statistics("sensor.ashp_energy", start, end)
    if result != {"sensor.ashp_energy": []} or not calls:
        print("ERROR: get_statistics() should return the command's result, got {}".format(result))
        failed += 1
    else:
        command_type, data = calls[0]
        expected = {"start_time": start.isoformat(), "end_time": end.isoformat(), "statistic_ids": ["sensor.ashp_energy"], "period": "hour", "types": ["change"]}
        if command_type != "recorder/statistics_during_period" or data != expected:
            print("ERROR: unexpected statistics request {} {}".format(command_type, data))
            failed += 1
        else:
            print("✓ statistics request built correctly")

    # A command nobody answers times out, leaves its entry for socketLoop to drop, and returns None
    del ha_interface.websocket_command
    result = run_async(ha_interface.async_websocket_command("recorder/statistics_during_period", {}, timeout=0.05))
    if result is not None:
        print("ERROR: an unanswered command should return None, got {}".format(result))
        failed += 1
    elif not any("recorder/statistics_during_period failed" in str(line) for line in getattr(mock_base, "log_messages", [])):
        print("ERROR: the failed command should be logged, got {}".format(getattr(mock_base, "log_messages", None)))
        failed += 1
    else:
        print("✓ unanswered command returns None and is logged")
    return failed


def run_socketloop_with_failing_connect(ha_interface, mock_base, exception, stop_after_attempts, rest_works=False):
    """
    Run socketLoop() against a Home Assistant that refuses every connection, on a fake clock where
    each 5 second reconnect pause advances time by 5 seconds. Returns the number of attempts made.
    With rest_works, a REST call succeeds during every pause (a proxy that passes REST but not the Web Socket).
    """
    clock = [1000.0]
    attempts = [0]

    def ws_connect_side_effect(*args, **kwargs):
        attempts[0] += 1
        if attempts[0] >= stop_after_attempts:
            ha_interface.api_stop = True
        raise exception

    async def mock_sleep(delay):
        clock[0] += delay
        if rest_works:
            ha_interface.ha_available()
        if mock_base.fatal_error_occurred_called:
            ha_interface.api_stop = True  # MockBase does not feed fatal_error back, so end the loop as the real base would

    fake_time = make_fake_time(clock)

    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock(side_effect=ws_connect_side_effect)
        mock_session_class.return_value = mock_session

        with patch("ha.asyncio.sleep", new=mock_sleep), patch("ha.time", fake_time):
            run_async(ha_interface.socketLoop())

    return attempts[0]


def test_hainterface_socketloop_connect_outage_tolerated(my_predbat=None):
    """Test socketLoop() keeps reconnecting while Home Assistant restarts instead of stopping after 10 failures (#5437)"""
    print("\n=== Testing HAInterface socketLoop() connect outage tolerated ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")

    # 60 refused connections is 5 minutes of outage, well past the old limit of 10 failures
    attempts = run_socketloop_with_failing_connect(ha_interface, mock_base, ClientConnectionError("Cannot connect to host"), 60)

    if attempts != 60:
        print(f"ERROR: should keep trying until told to stop, made {attempts} attempts")
        failed += 1
    else:
        print("✓ kept reconnecting through the outage")

    if mock_base.fatal_error_occurred_called:
        print("ERROR: a 5 minute outage should not be fatal")
        failed += 1
    else:
        print("✓ not fatal")

    return failed


def test_hainterface_socketloop_connect_outage_limit(my_predbat=None):
    """Test socketLoop() gives up once Home Assistant has been unreachable for the outage limit"""
    print("\n=== Testing HAInterface socketLoop() connect outage limit ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")

    # REST calls keep succeeding throughout, which must not hide the Web Socket being down
    attempts = run_socketloop_with_failing_connect(ha_interface, mock_base, ClientConnectionError("Cannot connect to host"), 100000, rest_works=True)

    expected = HA_OUTAGE_LIMIT_SECONDS // 5 + 1
    if not mock_base.fatal_error_occurred_called:
        print("ERROR: should be fatal once the outage limit is reached")
        failed += 1
    else:
        print("✓ fatal at the outage limit")

    if attempts != expected:
        print(f"ERROR: expected {expected} attempts over {HA_OUTAGE_LIMIT_SECONDS}s, made {attempts}")
        failed += 1
    else:
        print(f"✓ gave up after {attempts} attempts")

    return failed


def test_hainterface_socketloop_other_startup_error_still_counted(my_predbat=None):
    """Test an unexpected (non-connection) exception still stops after 10 failures, not after the outage limit"""
    print("\n=== Testing HAInterface socketLoop() other startup error still counted ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")

    attempts = run_socketloop_with_failing_connect(ha_interface, mock_base, RuntimeError("a bug"), 100000)

    if not mock_base.fatal_error_occurred_called or attempts != 10:
        print(f"ERROR: expected fatal after 10 attempts, fatal={mock_base.fatal_error_occurred_called} attempts={attempts}")
        failed += 1
    else:
        print("✓ stopped after 10 unexpected errors")

    return failed


def test_hainterface_socketloop_auth_ok_ends_outage(my_predbat=None):
    """Test an authenticated Web Socket connection ends the outage, so the limit is measured from the next failure"""
    print("\n=== Testing HAInterface socketLoop() auth_ok ends outage ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")

    clock = [1000.0]
    attempts = [0]
    # Down for 500 seconds, up briefly, then down for another 500 seconds: 1000 seconds in all, but never 900 in one go
    connect_attempts = 100

    mock_ws = MagicMock()
    mock_ws.send_json = AsyncMock()
    messages = [create_mock_websocket_message(WSMsgType.TEXT, {"type": "auth_ok"}), create_mock_websocket_message(WSMsgType.CLOSED, None)]

    async def mock_receive():
        if messages:
            return messages.pop(0)
        return create_mock_websocket_message(WSMsgType.CLOSED, None)

    mock_ws.receive = mock_receive
    ws_context = MagicMock()
    ws_context.__aenter__ = AsyncMock(return_value=mock_ws)
    ws_context.__aexit__ = AsyncMock()

    def ws_connect_side_effect(*args, **kwargs):
        attempts[0] += 1
        if attempts[0] == connect_attempts + 1:
            return ws_context  # the brief recovery
        if attempts[0] > 2 * connect_attempts + 1:
            ha_interface.api_stop = True
        raise ClientConnectionError("Cannot connect to host")

    async def mock_sleep(delay):
        clock[0] += delay

    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock(side_effect=ws_connect_side_effect)
        mock_session_class.return_value = mock_session

        with patch("ha.asyncio.sleep", new=mock_sleep), patch("ha.time", make_fake_time(clock)):
            run_async(ha_interface.socketLoop())

    if mock_base.fatal_error_occurred_called:
        print("ERROR: two separate 500 second outages should not add up to a fatal one")
        failed += 1
    elif attempts[0] <= 2 * connect_attempts:
        print(f"ERROR: expected the loop to run through both outages, made {attempts[0]} attempts")
        failed += 1
    else:
        print("✓ outage ended by auth_ok")

    return failed


def test_hainterface_socketloop_handshake_rejection(my_predbat=None):
    """Test a refused Web Socket upgrade (404/401/500/501, Cloudflare 526) stops after 10 attempts, but a gateway status for a restarting HA (HA_RESTARTING_STATUSES) is an outage"""
    print("\n=== Testing HAInterface socketLoop() handshake rejection ===")
    failed = 0

    for status, expect_fatal_after in ((404, 10), (401, 10), (500, 10), (501, 10), (526, 10), (502, None), (503, None), (504, None), (520, None), (530, None)):
        mock_base = MockBase()
        ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")
        error = WSServerHandshakeError(MagicMock(), (), status=status, message="handshake")
        attempts = run_socketloop_with_failing_connect(ha_interface, mock_base, error, 60)
        if expect_fatal_after is not None:
            if not mock_base.fatal_error_occurred_called or attempts != expect_fatal_after:
                print(f"ERROR: HTTP {status} should be fatal after {expect_fatal_after} attempts, fatal={mock_base.fatal_error_occurred_called} attempts={attempts}")
                failed += 1
            else:
                print(f"✓ HTTP {status} stops after {attempts} attempts")
        elif mock_base.fatal_error_occurred_called or attempts != 60:
            print(f"ERROR: HTTP {status} should be ridden out, fatal={mock_base.fatal_error_occurred_called} attempts={attempts}")
            failed += 1
        else:
            print(f"✓ HTTP {status} treated as an outage")

    return failed


def test_hainterface_socketloop_uses_base_session_factory(my_predbat=None):
    """Test socketLoop() opens its websocket on a session from the base's http_session_factory"""
    print("\n=== Testing HAInterface socketLoop() session factory ===")
    from component_base import set_http_session_factory

    failed = 0
    mock_base = MockBase()
    made = []
    trap_made = []

    mock_ws = MagicMock()
    mock_ws.send_json = AsyncMock()
    mock_session = MagicMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock()
    mock_session.ws_connect = MagicMock()
    mock_session.ws_connect.return_value.__aenter__ = AsyncMock(return_value=mock_ws)
    mock_session.ws_connect.return_value.__aexit__ = AsyncMock()

    def base_factory(**kwargs):
        made.append(kwargs)
        return mock_session

    def trap_factory(**kwargs):
        trap_made.append(kwargs)
        return mock_session

    mock_base.http_session_factory = base_factory
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")

    async def mock_receive():
        ha_interface.api_stop = True
        return create_mock_websocket_message(WSMsgType.CLOSED, None)

    mock_ws.receive = mock_receive

    async def mock_sleep(delay):
        ha_interface.api_stop = True

    set_http_session_factory(trap_factory)
    try:
        with patch("aiohttp.ClientSession", side_effect=AssertionError("the default session must not be built")):
            with patch("ha.asyncio.sleep", new=mock_sleep):
                run_async(ha_interface.socketLoop())
    finally:
        set_http_session_factory(None)

    if trap_made:
        print("ERROR: the global factory supplied the websocket session instead of the base factory")
        failed += 1
    elif not made:
        print("ERROR: the base factory was never asked for the websocket session")
        failed += 1
    else:
        print("✓ Websocket session came from the base factory")

    return failed


def call_service_event(service, value):
    """Build an HA call_service event message for a Predbat select, as HA sends one when the user changes it"""
    return create_mock_websocket_message(
        WSMsgType.TEXT,
        {"type": "event", "event": {"event_type": "call_service", "data": {"domain": "select", "service": service, "service_data": {"entity_id": "select.predbat_saverestore", "option": value}}}},
    )


def run_socketloop_until(ha_interface, mock_ws, messages, done, deadline_seconds=10):
    """
    Run socketLoop against a queue-driven mock web socket until done() is true or the deadline passes.

    Messages are fed one per receive(); with none queued, receive() waits so socketLoop's 0.1 s poll
    times out and it carries on processing queued commands, as it does against a quiet Home Assistant.
    Returns the seconds taken.
    """
    queue = []
    queue.extend(messages)
    start = time.monotonic()

    async def mock_receive():
        if queue:
            return queue.pop(0)
        if done() or time.monotonic() - start > deadline_seconds:
            ha_interface.api_stop = True
            return create_mock_websocket_message(WSMsgType.CLOSED, None)
        await asyncio.sleep(0.5)
        return None

    mock_ws.receive = mock_receive
    mock_ws.queue = queue

    with patch("aiohttp.ClientSession") as mock_session_class:
        mock_session = MagicMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        mock_session.ws_connect = MagicMock()
        mock_session.ws_connect.return_value.__aenter__ = AsyncMock(return_value=mock_ws)
        mock_session.ws_connect.return_value.__aexit__ = AsyncMock()
        mock_session_class.return_value = mock_session
        run_async(ha_interface.socketLoop())
    return time.monotonic() - start


def test_hainterface_socketloop_callback_can_call_service(my_predbat=None):
    """
    A call_service handler that makes a web socket service call of its own must get its answer (#3460).

    This is the upgrade / save-restore notification path: the select handler runs the work through
    Hass.run_in_executor, and the worker sends notify/notify over the web socket and waits for the result.
    With the handler awaited inline on socketLoop, or run_in_executor blocking the loop until the worker
    finished, socketLoop could not send the notify until the handler returned, so the call timed out.
    """
    print("\n=== Testing HAInterface socketLoop() callback making a web socket service call (#3460) ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")
    mock_ws = MagicMock()
    outcome = {}

    async def send_json(frame):
        """Answer the notify call the way Home Assistant does, by its message id"""
        if frame.get("type") == "call_service" and frame.get("domain") == "notify":
            mock_ws.queue.append(create_mock_websocket_message(WSMsgType.TEXT, {"id": frame["id"], "type": "result", "success": True, "result": {}}))

    mock_ws.send_json = AsyncMock(side_effect=send_json)

    def notify():
        """Worker body: send notify/notify over the web socket and wait for the result"""
        return ha_interface.call_service_websocket_command("notify", "notify", {"message": "settings saved"})

    async def trigger_callback(service_data):
        """Select handler that runs the notify through Hass.run_in_executor, as saverestore does"""
        outcome["result"] = await Hass.run_in_executor(mock_base, notify)

    mock_base.trigger_callback = trigger_callback

    with patch("ha.HA_SERVICE_CALL_TIMEOUT", 3):
        elapsed = run_socketloop_until(ha_interface, mock_ws, [create_mock_websocket_message(WSMsgType.TEXT, {"type": "auth_ok"}), call_service_event("select_option", "save current")], lambda: "result" in outcome)

    if outcome.get("result") is not True:
        print("ERROR: notify call from the handler should succeed, got {} after {:.1f}s".format(outcome.get("result", "no result"), elapsed))
        failed += 1
    elif any("timed out" in log for log in mock_base.log_messages):
        print("ERROR: notify call should not time out")
        failed += 1
    else:
        print("✓ Handler's web socket service call answered in {:.1f}s".format(elapsed))

    return failed


def test_hainterface_socketloop_callbacks_in_order(my_predbat=None):
    """Call_service handlers run one at a time in arrival order, even when the first is slow (#3460)"""
    print("\n=== Testing HAInterface socketLoop() call_service handlers stay ordered ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")
    mock_ws = MagicMock()
    mock_ws.send_json = AsyncMock()
    events = []

    async def trigger_callback(service_data):
        """Record each handler's start and end, with the first one slow"""
        option = service_data["service_data"]["option"]
        events.append("start " + option)
        if option == "first":
            await asyncio.sleep(0.3)
        events.append("end " + option)

    mock_base.trigger_callback = trigger_callback

    run_socketloop_until(
        ha_interface,
        mock_ws,
        [create_mock_websocket_message(WSMsgType.TEXT, {"type": "auth_ok"}), call_service_event("select_option", "first"), call_service_event("select_option", "second")],
        lambda: len(events) == 4,
    )

    expected = ["start first", "end first", "start second", "end second"]
    if events != expected:
        print("ERROR: expected {}, got {}".format(expected, events))
        failed += 1
    else:
        print("✓ Handlers ran one at a time, in order")

    return failed


def test_hainterface_socketloop_callback_exception_logged(my_predbat=None):
    """A handler exception is logged and does not drop the web socket connection (#3460)"""
    print("\n=== Testing HAInterface socketLoop() call_service handler exception ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")
    mock_ws = MagicMock()
    mock_ws.send_json = AsyncMock()
    calls = []

    async def trigger_callback(service_data):
        """Raise on the first handler call only"""
        calls.append(service_data["service_data"]["option"])
        if len(calls) == 1:
            raise ValueError("handler broke")

    mock_base.trigger_callback = trigger_callback

    run_socketloop_until(
        ha_interface,
        mock_ws,
        [create_mock_websocket_message(WSMsgType.TEXT, {"type": "auth_ok"}), call_service_event("select_option", "first"), call_service_event("select_option", "second")],
        lambda: len(calls) == 2,
    )

    if calls != ["first", "second"]:
        print("ERROR: the second handler should still run after the first raised, got {}".format(calls))
        failed += 1
    elif not any("service callback" in log and "handler broke" in log for log in mock_base.log_messages):
        print("ERROR: handler exception should be logged")
        failed += 1
    elif any("exception in update loop" in log for log in mock_base.log_messages):
        print("ERROR: handler exception should not break the web socket loop")
        failed += 1
    else:
        print("✓ Handler exception logged, connection kept")

    return failed


def test_hass_run_in_executor(my_predbat=None):
    """Hass.run_in_executor returns the result, leaves the event loop free meanwhile, and logs an exception (#3460)"""
    print("\n=== Testing Hass.run_in_executor ===")
    failed = 0
    mock_base = MockBase()

    worker = {}

    def slow_add(a, b):
        """Add two numbers slowly, recording when the worker ran"""
        worker["start"] = time.monotonic()
        time.sleep(0.3)
        worker["end"] = time.monotonic()
        return a + b

    async def scenario():
        """Await a slow worker while a ticker runs on the same loop"""
        ticks = []

        async def ticker():
            """Tick every 20 ms to show the loop is free"""
            for _ in range(20):
                ticks.append(time.monotonic())
                await asyncio.sleep(0.02)

        tick_task = asyncio.create_task(ticker())
        result = await Hass.run_in_executor(mock_base, slow_add, 2, 3)
        await tick_task
        return result, ticks

    result, ticks = run_async(scenario())
    if result != 5:
        print("ERROR: expected result 5, got {}".format(result))
        failed += 1
    ticks_while_working = [tick for tick in ticks if worker.get("start", 0) < tick < worker.get("end", 0)]
    if len(ticks_while_working) < 3:
        print("ERROR: the event loop should keep running while the worker runs, ticked {} times".format(len(ticks_while_working)))
        failed += 1

    def broken():
        """Worker that always raises"""
        raise RuntimeError("worker broke")

    result = run_async(Hass.run_in_executor(mock_base, broken))
    if result is not None or not any("broken raised an exception: worker broke" in log for log in mock_base.log_messages):
        print("ERROR: a worker exception should be logged and None returned, got {}".format(result))
        failed += 1

    # Two calls on one loop run one after the other, as they did when each blocked the loop
    spans = []

    def record_span(name):
        """Record when this worker ran"""
        start = time.monotonic()
        time.sleep(0.1)
        spans.append((name, start, time.monotonic()))

    async def two_calls():
        """Start two executor calls on one loop at once"""
        await asyncio.gather(Hass.run_in_executor(mock_base, record_span, "a"), Hass.run_in_executor(mock_base, record_span, "b"))

    run_async(two_calls())
    spans.sort(key=lambda span: span[1])
    if len(spans) != 2 or spans[1][1] < spans[0][2]:
        print("ERROR: calls on the same event loop should not overlap, got {}".format(spans))
        failed += 1

    # A worker that re-enters on a fresh loop (standalone loopback service call -> trigger_callback ->
    # run_in_executor) must not wait on the outer call's lock. The 2 s bound turns a deadlock into a failure.
    def reenter():
        """Worker that re-enters run_in_executor on a fresh event loop"""
        return asyncio.run(asyncio.wait_for(Hass.run_in_executor(mock_base, lambda: 7), 2))

    result = run_async(Hass.run_in_executor(mock_base, reenter))
    if result != 7:
        print("ERROR: a nested call on a fresh event loop should run, got {}".format(result))
        failed += 1

    # A caller cancelled mid-call (web client gone) keeps the lock until its worker finishes
    spans.clear()

    async def cancel_then_call():
        """Cancel the first call while its worker runs, then start a second call"""
        first = asyncio.ensure_future(Hass.run_in_executor(mock_base, record_span, "cancelled"))
        await asyncio.sleep(0.02)
        first.cancel()
        await Hass.run_in_executor(mock_base, record_span, "next")

    run_async(cancel_then_call())
    spans.sort(key=lambda span: span[1])
    if len(spans) != 2 or spans[1][1] < spans[0][2]:
        print("ERROR: a call after a cancelled one should wait for its worker, got {}".format(spans))
        failed += 1

    if not failed:
        print("✓ run_in_executor awaits without blocking, runs one call at a time and logs exceptions")
    return failed


def test_hainterface_service_callback_cancel_logged(my_predbat=None):
    """A handler cancelled by shutdown is logged rather than lost silently (#3460)"""
    print("\n=== Testing HAInterface service callback cancelled at shutdown ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", ha_url="http://localhost:8123")

    async def slow_callback(service_data):
        """Handler still running when shutdown cancels it"""
        await asyncio.sleep(10)

    mock_base.trigger_callback = slow_callback

    async def scenario():
        """Dispatch a slow handler, then cancel it as shutdown would"""
        ha_interface.ws_callback_lock = asyncio.Lock()  # socketLoop creates this; the test dispatches without one
        ha_interface.dispatch_service_callback({"domain": "select", "service": "select_option", "service_data": {"option": "save current"}})
        await asyncio.sleep(0.05)
        for task in list(ha_interface.ws_callback_tasks):
            task.cancel()
        await asyncio.sleep(0.05)

    run_async(scenario())
    if not any("cancelled by shutdown" in log and "save current" in log for log in mock_base.log_messages):
        print("ERROR: a cancelled handler should be logged")
        failed += 1
    elif ha_interface.ws_callback_tasks:
        print("ERROR: a finished handler task should be dropped from ws_callback_tasks")
        failed += 1
    else:
        print("✓ Cancelled handler logged")
    return failed


def run_hainterface_websocket_tests(my_predbat):
    """Run all HAInterface websocket tests"""
    print("\n" + "=" * 80)
    print("HAInterface Websocket Tests")
    print("=" * 80)

    failed = 0
    failed += test_hainterface_socketloop_auth_ok(my_predbat)
    failed += test_hainterface_socketloop_auth_invalid(my_predbat)
    failed += test_hainterface_socketloop_state_changed(my_predbat)
    failed += test_hainterface_socketloop_call_service(my_predbat)
    failed += test_hainterface_socketloop_result_failed(my_predbat)
    failed += test_hainterface_socketloop_message_closed(my_predbat)
    failed += test_hainterface_socketloop_error_limit(my_predbat)
    failed += test_hainterface_socketloop_error_count_limit(my_predbat)
    failed += test_hainterface_socketloop_exception_in_loop(my_predbat)
    failed += test_hainterface_socketloop_exception_in_startup(my_predbat)
    failed += test_hainterface_socketloop_update_pending(my_predbat)
    failed += test_hainterface_socketloop_service_register(my_predbat)
    failed += test_hainterface_socketloop_connection_drop_unblocks_queued_command(my_predbat)
    failed += test_hainterface_socketloop_result_null_success(my_predbat)
    failed += test_hainterface_socketloop_call_service_target_field(my_predbat)
    failed += test_hainterface_socketloop_ws_command(my_predbat)
    failed += test_hainterface_get_statistics(my_predbat)
    failed += test_hainterface_socketloop_connect_outage_tolerated(my_predbat)
    failed += test_hainterface_socketloop_connect_outage_limit(my_predbat)
    failed += test_hainterface_socketloop_other_startup_error_still_counted(my_predbat)
    failed += test_hainterface_socketloop_auth_ok_ends_outage(my_predbat)
    failed += test_hainterface_socketloop_handshake_rejection(my_predbat)
    failed += test_hainterface_socketloop_uses_base_session_factory(my_predbat)
    failed += test_hainterface_socketloop_callback_can_call_service(my_predbat)
    failed += test_hainterface_socketloop_callbacks_in_order(my_predbat)
    failed += test_hainterface_socketloop_callback_exception_logged(my_predbat)
    failed += test_hass_run_in_executor(my_predbat)
    failed += test_hainterface_service_callback_cancel_logged(my_predbat)

    print("\n" + "=" * 80)
    if failed == 0:
        print("✅ All HAInterface websocket tests passed!")
    else:
        print(f"❌ {failed} HAInterface websocket test(s) failed")
    print("=" * 80)

    return failed
