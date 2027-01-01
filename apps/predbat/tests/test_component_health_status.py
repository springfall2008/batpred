# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
# fmt on

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

from components import Components
from ha import HAInterface, HA_OUTAGE_LIMIT_SECONDS, run_async
from output import split_status_warning
from tests.test_component_base import TestComponent
from web import WebInterface


class FakeComponent:
    """Minimal component exposing its calculation state."""

    def __init__(self, is_calculating=False):
        self.calculating = is_calculating

    def is_calculating(self):
        """Return the configured calculation state."""
        return self.calculating


class FakeComponents:
    """Minimal stand-in for the Components registry, driven by a name -> is_alive map."""

    def __init__(self, alive_map, calculating_map=None):
        self.alive_map = alive_map
        self.calculating_map = calculating_map or {}

    def get_all(self):
        return list(self.alive_map.keys())

    def get_active(self):
        return list(self.alive_map.keys())

    def is_active(self, name):
        return True

    def is_alive(self, name):
        return self.alive_map[name]

    def load_error(self, name):
        """Every fake component loaded; the load-failure path is covered in test_components."""
        return None

    def get_error_count(self, name):
        return 0 if self.alive_map[name] else 1

    def get_component(self, name):
        """Return a fake component with the configured calculation state."""
        return FakeComponent(self.calculating_map.get(name, False))


def test_record_status_state_clamped(my_predbat):
    """
    Verify record_status() clamps the state written to the status sensor at 255 characters, the
    most Home Assistant will accept, while current_status keeps the full text.

    Motivated by #4990: the window warnings list every configured inverter component, so three or
    more push the message past 255 and an unclamped write would fail, leaving the dashboard with a
    stale status on exactly the cycles the warning matters.
    """
    print("*** Running test: record_status clamps the status sensor state at 255 characters")
    failed = 0

    saved_run_state = my_predbat.status_run_state
    try:
        long_message = "Warn: Inverter 0 unable to read charge window time - " + "x" * 300
        my_predbat.current_status = ""
        my_predbat.status_state = None
        my_predbat.status_detail = ""
        my_predbat.record_status(long_message, had_errors=True)

        state = my_predbat.dashboard_values.get(my_predbat.prefix + ".status", {}).get("state", None)
        if state is None:
            print("ERROR: status sensor was not published at all")
            failed = 1
        elif len(state) > 255:
            print("ERROR: status state is {} characters, Home Assistant rejects anything over 255".format(len(state)))
            failed = 1
        elif not state.startswith("Warn: Inverter 0 unable to read charge window time"):
            print("ERROR: clamped state lost the start of the message: {}".format(state[:80]))
            failed = 1
        elif len(my_predbat.current_status) <= 255:
            print("ERROR: current_status should keep the full unclamped message for the log, got {} characters".format(len(my_predbat.current_status)))
            failed = 1
        else:
            print("OK: state clamped to 255 characters ({}), full text kept in current_status ({})".format(len(state), len(my_predbat.current_status)))

        # The run's state follows the warning, so clamping from the end would cut it off first and the
        # History view would lose the state on exactly the long warnings - the warning is shortened instead
        saved_components = my_predbat.components
        my_predbat.components = None
        try:
            my_predbat.record_final_run_status("Freeze exporting", "")
            state = my_predbat.dashboard_values[my_predbat.prefix + ".status"]["state"]
            if len(state) > 255 or not state.endswith(" [Freeze exporting]") or not state.startswith("Warn: Inverter 0 unable to read charge window time"):
                print("ERROR: a long warning should be shortened to keep its state within 255 characters, got {} characters ending {!r}".format(len(state), state[-30:]))
                failed = 1

            # The same long warning recurring mid-run keeps the clamped form, state and all
            my_predbat.had_errors = False
            my_predbat.status_warning = None
            my_predbat.record_status(long_message, had_errors=True)
            state = my_predbat.dashboard_values[my_predbat.prefix + ".status"]["state"]
            if len(state) > 255 or not state.endswith(" [Freeze exporting]"):
                print("ERROR: a repeated long warning should keep its state within 255 characters, got {} characters ending {!r}".format(len(state), state[-30:]))
                failed = 1
        finally:
            my_predbat.components = saved_components
    finally:
        my_predbat.current_status = ""
        my_predbat.status_state = None
        my_predbat.status_detail = ""
        my_predbat.had_errors = False
        my_predbat.status_warning = None
        my_predbat.status_run_state = saved_run_state

    return failed


def test_record_status_under_warning(my_predbat):
    """
    Verify a run that raised a warning ends with its executed state after the warning on the
    status sensor ("Warn: ... [Exporting]"), keeping the warning's debug, without counting the
    warning again - and that a run whose had_errors came from somewhere that recorded no warning
    (a component thread) leaves the sensor alone rather than failing.

    A warning recorded during a run takes over the status sensor, and the run's own state used to be
    only logged, so a warning that recurred every cycle erased the executed state from the sensor's
    history and the History view rebuilt a day of force exports as charge holds.
    """
    print("*** Running test: a run's state is recorded after the warning it raised")
    failed = 0
    status_entity = my_predbat.prefix + ".status"
    saved_item = my_predbat.ha_interface.dummy_items.get(status_entity)
    saved_value = my_predbat.dashboard_values.get(status_entity)
    saved = (my_predbat.current_status, my_predbat.status_state, my_predbat.status_detail, my_predbat.status_run_state, my_predbat.had_errors, my_predbat.status_warning, my_predbat.status_warning_debug, my_predbat.components)
    warning = "Warn: Return bad float value unavailable from car_charging_soc"

    try:
        my_predbat.components = None
        my_predbat.had_errors = False
        my_predbat.status_warning = None
        my_predbat.record_status(warning, debug="https://example.invalid/failing", had_errors=True)
        published = my_predbat.dashboard_values[status_entity]
        error_count_before = published["attributes"]["error_count"]

        my_predbat.record_final_run_status("Exporting", " target 20%")
        published = my_predbat.dashboard_values[status_entity]
        attributes = published["attributes"]
        if published["state"] != warning + " [Exporting]":
            print("ERROR: expected the state after the warning, got {!r}".format(published["state"]))
            failed = 1
        elif attributes["detail"] != " target 20%":
            print("ERROR: the run's detail should be shown with its state, got {!r}".format(attributes["detail"]))
            failed = 1
        elif attributes["debug"] != "https://example.invalid/failing":
            print("ERROR: the warning's own debug should be kept, got {!r}".format(attributes["debug"]))
            failed = 1
        elif attributes["error_count"] != error_count_before:
            print("ERROR: the same warning should not be counted again: {} -> {}".format(error_count_before, attributes["error_count"]))
            failed = 1
        elif not attributes["error"]:
            print("ERROR: the sensor should still show the run as in error")
            failed = 1
        elif my_predbat.current_status != warning + " [Exporting] target 20%":
            print("ERROR: current_status should follow the sensor's state and detail, got {!r}".format(my_predbat.current_status))
            failed = 1
        else:
            print("OK: state and detail recorded after the warning, debug and error_count kept")

        # The next run raises the same warning mid-run: the state stays after it, so the sensor
        # doesn't flip to the bare warning and back every cycle
        my_predbat.had_errors = False
        my_predbat.status_warning = None
        my_predbat.record_status(warning, had_errors=True)
        if my_predbat.dashboard_values[status_entity]["state"] != warning + " [Exporting]":
            print("ERROR: a repeated warning should keep the state after it, got {!r}".format(my_predbat.dashboard_values[status_entity]["state"]))
            failed = 1
        elif my_predbat.dashboard_values[status_entity]["attributes"]["detail"] != " target 20%":
            print("ERROR: a repeated warning should keep the state's detail too, got {!r}".format(my_predbat.dashboard_values[status_entity]["attributes"]["detail"]))
            failed = 1

        # A different warning or error - e.g. a run bailing out without executing - is shown bare
        my_predbat.record_status("Error: Failed to fetch inverter data, not able to execute the plan", had_errors=True)
        if my_predbat.dashboard_values[status_entity]["state"] != "Error: Failed to fetch inverter data, not able to execute the plan":
            print("ERROR: a different error should be shown bare, got {!r}".format(my_predbat.dashboard_values[status_entity]["state"]))
            failed = 1
        elif my_predbat.dashboard_values[status_entity]["attributes"]["detail"] != "":
            print("ERROR: a bare error should not carry the previous state's detail, got {!r}".format(my_predbat.dashboard_values[status_entity]["attributes"]["detail"]))
            failed = 1

        # had_errors set by a component thread with no warning recorded, right after a restart
        my_predbat.dashboard_values[status_entity] = {"state": "Demand", "attributes": {}}
        my_predbat.current_status = None
        my_predbat.status_state = None
        my_predbat.status_detail = ""
        my_predbat.had_errors = True
        my_predbat.status_warning = None
        my_predbat.record_final_run_status("Exporting", "")
        if my_predbat.dashboard_values[status_entity]["state"] != "Demand":
            print("ERROR: with no warning recorded the sensor should be left alone, got {!r}".format(my_predbat.dashboard_values[status_entity]["state"]))
            failed = 1
        else:
            print("OK: no warning recorded, sensor left alone")
    finally:
        my_predbat.current_status, my_predbat.status_state, my_predbat.status_detail, my_predbat.status_run_state, my_predbat.had_errors, my_predbat.status_warning, my_predbat.status_warning_debug, my_predbat.components = saved
        if saved_item is None:
            my_predbat.ha_interface.dummy_items.pop(status_entity, None)
        else:
            my_predbat.ha_interface.dummy_items[status_entity] = saved_item
        if saved_value is None:
            my_predbat.dashboard_values.pop(status_entity, None)
        else:
            my_predbat.dashboard_values[status_entity] = saved_value

    return failed


def test_record_status_concurrent(my_predbat):
    """
    Verify record_status() calls from several threads at once don't lose an error_count increment,
    and that the status notification is sent with the lock released.

    Component threads (GE Cloud, Solis, ...) record status alongside the main loop, and error_count is
    a read-modify-write of the sensor's own attribute. The read is slowed here so that, without the
    status lock, the threads reliably read the same count and overwrite each other's increment.
    """
    print("*** Running test: concurrent record_status calls keep every error_count increment")
    failed = 0
    status_entity = my_predbat.prefix + ".status"
    saved_item = my_predbat.ha_interface.dummy_items.get(status_entity)
    saved_value = my_predbat.dashboard_values.get(status_entity)
    saved = (my_predbat.current_status, my_predbat.status_state, my_predbat.status_detail, my_predbat.status_run_state, my_predbat.had_errors, my_predbat.status_warning, my_predbat.status_warning_debug)
    original_get_state_wrapper = my_predbat.get_state_wrapper
    original_call_notify = my_predbat.call_notify
    saved_notify_flag = my_predbat.set_status_notify
    saved_previous_status = my_predbat.previous_status
    threads_count, calls_each = 4, 10

    def _slow_get_state_wrapper(*args, **kwargs):
        value = original_get_state_wrapper(*args, **kwargs)
        time.sleep(0.001)
        return value

    def _record_warnings():
        for _ in range(calls_each):
            my_predbat.record_status("Warn: concurrent test", had_errors=True)

    try:
        my_predbat.dashboard_values.pop(status_entity, None)
        my_predbat.ha_interface.dummy_items.pop(status_entity, None)
        my_predbat.get_state_wrapper = _slow_get_state_wrapper
        threads = [threading.Thread(target=_record_warnings) for _ in range(threads_count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        error_count = my_predbat.dashboard_values[status_entity]["attributes"]["error_count"]
        if error_count != threads_count * calls_each:
            print("ERROR: expected error_count {} after {} concurrent warnings, got {}".format(threads_count * calls_each, threads_count * calls_each, error_count))
            failed = 1
        else:
            print("OK: all {} concurrent warnings counted".format(error_count))
        my_predbat.get_state_wrapper = original_get_state_wrapper

        # The notification is sent with the lock released - over the websocket it can wait minutes
        # on another thread, and every other status would stall behind it
        notified = []

        def _fake_notify(message):
            result = {}

            def _try_lock():
                result["free"] = my_predbat.status_lock.acquire(blocking=False)
                if result["free"]:
                    my_predbat.status_lock.release()

            checker = threading.Thread(target=_try_lock)
            checker.start()
            checker.join()
            notified.append((message, result["free"]))

        my_predbat.call_notify = _fake_notify
        my_predbat.set_status_notify = True
        my_predbat.previous_status = None
        my_predbat.had_errors = False
        my_predbat.record_status("Exporting", notify=True)
        if len(notified) != 1 or "Exporting" not in notified[0][0]:
            print("ERROR: expected one 'Exporting' notification, got {}".format(notified))
            failed = 1
        elif not notified[0][1]:
            print("ERROR: the notification was sent while the status lock was held")
            failed = 1
        else:
            print("OK: status notification sent with the lock released")

        component = TestComponent(my_predbat)
        ready = threading.Barrier(threads_count)
        causes = [f"Fatal cause {index}" for index in range(threads_count)]

        def signal_and_report(cause):
            """Race the fatal signals and observe the cause each reporter sees."""
            ready.wait(timeout=5)
            component.fatal_error_occurred(cause)
            assert my_predbat.fatal_error
            observed_cause = my_predbat.fatal_error_reason
            my_predbat.report_fatal_error()
            return observed_cause

        with (
            patch.multiple(my_predbat, fatal_error=False, fatal_error_reason=None, fatal_error_reported=False, previous_status=None),
            patch.object(my_predbat, "dashboard_item") as dashboard_item,
            patch.object(my_predbat, "call_notify") as call_notify,
            ThreadPoolExecutor(max_workers=threads_count) as workers,
        ):
            observed_causes = list(workers.map(signal_and_report, causes))
            cause = my_predbat.fatal_error_reason
            assert cause in causes and observed_causes == [cause] * threads_count
            message = f"Error: Predbat stopping due to a fatal error ({cause})"
            dashboard_item.assert_called_once()
            assert dashboard_item.call_args.kwargs["state"] == message
            call_notify.assert_called_once_with(f"{my_predbat.prefix.capitalize()} status change to: {message}")
    finally:
        my_predbat.get_state_wrapper = original_get_state_wrapper
        my_predbat.call_notify = original_call_notify
        my_predbat.set_status_notify = saved_notify_flag
        my_predbat.previous_status = saved_previous_status
        my_predbat.current_status, my_predbat.status_state, my_predbat.status_detail, my_predbat.status_run_state, my_predbat.had_errors, my_predbat.status_warning, my_predbat.status_warning_debug = saved
        if saved_item is None:
            my_predbat.ha_interface.dummy_items.pop(status_entity, None)
        else:
            my_predbat.ha_interface.dummy_items[status_entity] = saved_item
        if saved_value is None:
            my_predbat.dashboard_values.pop(status_entity, None)
        else:
            my_predbat.dashboard_values[status_entity] = saved_value

    return failed


class FakeComparison:
    """Stand-in tariff comparison that records the given warnings, as re-reading a bad sensor would."""

    def __init__(self, my_predbat, warnings):
        self.my_predbat = my_predbat
        self.warnings = warnings

    def run_all(self):
        """Record each warning on the live instance."""
        for warning in self.warnings:
            self.my_predbat.record_status(warning, had_errors=True)


def test_record_status_after_comparison(my_predbat):
    """
    Verify a warning the midnight tariff comparison records, after the run's final status, ends up
    with the run's state after it rather than replacing it until the next run.

    The comparison runs after record_final_run_status() and re-reads sensors and rates, so a
    comparison-only warning (or a different one than the run raised) took over the status sensor
    with no state after it, so the History view read the rest of the run as no state at all.
    """
    print("*** Running test: a warning from the tariff comparison keeps the run's state after it")
    failed = 0
    status_entity = my_predbat.prefix + ".status"
    saved_item = my_predbat.ha_interface.dummy_items.get(status_entity)
    saved_value = my_predbat.dashboard_values.get(status_entity)
    saved = (my_predbat.current_status, my_predbat.status_state, my_predbat.status_detail, my_predbat.status_run_state, my_predbat.had_errors, my_predbat.status_warning, my_predbat.status_warning_debug, my_predbat.components, my_predbat.comparison)
    # The clean case goes through record_status(notify=True), which sends a notification and moves previous_status
    saved_previous_status = my_predbat.previous_status
    original_call_notify = my_predbat.call_notify
    run_warning = "Warn: Return bad float value unavailable from car_charging_soc"
    compare_warning = "Warn: Bad rate x provided in energy rates"

    try:
        my_predbat.components = None
        my_predbat.call_notify = lambda message: None
        for run_warnings, compare_warnings, expected in [
            ([], [compare_warning], compare_warning + " [Exporting]"),
            ([run_warning], [compare_warning, run_warning], run_warning + " [Exporting]"),
            ([run_warning], [run_warning], run_warning + " [Exporting]"),
            ([], [], "Exporting"),
        ]:
            my_predbat.reset_run_status()
            for warning in run_warnings:
                my_predbat.record_status(warning, had_errors=True)
            my_predbat.record_final_run_status("Exporting", " target 20%")
            my_predbat.comparison = FakeComparison(my_predbat, compare_warnings)
            my_predbat.run_comparison("Exporting", " target 20%")
            published = my_predbat.dashboard_values[status_entity]
            if published["state"] != expected or published["attributes"]["detail"] != " target 20%":
                print("ERROR: run warnings {} then comparison warnings {}: expected {!r} with its detail, got {!r} detail {!r}".format(run_warnings, compare_warnings, expected, published["state"], published["attributes"]["detail"]))
                failed = 1
        if not failed:
            print("OK: comparison warnings keep the run's state and detail after them")
    finally:
        my_predbat.current_status, my_predbat.status_state, my_predbat.status_detail, my_predbat.status_run_state, my_predbat.had_errors, my_predbat.status_warning, my_predbat.status_warning_debug, my_predbat.components, my_predbat.comparison = saved
        my_predbat.previous_status = saved_previous_status
        my_predbat.call_notify = original_call_notify
        if saved_item is None:
            my_predbat.ha_interface.dummy_items.pop(status_entity, None)
        else:
            my_predbat.ha_interface.dummy_items[status_entity] = saved_item
        if saved_value is None:
            my_predbat.dashboard_values.pop(status_entity, None)
        else:
            my_predbat.dashboard_values[status_entity] = saved_value

    return failed


def test_record_status_reset_locked(my_predbat):
    """
    Verify the start-of-run reset of had_errors and the recorded warning waits for the status lock.

    A component thread records its warning under the lock. If the reset ran outside it, the thread's
    warning could land between clearing had_errors and clearing the warning text, leaving had_errors
    set with no warning to add the run's state after.
    """
    print("*** Running test: the start-of-run status reset takes the status lock")
    failed = 0
    saved = (my_predbat.had_errors, my_predbat.status_warning, my_predbat.status_warning_debug)
    lock_held = threading.Event()
    release_lock = threading.Event()

    def _hold_lock():
        with my_predbat.status_lock:
            lock_held.set()
            release_lock.wait(5)

    holder = threading.Thread(target=_hold_lock)
    resetter = threading.Thread(target=my_predbat.reset_run_status)
    try:
        my_predbat.had_errors = True
        my_predbat.status_warning = "Warn: from a component thread"
        my_predbat.status_warning_debug = "debug"
        holder.start()
        lock_held.wait(5)
        resetter.start()
        resetter.join(0.2)
        if not resetter.is_alive() or not my_predbat.had_errors or my_predbat.status_warning is None:
            print("ERROR: the reset ran while another thread held the status lock")
            failed = 1
        release_lock.set()
        resetter.join(5)
        if my_predbat.had_errors or my_predbat.status_warning is not None or my_predbat.status_warning_debug != "":
            print("ERROR: the reset should clear had_errors and the warning once the lock is free, got {!r}".format((my_predbat.had_errors, my_predbat.status_warning, my_predbat.status_warning_debug)))
            failed = 1
        elif not failed:
            print("OK: the reset waits for the status lock, then clears the run's error state")
    finally:
        release_lock.set()
        holder.join(5)
        resetter.join(5)
        my_predbat.had_errors, my_predbat.status_warning, my_predbat.status_warning_debug = saved

    return failed


def test_record_status_run_state(my_predbat):
    """
    Verify the status sensor carries the state the last run carried out as its run_state attribute,
    with no warning text, so automations and the gateway can read it without parsing the state.

    The History view still decodes the state from the sensor's text ("Warn: ... [Exporting]"), as
    some recorder databases don't keep attribute history; this attribute is for live readers.
    """
    print("*** Running test: the status sensor's run_state attribute holds the run's plain state")
    failed = 0
    status_entity = my_predbat.prefix + ".status"
    health_entity = "binary_sensor." + my_predbat.prefix + "_components_healthy"
    saved_items = {entity: my_predbat.ha_interface.dummy_items.get(entity) for entity in (status_entity, health_entity)}
    saved_values = {entity: my_predbat.dashboard_values.get(entity) for entity in (status_entity, health_entity)}
    saved = (
        my_predbat.current_status,
        my_predbat.status_state,
        my_predbat.status_detail,
        my_predbat.status_run_state,
        my_predbat.had_errors,
        my_predbat.status_warning,
        my_predbat.status_warning_debug,
        my_predbat.components,
        my_predbat.previous_status,
    )
    original_call_notify = my_predbat.call_notify
    warning = "Warn: Return bad float value unavailable from car_charging_soc"

    def published():
        item = my_predbat.dashboard_values[status_entity]
        return item["state"], item["attributes"].get("run_state")

    def check(label, expected_state, expected_run_state):
        state, run_state = published()
        if state != expected_state or run_state != expected_run_state:
            print("ERROR: {}: expected state {!r} with run_state {!r}, got {!r} with run_state {!r}".format(label, expected_state, expected_run_state, state, run_state))
            return 1
        return 0

    try:
        my_predbat.call_notify = lambda message: None
        my_predbat.components = None

        # Straight after a restart, before any run has finished, there is no state to report
        my_predbat.status_run_state = None
        my_predbat.status_state = None
        my_predbat.reset_run_status()
        my_predbat.record_status(warning, had_errors=True)
        failed |= check("before the first run", warning, "")

        # A run that raised a warning: its state follows the warning in the text and is the attribute
        my_predbat.record_final_run_status("Exporting", " target 20%")
        failed |= check("a run that raised a warning", warning + " [Exporting]", "Exporting")

        # The same warning part way through the next run keeps the state, as the text does
        my_predbat.reset_run_status()
        my_predbat.record_status(warning, had_errors=True)
        failed |= check("a repeated warning mid-run", warning + " [Exporting]", "Exporting")

        # A run that stops before carrying anything out leaves the inverter on the previous run's state
        bail_out = "Error: Failed to fetch inverter data, not able to execute the plan"
        my_predbat.record_status(bail_out, had_errors=True)
        failed |= check("a run that stopped early", bail_out, "Exporting")

        # A clean run
        my_predbat.reset_run_status()
        my_predbat.record_final_run_status("Demand", "")
        failed |= check("a clean run", "Demand", "Demand")

        # A run that completed with a component failing reports the run's state, not the summary
        my_predbat.reset_run_status()
        my_predbat.components = FakeComponents({"octopus": False})
        my_predbat.record_final_run_status("Hold charging", "")
        state, run_state = published()
        if not state.startswith("Error: Complete run status Hold charging") or run_state != "Hold charging":
            print("ERROR: a component error should keep the run's state as run_state, got {!r} with run_state {!r}".format(state, run_state))
            failed = 1

        if not failed:
            print("OK: run_state follows the state each run carried out")
    finally:
        (
            my_predbat.current_status,
            my_predbat.status_state,
            my_predbat.status_detail,
            my_predbat.status_run_state,
            my_predbat.had_errors,
            my_predbat.status_warning,
            my_predbat.status_warning_debug,
            my_predbat.components,
            my_predbat.previous_status,
        ) = saved
        my_predbat.call_notify = original_call_notify
        for entity in (status_entity, health_entity):
            if saved_items[entity] is None:
                my_predbat.ha_interface.dummy_items.pop(entity, None)
            else:
                my_predbat.ha_interface.dummy_items[entity] = saved_items[entity]
            if saved_values[entity] is None:
                my_predbat.dashboard_values.pop(entity, None)
            else:
                my_predbat.dashboard_values[entity] = saved_values[entity]

    return failed


def test_record_status_icon(my_predbat):
    """
    Verify the icon the status sensor publishes for each run state is a canonical Material Design
    Icons name. Home Assistant follows MDI's deprecated-icon renames but not its aliases, so an alias
    such as "mdi:house" (an alias of "mdi:home") renders as a blank icon on dashboard cards (#6606).
    """
    print("*** Running test: the status sensor publishes a canonical icon for each state")
    failed = 0
    status_entity = my_predbat.prefix + ".status"
    saved_item = my_predbat.ha_interface.dummy_items.get(status_entity)
    saved_value = my_predbat.dashboard_values.get(status_entity)
    saved = (
        my_predbat.current_status,
        my_predbat.status_state,
        my_predbat.status_detail,
        my_predbat.had_errors,
        my_predbat.previous_status,
    )
    original_call_notify = my_predbat.call_notify
    expected_icons = [
        ("Demand", "mdi:home"),
        ("Demand, Hold for car", "mdi:car"),
        ("Charging", "mdi:battery-charging"),
        ("Exporting", "mdi:transmission-tower-export"),
        ("Freeze exporting", "mdi:information"),
        ("Idle", "mdi:information"),
    ]

    try:
        my_predbat.call_notify = lambda message: None
        for message, expected_icon in expected_icons:
            my_predbat.status_state = None
            my_predbat.status_detail = ""
            my_predbat.had_errors = False
            my_predbat.record_status(message)
            icon = my_predbat.dashboard_values[status_entity]["attributes"].get("icon")
            if icon != expected_icon:
                print("ERROR: status {!r} should publish icon {!r}, got {!r}".format(message, expected_icon, icon))
                failed = 1

        if not failed:
            print("OK: every status state publishes a canonical icon")
    finally:
        (
            my_predbat.current_status,
            my_predbat.status_state,
            my_predbat.status_detail,
            my_predbat.had_errors,
            my_predbat.previous_status,
        ) = saved
        my_predbat.call_notify = original_call_notify
        if saved_item is None:
            my_predbat.ha_interface.dummy_items.pop(status_entity, None)
        else:
            my_predbat.ha_interface.dummy_items[status_entity] = saved_item
        if saved_value is None:
            my_predbat.dashboard_values.pop(status_entity, None)
        else:
            my_predbat.dashboard_values[status_entity] = saved_value

    return failed


def check_threaded_web_restart(my_predbat):
    """Let a real component cross its poll boundary during a cycle with a web restart pending."""
    component = TestComponent(my_predbat)
    component.update_success_timestamp()
    registry = Components.__new__(Components)
    registry.components = {"octopus": component}
    registry.component_errors = {}
    handler = WebInterface.__new__(WebInterface)
    handler.base = my_predbat
    handler.log = my_predbat.log
    at_first_poll, resume, observed = (threading.Event() for _ in range(3))

    async def poll(_delay):
        """Advance the first poll on demand and signal when the loop reaches its next poll."""
        if not at_first_poll.is_set():
            at_first_poll.set()
            assert resume.wait(timeout=5)
        else:
            observed.set()
            await asyncio.sleep(0.01)

    def run_component():
        """Run the real component loop and signal if it exits in response to the request."""
        try:
            run_async(component.start())
        finally:
            observed.set()

    worker = threading.Thread(target=run_component, name="restart-test-component", daemon=True)
    registry.component_tasks = {"octopus": worker}

    with ThreadPoolExecutor(max_workers=1) as web_thread:

        def execute_with_restart(refetch_inverter):
            """Send a web request before allowing the component to recheck its stop flags."""
            assert web_thread.submit(run_async, handler.html_restart(None)).result(timeout=5).status == 200
            assert not my_predbat.stop_thread
            resume.set()
            assert observed.wait(timeout=5)
            return "Idle", ""

        with (
            patch("component_base.asyncio", wraps=asyncio) as component_asyncio,
            patch.multiple(my_predbat, components=registry, stop_thread=False, fatal_error=False, comparison=None),
            patch.object(my_predbat, "restart_requested", False, create=True),
            patch.object(my_predbat, "plan_once", return_value={"recomputed": True}),
            patch.object(my_predbat, "execute_once", side_effect=execute_with_restart),
            patch.object(my_predbat, "load_previous_value_from_ha", return_value=None),
            patch.object(my_predbat, "update_savings_totals"),
            patch.object(my_predbat, "_capture_debug_history"),
            patch.object(my_predbat, "save_current_config"),
            patch.object(my_predbat, "record_status") as record_status,
        ):
            component_asyncio.sleep.side_effect = poll
            worker.start()
            try:
                assert at_first_poll.wait(timeout=5)
                assert registry.is_alive("octopus")
                assert my_predbat.update_pred(scheduled=False) == {"recomputed": True, "executed": True}
                record_status.assert_called_once()
                assert record_status.call_args.args == ("Idle",), record_status.call_args
                assert registry.is_alive("octopus")
                assert my_predbat.restart_requested and not my_predbat.stop_thread
                assert not record_status.call_args.kwargs["notify"]
            finally:
                component.api_stop = True
                resume.set()
                worker.join(timeout=5)
                assert not worker.is_alive()


def test_component_health_status(my_predbat):
    """
    Verify record_final_run_status() marks the run as an error, naming the failed component(s),
    when a component is active but not alive - even though the plan itself computed successfully.
    """
    print("*** Running test: Component errors fail the recorded run status")
    failed = 0

    recorded_statuses = []
    original_record_status = my_predbat.record_status
    saved_run_state = my_predbat.status_run_state
    my_predbat.record_status = lambda message, debug="", had_errors=False, notify=False, extra="": recorded_statuses.append((message, had_errors))

    try:
        # --- All components healthy: final status should be the plan's own success status ---
        my_predbat.had_errors = False
        my_predbat.components = FakeComponents({"octopus": True, "gecloud": True})
        recorded_statuses.clear()
        my_predbat.record_final_run_status("Idle", "")

        if len(recorded_statuses) != 1 or recorded_statuses[0] != ("Idle", False):
            print("ERROR: Expected a single success status record, got {}".format(recorded_statuses))
            failed = 1
        else:
            print("OK: All components healthy -> success status recorded")

        # --- Octopus component in error (active but not alive): run must be recorded as an error ---
        my_predbat.had_errors = False
        my_predbat.components = FakeComponents({"octopus": False, "gecloud": True})
        recorded_statuses.clear()
        my_predbat.record_final_run_status("Idle", "")

        if len(recorded_statuses) != 1:
            print("ERROR: Expected a single status record for a failed component, got {}".format(recorded_statuses))
            failed = 1
        else:
            message, had_errors = recorded_statuses[0]
            if not had_errors:
                print("ERROR: Component error did not mark the run as an error")
                failed = 1
            elif "Octopus Energy Direct" not in message:
                print("ERROR: Failed component name not present in recorded status message: {}".format(message))
                failed = 1
            else:
                print("OK: Component error correctly recorded as an error, naming the component")

        # --- Multiple components in error: all should be listed ---
        my_predbat.had_errors = False
        my_predbat.components = FakeComponents({"octopus": False, "gecloud": False})
        recorded_statuses.clear()
        my_predbat.record_final_run_status("Idle", "")

        if len(recorded_statuses) != 1:
            print("ERROR: Expected a single status record for multiple failed components, got {}".format(recorded_statuses))
            failed = 1
        else:
            message, had_errors = recorded_statuses[0]
            if not had_errors or "Octopus Energy Direct" not in message or "GivEnergy Cloud" not in message:
                print("ERROR: Not all failed components listed in status message: {}".format(message))
                failed = 1
            else:
                print("OK: All failed components listed in the recorded error status")
            # The History view unwraps the run's own status from this summary, so the two must agree
            if split_status_warning(message) != ("Idle", message):
                print("ERROR: History should read the run status 'Idle' back out of {!r}, got {!r}".format(message, split_status_warning(message)))
                failed = 1
            else:
                print("OK: History reads the run status back out of the component error summary")

        # --- LoadML can appear unhealthy during a calculation without failing the run status ---
        my_predbat.had_errors = False
        my_predbat.components = FakeComponents({"load_ml": False}, calculating_map={"load_ml": True})
        recorded_statuses.clear()
        my_predbat.record_final_run_status("Export", "")

        if len(recorded_statuses) != 1 or recorded_statuses[0] != ("Export", False):
            print("ERROR: Calculating LoadML component should not fail the run status: {}".format(recorded_statuses))
            failed = 1
        else:
            print("OK: Calculating LoadML component does not fail the run status")

        # --- A LoadML failure outside calculation must still fail the run status ---
        my_predbat.had_errors = False
        my_predbat.components = FakeComponents({"load_ml": False}, calculating_map={"load_ml": False})
        recorded_statuses.clear()
        my_predbat.record_final_run_status("Demand", "")

        if len(recorded_statuses) != 1 or not recorded_statuses[0][1] or "ML Load Forecaster" not in recorded_statuses[0][0]:
            print("ERROR: Non-calculating failed LoadML component did not fail the run status: {}".format(recorded_statuses))
            failed = 1
        else:
            print("OK: LoadML failure outside calculation still fails the run status")

        # A web restart can arrive during execution, before the standalone loop starts teardown.
        check_threaded_web_restart(my_predbat)

        # An exited task can indicate a failure or expected teardown.
        my_predbat.components = FakeComponents({"octopus": False})
        for requested, stopping, fatal, expect_error in (
            (True, True, False, False),
            (False, False, False, True),
            (True, False, False, True),
            (False, True, True, True),
            (True, True, True, True),
        ):
            with (
                patch.object(my_predbat, "restart_requested", False, create=True),
                patch.multiple(my_predbat, stop_thread=stopping, fatal_error=fatal),
                patch.object(my_predbat, "record_status") as record_status,
                patch.object(my_predbat, "dashboard_item") as dashboard_item,
            ):
                if requested:
                    handler = WebInterface.__new__(WebInterface)
                    handler.base = my_predbat
                    handler.log = my_predbat.log
                    with patch.object(handler, "request_restart", wraps=handler.request_restart) as request_restart:
                        assert run_async(handler.html_restart(None)).status == 200
                    request_restart.assert_called_once_with()
                    assert my_predbat.restart_requested
                my_predbat.record_final_run_status("Idle", "")
                record_status.assert_called_once()
                if fatal:
                    assert record_status.call_args.args == ("Error: Predbat stopping due to a fatal error (see log for details)",)
                    assert record_status.call_args.kwargs["had_errors"]
                    assert record_status.call_args.kwargs["notify"]
                    dashboard_item.assert_not_called()
                elif expect_error:
                    assert "Octopus Energy Direct" in record_status.call_args.args[0]
                    assert record_status.call_args.kwargs["had_errors"]
                    assert record_status.call_args.kwargs["notify"]
                    assert dashboard_item.call_args.kwargs["state"] == "off"
                else:
                    assert record_status.call_args.args == ("Idle",)
                    assert not record_status.call_args.kwargs.get("had_errors", False)
                    assert not record_status.call_args.kwargs["notify"]
                    dashboard_item.assert_not_called()
                assert my_predbat.fatal_error == fatal

        # A fatal outage can stop every task while the engine is still finishing a cycle.
        ha_interface = HAInterface.__new__(HAInterface)
        ha_interface.base = my_predbat
        ha_interface.log = my_predbat.log
        outage = SimpleNamespace(failure=lambda: "expired")
        for failure_stage, notifications_enabled in (("before sample", True), ("during sample", True), ("inverter re-read", True), ("inverter re-read", False), ("shutdown", True)):
            with (
                patch.multiple(
                    my_predbat,
                    fatal_error=False,
                    fatal_error_reason=None,
                    fatal_error_reported=False,
                    stop_thread=False,
                    had_errors=failure_stage == "during sample",
                    set_status_notify=notifications_enabled,
                    previous_status=None,
                    status_state=None,
                    status_detail="",
                    status_warning=None,
                    status_warning_debug="",
                    current_status="",
                    record_status=original_record_status,
                ),
                patch.object(my_predbat, "dashboard_item") as dashboard_item,
                patch.object(my_predbat, "call_notify") as call_notify,
                patch.object(my_predbat.components, "get_all", wraps=my_predbat.components.get_all) as get_all,
                patch.object(my_predbat.components, "is_alive", return_value=False) as is_alive,
            ):
                if failure_stage == "inverter re-read":
                    with (
                        patch.object(my_predbat, "plan_once", return_value={"recomputed": True}),
                        patch.object(my_predbat, "fetch_inverter_data", side_effect=lambda: ha_interface.outage_failure(outage, "connection error") or False),
                    ):
                        assert my_predbat.update_pred() == {"recomputed": True, "executed": False}
                elif failure_stage == "during sample":
                    is_alive.side_effect = lambda name: ha_interface.outage_failure(outage, "WebSocket closed") or False
                    my_predbat.record_final_run_status("Idle", "")
                else:
                    ha_interface.outage_failure(outage, "WebSocket closed")
                    ha_interface.fatal_error_occurred("Home Assistant WebSocket failed to reconnect")
                    if failure_stage == "shutdown":
                        with patch.object(my_predbat, "components", None):
                            run_async(my_predbat.terminate())
                    else:
                        my_predbat.record_final_run_status("Idle", "")
                reason = "Home Assistant has been unavailable for {} minutes".format(HA_OUTAGE_LIMIT_SECONDS // 60)
                message = "Error: Predbat stopping due to a fatal error ({})".format(reason)
                assert my_predbat.fatal_error
                if failure_stage == "before sample":
                    get_all.assert_not_called()
                dashboard_item.assert_called_once()
                assert dashboard_item.call_args.args == (my_predbat.prefix + ".status",)
                assert dashboard_item.call_args.kwargs["state"] == message
                assert dashboard_item.call_args.kwargs["attributes"]["error"]
                my_predbat.record_status("Error: HA interface not active", had_errors=True, notify=True)
                my_predbat.record_status_under_warning("Demand")
                with patch.object(my_predbat, "components", None):
                    run_async(my_predbat.terminate())
                dashboard_item.assert_called_once()
                assert my_predbat.status_state == message
                if notifications_enabled:
                    call_notify.assert_called_once_with(f"{my_predbat.prefix.capitalize()} status change to: {message}")
                else:
                    call_notify.assert_not_called()

        # An unexpected HA state read-back can raise after the status POST.
        ha_interface.db_mirror_list = {}
        ha_interface.db_enable = ha_interface.db_primary = False
        ha_interface.ha_key = "test-key"
        message = "Error: Predbat stopping due to a fatal error (Original fatal cause)"
        with (
            patch.multiple(my_predbat, components=None, ha_interface=ha_interface, fatal_error=False, fatal_error_reason=None, fatal_error_reported=False, stop_thread=False),
            patch.multiple(
                my_predbat,
                record_status=original_record_status,
                set_status_notify=True,
                previous_status=None,
                status_state=None,
                status_detail="",
                status_warning=None,
                status_warning_debug="",
                current_status="",
            ),
            patch.object(my_predbat, "get_state_wrapper", return_value=0),
            patch.object(my_predbat, "call_notify") as call_notify,
            patch.object(my_predbat, "dashboard_item", wraps=my_predbat.dashboard_item) as dashboard_item,
            patch.object(ha_interface, "api_call", side_effect=[{}, ["unexpected JSON array"], {}, None]) as api_call,
        ):
            ha_interface.fatal_error_occurred("Original fatal cause")
            my_predbat.report_fatal_error()
            assert api_call.call_count == 2
            call_notify.assert_not_called()
            assert not my_predbat.fatal_error_reported, "a failed state write must leave fatal reporting eligible for retry"
            ha_interface.fatal_error_occurred("Later failure")
            run_async(my_predbat.terminate())
            assert my_predbat.fatal_error_reported
            assert dashboard_item.call_count == 2
            assert dashboard_item.call_args.kwargs["state"] == message
            my_predbat.report_fatal_error()
            call_notify.assert_called_once_with(f"{my_predbat.prefix.capitalize()} status change to: {message}")

        # --- Pre-existing error takes precedence, and is not overwritten by the component check ---
        my_predbat.had_errors = True
        my_predbat.status_warning = None
        my_predbat.components = FakeComponents({"octopus": False})
        recorded_statuses.clear()
        my_predbat.record_final_run_status("Idle", "")

        if recorded_statuses:
            print("ERROR: record_status should not be called again when had_errors was already set: {}".format(recorded_statuses))
            failed = 1
        else:
            print("OK: Pre-existing error state left untouched by the component health check")
    finally:
        my_predbat.had_errors = False
        my_predbat.status_warning = None
        my_predbat.components = None
        my_predbat.record_status = original_record_status
        my_predbat.status_run_state = saved_run_state

    return failed
