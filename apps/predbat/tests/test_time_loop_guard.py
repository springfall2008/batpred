# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

from types import SimpleNamespace
from unittest.mock import patch

from component_base import ComponentBase


def _run_guard(my_predbat, loop):
    """Run a run-loop callback that is expected to refuse to run, returning the exception it raised."""
    try:
        loop(None)
    except Exception as e:
        return e
    return None


def test_time_loop_guard(my_predbat):
    """
    Verify the run-loop HA interface guards report the missing interface and set fatal_error when
    ha_interface is None. update_time_loop's log line used to read ha_interface.db_primary
    unconditionally, so the one case the guard exists for raised AttributeError before
    fatal_error could be set, leaving Predbat running with no way to stop it (#5135).
    """
    print("*** Running test: Run-loop guard with no HA interface")
    failed = 0

    for loop_name in ("update_time_loop", "run_time_loop"):
        # Each test gets its own PredBat, so clearing the interface here cannot reach another test
        my_predbat.ha_interface = None
        my_predbat.fatal_error = False
        my_predbat.fatal_error_reason = None
        my_predbat.fatal_error_reported = False

        error = _run_guard(my_predbat, getattr(my_predbat, loop_name))

        if isinstance(error, AttributeError):
            print("ERROR: {} raised AttributeError ({}) rather than reporting the missing HA interface".format(loop_name, error))
            failed = 1
        elif error is None:
            print("ERROR: {} did not raise when ha_interface is None".format(loop_name))
            failed = 1
        elif "HA interface not active" not in str(error):
            print("ERROR: {} raised an unexpected exception: {}".format(loop_name, error))
            failed = 1
        else:
            print("OK: {} reported the missing HA interface".format(loop_name))

        if not my_predbat.fatal_error:
            print("ERROR: {} did not set fatal_error when ha_interface is None".format(loop_name))
            failed = 1
        else:
            print("OK: {} set fatal_error when ha_interface is None".format(loop_name))

        component = SimpleNamespace(base=my_predbat)
        ComponentBase.fatal_error_occurred(component, "Later component failure")
        if my_predbat.fatal_error_reason != "HA interface not active":
            print("ERROR: {} recorded fatal cause {!r}".format(loop_name, my_predbat.fatal_error_reason))
            failed = 1
            continue

        my_predbat.set_status_notify = True
        my_predbat.previous_status = None
        with patch.object(my_predbat, "dashboard_item") as dashboard_item, patch.object(my_predbat, "call_notify") as call_notify:
            my_predbat.report_fatal_error()
            my_predbat.report_fatal_error()
            message = "Error: Predbat stopping due to a fatal error (HA interface not active)"
            dashboard_item.assert_called_once()
            assert dashboard_item.call_args.kwargs["state"] == message
            call_notify.assert_called_once_with(f"{my_predbat.prefix.capitalize()} status change to: {message}")

        my_predbat.fatal_error = False
        my_predbat.fatal_error_reason = None
        my_predbat.ha_interface = SimpleNamespace(websocket_active=False, db_primary=False)
        ComponentBase.fatal_error_occurred(component, "Earlier component failure")
        assert _run_guard(my_predbat, getattr(my_predbat, loop_name)) is not None
        assert my_predbat.fatal_error_reason == "Earlier component failure", loop_name

    return failed
