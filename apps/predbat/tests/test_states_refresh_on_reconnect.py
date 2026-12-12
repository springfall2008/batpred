# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

import time

from tests.test_hainterface_common import MockBase, create_ha_interface
from ha import HA_START_WAIT_SECONDS
from http_sync import HttpError


def _run_update_time_loop(my_predbat, refresh_pending, refreshed=True):
    """Run one update_time_loop tick with the planning work and the refresh stubbed out, returning what ran."""
    calls = []
    my_predbat.ha_interface.websocket_active = True
    my_predbat.ha_interface.states_refresh_pending = refresh_pending

    def refresh_states_after_reconnect():
        """Stand in for the reconnect refresh."""
        calls.append("refresh")
        return refreshed

    my_predbat.ha_interface.refresh_states_after_reconnect = refresh_states_after_reconnect
    my_predbat.load_user_config = lambda *args, **kwargs: None
    my_predbat.validate_config = lambda *args, **kwargs: None
    my_predbat.validate_config_schedule_retry = lambda *args, **kwargs: None
    my_predbat.update_pred = lambda *args, **kwargs: calls.append("update_pred")
    my_predbat.create_entity_list = lambda *args, **kwargs: None
    my_predbat.check_entity_refresh = lambda *args, **kwargs: None
    my_predbat.quick_inverter_data_update = lambda *args, **kwargs: None
    my_predbat.prediction_started = False
    my_predbat.update_pending = False
    my_predbat.update_time_loop(None)
    return calls


def test_states_refresh_on_reconnect(my_predbat):
    """
    After a web socket reconnect the 15-second loop re-reads every state, then replans (#6355).

    Home Assistant does not restore states written by POST /api/states, so after an HA restart the
    cache still held entities HA had lost. The reconnect set update_pending, but the 15-second loop
    consumed it without refreshing the cache (only the 5-minute loop did), so entities Predbat creates
    only when they are missing from the cache stayed gone until Predbat restarted.
    """
    print("*** Running test: State cache refreshed after a web socket reconnect (#6355)")
    failed = 0

    calls = _run_update_time_loop(my_predbat, refresh_pending=True)
    if calls != ["refresh", "update_pred"]:
        print("ERROR: after a reconnect update_time_loop should refresh the states and then replan, got {}".format(calls))
        failed = 1
    else:
        print("OK: states refreshed, then a replan, after a reconnect")

    calls = _run_update_time_loop(my_predbat, refresh_pending=True, refreshed=False)
    if calls != ["refresh"]:
        print("ERROR: a refresh that did not happen should not replan, got {}".format(calls))
        failed = 1
    else:
        print("OK: no replan when the refresh is held or fails")

    calls = _run_update_time_loop(my_predbat, refresh_pending=False)
    if calls:
        print("ERROR: without a reconnect update_time_loop should do nothing extra, got {}".format(calls))
        failed = 1
    else:
        print("OK: nothing extra without a reconnect")

    return failed


def _interface(running, read):
    """Build an HAInterface owing a reconnect refresh, with the start-up probe and the state read stubbed."""
    interface = create_ha_interface(MockBase(), ha_key="test_key", ha_url="http://localhost:8123")
    interface.states_refresh_pending = True
    interface.states_refresh_since = time.monotonic()
    calls = []
    interface.ha_core_running = lambda: running

    def update_states():
        """Stand in for the full state read."""
        calls.append("update_states")
        if isinstance(read, Exception):
            raise read
        return read

    interface.update_states = update_states
    return interface, calls


def test_refresh_states_after_reconnect(my_predbat=None):
    """refresh_states_after_reconnect() waits for Home Assistant to start, and keeps a failed refresh owed (#6355)"""
    print("*** Running test: refresh_states_after_reconnect()")
    failed = 0

    interface, calls = _interface(running=True, read=True)
    interface.states_refresh_pending = False
    if interface.refresh_states_after_reconnect() or calls:
        print("ERROR: nothing owed should read nothing")
        failed = 1

    interface, calls = _interface(running=True, read=True)
    if not interface.refresh_states_after_reconnect() or calls != ["update_states"] or interface.states_refresh_pending:
        print("ERROR: an owed refresh with Home Assistant running should read once and clear the flag")
        failed = 1

    interface, calls = _interface(running=False, read=True)
    if interface.refresh_states_after_reconnect() or calls or not interface.states_refresh_pending:
        print("ERROR: the refresh should wait, still owed, while Home Assistant starts")
        failed = 1

    interface, calls = _interface(running=False, read=True)
    interface.states_refresh_since = time.monotonic() - HA_START_WAIT_SECONDS - 1
    if not interface.refresh_states_after_reconnect() or calls != ["update_states"]:
        print("ERROR: after waiting HA_START_WAIT_SECONDS the refresh should go ahead anyway")
        failed = 1

    interface, calls = _interface(running=True, read=False)
    if interface.refresh_states_after_reconnect() or not interface.states_refresh_pending:
        print("ERROR: a failed read should stay owed")
        failed = 1

    interface, calls = _interface(running=True, read=RuntimeError("bad item"))
    if interface.refresh_states_after_reconnect() or not interface.states_refresh_pending:
        print("ERROR: a read that raises should stay owed")
        failed = 1
    elif not any("bad item" in log for log in interface.base.log_messages):
        print("ERROR: a read that raises should be logged")
        failed = 1

    if not failed:
        print("OK: refresh waits for Home Assistant, gives up waiting in time, and stays owed on failure")
    return failed


def test_ha_core_running(my_predbat=None):
    """ha_core_running() reads Home Assistant's start-up state from /api/config (#6355)"""
    print("*** Running test: ha_core_running() reads /api/config")
    failed = 0
    interface = create_ha_interface(MockBase(), ha_key="test_key", ha_url="http://localhost:8123")
    for answer, expected in (({"state": "RUNNING"}, True), ({"state": " running "}, True), ({"state": "NOT_RUNNING"}, False), ({"state": "STARTING"}, False), ({"version": "2026.11"}, True), ({"state": None}, True), (None, False)):
        interface.api_call = lambda endpoint, *args, answer=answer, **kwargs: answer if endpoint == "/api/config" and kwargs.get("track_outage") is False else None
        if interface.ha_core_running() != expected:
            print("ERROR: /api/config answer {} should give {} (probed without outage tracking)".format(answer, expected))
            failed = 1

    def request_error(endpoint, *args, **kwargs):
        """Raise the request error api_call re-raises when not tracking outages."""
        raise HttpError("redirect loop")

    interface.api_call = request_error
    if interface.ha_core_running() is not True:
        print("ERROR: a request error from the probe should let the read go ahead, not raise or wait")
        failed = 1

    if not failed:
        print("OK: RUNNING or no usable state count as running; starting or no answer do not")
    return failed
