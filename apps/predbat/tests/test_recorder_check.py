# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long

"""Tests for the recorder check (#6288): Predbat asks Home Assistant's recorder whether it records each entity it reads history from."""

from datetime import timedelta
from unittest.mock import patch

from tests.test_infra import TestHAInterface

NOT_RECORDED_WARN = "Warn: Recorder check: Home Assistant's recorder doesn't record"


def setup_check(my_predbat, entities=("sensor.load_today", "sensor.pv_today")):
    """Give my_predbat a fresh test interface with a key, the given entities noted and the check never run; return the captured log lines."""
    ha = TestHAInterface()
    ha.ha_key = "test_key"
    ha.base = my_predbat
    my_predbat.ha_interface = ha
    my_predbat.recorder_check_entities = set(entities)
    my_predbat.recorder_check_last = None
    my_predbat.recorder_check_retry = []
    logs = []
    my_predbat.log = logs.append
    return ha, logs


def warned(logs, entity_id=None):
    """Return the "doesn't record" warnings, for one entity when given."""
    return [line for line in logs if line.startswith(NOT_RECORDED_WARN) and (entity_id is None or entity_id in line)]


def test_recorder_check_notes_reads(my_predbat):
    """get_history_wrapper() notes the entity it reads, unless recorder_check=False (the web entity pages and agent tools); non-entities are ignored."""
    failed = 0
    setup_check(my_predbat, entities=())
    my_predbat.get_history_wrapper("sensor.load_today", 1, required=False)
    my_predbat.get_history_wrapper("sensor.some_user_chart", 1, required=False, tracked=False, recorder_check=False)
    my_predbat.note_history_read("not an entity")
    my_predbat.note_history_read(None)
    my_predbat.get_history_wrapper("sensor.GivTCP_Load_Today", 1, required=False)
    if my_predbat.recorder_check_entities != {"sensor.load_today", "sensor.givtcp_load_today"}:
        print("ERROR: expected sensor.load_today and the lower-cased sensor.givtcp_load_today noted, got {}".format(my_predbat.recorder_check_entities))
        failed += 1
    return failed


def test_recorder_check_reports(my_predbat):
    """An entity the recorder doesn't record gets one warning naming it; a recorded one none; and with all recorded, one Info summary."""
    failed = 0
    ha, logs = setup_check(my_predbat)
    ha.recorder_answers["sensor.pv_today"] = (False, None)
    my_predbat.recorder_check(my_predbat.now_utc)
    if len(warned(logs)) != 1 or not warned(logs, "sensor.pv_today"):
        print("ERROR: expected one warning naming sensor.pv_today, got {}".format(logs))
        failed += 1
    if sorted(ha.recorder_calls) != ["sensor.load_today", "sensor.pv_today"]:
        print("ERROR: expected both entities asked about, got {}".format(ha.recorder_calls))
        failed += 1
    if not ha.recorder_timeouts or any(timeout is None or timeout > 5 for timeout in ha.recorder_timeouts):
        print("ERROR: each question should wait at most 5 s, got timeouts {}".format(ha.recorder_timeouts))
        failed += 1

    ha, logs = setup_check(my_predbat)
    my_predbat.recorder_check(my_predbat.now_utc)
    if warned(logs) or not any("all 2 entities Predbat reads history from are recorded" in line for line in logs):
        print("ERROR: expected no warnings and an all-recorded summary, got {}".format(logs))
        failed += 1
    return failed


def test_recorder_check_daily(my_predbat):
    """The check runs the first time, not again within 24 hours, and again after them."""
    failed = 0
    ha, logs = setup_check(my_predbat)
    now = my_predbat.now_utc
    my_predbat.recorder_check(now)
    my_predbat.recorder_check(now + timedelta(hours=23))
    if len(ha.recorder_calls) != 2:
        print("ERROR: expected 2 calls after a run and a second within 24 h, got {}".format(ha.recorder_calls))
        failed += 1
    my_predbat.recorder_check(now + timedelta(hours=24))
    if len(ha.recorder_calls) != 4:
        print("ERROR: expected the check to run again after 24 h, got {}".format(ha.recorder_calls))
        failed += 1
    return failed


def test_recorder_check_skips(my_predbat):
    """Old Home Assistant and a non-admin key stop the check after one question with an Info line; db_primary, no key and nothing noted ask nothing."""
    failed = 0
    for reason, expect in (("unsupported", "2026.7 or later"), ("unauthorized", "isn't an admin")):
        ha, logs = setup_check(my_predbat)
        ha.recorder_answers = {entity: (None, reason) for entity in ("sensor.load_today", "sensor.pv_today")}
        my_predbat.recorder_check(my_predbat.now_utc)
        if len(ha.recorder_calls) != 1 or warned(logs) or not any(expect in line and line.startswith("Info:") for line in logs):
            print("ERROR: {}: expected one question, no warning and an Info naming the cause, got calls {} logs {}".format(reason, ha.recorder_calls, logs))
            failed += 1

    ha, logs = setup_check(my_predbat)
    ha.db_primary = True
    ha.db_enable = True
    my_predbat.recorder_check(my_predbat.now_utc)
    if ha.recorder_calls or not any("db_primary" in line for line in logs):
        print("ERROR: db_primary: expected no questions and a skipped line, got calls {} logs {}".format(ha.recorder_calls, logs))
        failed += 1

    ha, logs = setup_check(my_predbat)
    ha.ha_key = None
    my_predbat.recorder_check(my_predbat.now_utc)
    if ha.recorder_calls or logs:
        print("ERROR: no key: expected nothing asked or logged, got calls {} logs {}".format(ha.recorder_calls, logs))
        failed += 1

    # An interface without the attributes the check reads (e.g. another host's adapter) fails once a day, not every cycle
    _, logs = setup_check(my_predbat)
    my_predbat.ha_interface = object()
    my_predbat.recorder_check(my_predbat.now_utc)
    my_predbat.recorder_check(my_predbat.now_utc + timedelta(minutes=5))
    if len([line for line in logs if "Recorder check: failed" in line]) != 1:
        print("ERROR: a failing check should be logged once and not retried next cycle, got {}".format(logs))
        failed += 1

    ha, logs = setup_check(my_predbat, entities=())
    my_predbat.recorder_check(my_predbat.now_utc)
    if ha.recorder_calls or my_predbat.recorder_check_last is not None:
        print("ERROR: nothing noted: expected the check left for a later cycle, got calls {}".format(ha.recorder_calls))
        failed += 1
    return failed


def test_recorder_check_no_answer(my_predbat):
    """When Home Assistant doesn't answer, the rest are left and the check runs again an hour later, not a day."""
    failed = 0
    ha, logs = setup_check(my_predbat, entities=("sensor.a", "sensor.b", "sensor.c"))
    ha.recorder_answers["sensor.b"] = (None, "no_answer")
    now = my_predbat.now_utc
    my_predbat.recorder_check(now)
    if ha.recorder_calls != ["sensor.a", "sensor.b"] or not any("2 left for a check in 1 hour" in line for line in logs):
        print("ERROR: expected sensor.c left after sensor.b went unanswered, got calls {} logs {}".format(ha.recorder_calls, logs))
        failed += 1
    ha.recorder_answers = {"sensor.a": (False, None)}
    my_predbat.recorder_check(now + timedelta(minutes=59))
    if len(ha.recorder_calls) != 2:
        print("ERROR: expected no retry within the hour, got {}".format(ha.recorder_calls))
        failed += 1
    logs.clear()
    my_predbat.recorder_check(now + timedelta(minutes=61))
    if ha.recorder_calls[2:] != ["sensor.b", "sensor.c"] or warned(logs):
        print("ERROR: expected only the unreached sensor.b and sensor.c asked after an hour, with no repeat warning, got calls {} logs {}".format(ha.recorder_calls, logs))
        failed += 1
    if any("all 2 entities" in line for line in logs) or not any("the 2 entities left from the last check are recorded" in line for line in logs):
        print("ERROR: a retry should report only on the entities it asked about, not claim all are recorded, got {}".format(logs))
        failed += 1
    my_predbat.recorder_check(now + timedelta(hours=25, minutes=2))
    if ha.recorder_calls[4:] != ["sensor.a", "sensor.b", "sensor.c"]:
        print("ERROR: expected the next daily check to ask about all three again, got {}".format(ha.recorder_calls))
        failed += 1

    # A definite error for one entity skips just that one, with no hourly retry
    ha, logs = setup_check(my_predbat, entities=("sensor.a", "sensor.b", "sensor.c"))
    ha.recorder_answers = {"sensor.a": (None, "Entity ID sensor.a is not a valid entity ID"), "sensor.c": (False, None)}
    my_predbat.recorder_check(my_predbat.now_utc)
    if ha.recorder_calls != ["sensor.a", "sensor.b", "sensor.c"] or not warned(logs, "sensor.c") or my_predbat.recorder_check_retry or not any("couldn't say whether its recorder records sensor.a" in line for line in logs):
        print("ERROR: expected sensor.a skipped, the others asked, sensor.c warned and nothing left to retry, got calls {} logs {}".format(ha.recorder_calls, logs))
        failed += 1

    # A retry where one entity gets a definite error doesn't claim the ones it asked about are all recorded
    ha, logs = setup_check(my_predbat, entities=("sensor.a", "sensor.b", "sensor.c"))
    ha.recorder_answers["sensor.b"] = (None, "no_answer")
    now = my_predbat.now_utc
    my_predbat.recorder_check(now)
    ha.recorder_answers = {"sensor.b": (None, "Entity ID sensor.b is not a valid entity ID")}
    logs.clear()
    my_predbat.recorder_check(now + timedelta(minutes=61))
    if ha.recorder_calls[2:] != ["sensor.b", "sensor.c"] or any("left from the last check are recorded" in line for line in logs) or not any("couldn't say whether its recorder records sensor.b" in line for line in logs):
        print("ERROR: a retry with an unknown answer should not report the entities as recorded, got calls {} logs {}".format(ha.recorder_calls, logs))
        failed += 1

    # Out of time before the first question: nothing asked, everything left for the retry
    ha, logs = setup_check(my_predbat)
    with patch("recorder_check.RECORDER_CHECK_BUDGET_SECONDS", -1):
        my_predbat.recorder_check(my_predbat.now_utc)
    if ha.recorder_calls or not any("0 of 2 entities" in line for line in logs):
        print("ERROR: budget spent: expected nothing asked and both left, got calls {} logs {}".format(ha.recorder_calls, logs))
        failed += 1
    return failed


def test_recorder_check_never_raises(my_predbat):
    """An exception while checking is logged as a warning, not raised into the plan cycle."""
    failed = 0
    ha, logs = setup_check(my_predbat)
    ha.recorder_answers["sensor.load_today"] = RuntimeError("boom")
    try:
        my_predbat.recorder_check(my_predbat.now_utc)
    except Exception as e:
        print("ERROR: recorder_check raised {}".format(e))
        return 1
    if not any(line.startswith("Warn: Recorder check: failed: boom") for line in logs):
        print("ERROR: expected the failure logged, got {}".format(logs))
        failed += 1
    return failed


def test_recorder_check_bookkeeping(my_predbat):
    """The plan cycle's bookkeeping runs the check on a scheduled cycle and not on an unscheduled one."""
    from contextlib import ExitStack
    from copy import deepcopy

    from tests.test_plan_execute_split import _quiet_bookkeeping

    saved = dict(vars(my_predbat))
    saved["args"] = deepcopy(my_predbat.args)
    for name in ("control_ledger", "dashboard_values", "dashboard_index", "dashboard_index_app"):
        if name in saved:
            saved[name] = deepcopy(saved[name])
    failed = 0
    try:
        _quiet_bookkeeping(my_predbat)
        for scheduled in (True, False):
            with ExitStack() as stack:
                check = stack.enter_context(patch.object(my_predbat, "recorder_check"))
                for name in ("save_current_config", "_capture_debug_history", "record_final_run_status"):
                    stack.enter_context(patch.object(my_predbat, name))
                my_predbat._post_run_bookkeeping("Demand", "", scheduled, True)
            if check.call_count != (1 if scheduled else 0):
                print("ERROR: scheduled={}: expected the recorder check run {} time(s), got {}".format(scheduled, 1 if scheduled else 0, check.call_count))
                failed += 1
    finally:
        vars(my_predbat).clear()
        vars(my_predbat).update(saved)
    return failed


def run_recorder_check_tests(my_predbat):
    """Run the recorder check tests (#6288)."""
    print("**** Running recorder check tests (#6288) ****")
    saved = (my_predbat.ha_interface, my_predbat.log)
    failed = 0
    try:
        for test in (test_recorder_check_notes_reads, test_recorder_check_reports, test_recorder_check_daily, test_recorder_check_skips, test_recorder_check_no_answer, test_recorder_check_never_raises, test_recorder_check_bookkeeping):
            result = test(my_predbat)
            print("{} {}".format("✓" if not result else "✗", test.__name__))
            failed += result
    finally:
        my_predbat.ha_interface, my_predbat.log = saved
    return failed
