# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# Test Hanchu ESS cloud control logic
# -----------------------------------------------------------------------------

"""Tests for the Hanchu component's control path: clamping, slot building and batched writes."""

import predbat  # noqa: F401  (import first - avoids circular import: config.py does `from predbat import THIS_VERSION`)
import asyncio
import threading
import time
from unittest.mock import patch
from hanchu_const import (
    HANCHU_KEY_CHARGE_END,
    HANCHU_KEY_CHARGE_POWER,
    HANCHU_KEY_CHARGE_SOC,
    HANCHU_KEY_CHARGE_START,
    HANCHU_KEY_DISCHARGE_END,
    HANCHU_KEY_DISCHARGE_POWER,
    HANCHU_KEY_DISCHARGE_SOC,
    HANCHU_KEY_DISCHARGE_START,
    HANCHU_KEY_GRID_CHARGE_SOC,
    HANCHU_KEY_WORK_MODE,
    HANCHU_SECONDS_PER_DAY,
    HANCHU_SLOT_DISABLED,
    HANCHU_WORK_MODE_FOR_SCHEDULE,
)
from tests.discovery_config_helpers import attach_coordinator, opt_in_only
from tests.test_hanchu_api import MENU_SAMPLE, MockHanchu, STATISTICS_SAMPLE, STATUS_SAMPLE, envelope, logged, patched_session
from tests.test_infra import run_async as run_async_local

SN = "HC240100001"


def ready(client=None, **kwargs):
    """Return a MockHanchu already past discovery, with a live token, ready to write."""
    client = client or MockHanchu(**kwargs)
    client._token = "tok"
    client._token_time = time.time()
    client.device_list = [SN]
    return client


def schedule(charge=None, export=None, reserve=10):
    """Build a schedule dict in the shape get_schedule_settings_ha() produces.

    Both rates default to 5000 W, as Predbat leaves them outside a freeze: a zero rate is how Predbat
    asks this inverter to hold (discharge 0) or to freeze export (charge 0), so a test sets one only
    when it means to.
    """
    base = {
        "reserve": reserve,
        "charge": {"enable": False, "soc": 0, "power": 5000, "start": "00:00:00", "end": "00:00:00"},
        "export": {"enable": False, "soc": 0, "power": 5000, "start": "00:00:00", "end": "00:00:00"},
    }
    if charge:
        base["charge"].update(charge)
    if export:
        base["export"].update(export)
    return base


def test_hanchu_charge_window_fills_slot_one():
    """A plain charge window lands in slot 1 with the target, the rate and the work mode."""
    failed = False
    client = ready()
    payload = client.build_write_payload(SN, schedule(charge={"enable": True, "soc": 90, "power": 3000, "start": "01:30:00", "end": "04:30:00"}))
    expected = {
        HANCHU_KEY_CHARGE_START.format(1): 5400,
        HANCHU_KEY_CHARGE_END.format(1): 16200,
        HANCHU_KEY_GRID_CHARGE_SOC: 90,
        HANCHU_KEY_CHARGE_POWER: 3000,
        HANCHU_KEY_WORK_MODE: HANCHU_WORK_MODE_FOR_SCHEDULE,
    }
    for key, value in expected.items():
        if payload.get(key) != value:
            print(f"ERROR: payload[{key}] = {payload.get(key)} != {value}")
            failed = True
    # The charge target is the grid-to-battery limit. CHG_BAT_SOC_LMT is the device's overall maximum
    # charge SoC, which would cap solar charging as well, so it is never written.
    if HANCHU_KEY_CHARGE_SOC in payload:
        print(f"ERROR: {HANCHU_KEY_CHARGE_SOC} = {payload[HANCHU_KEY_CHARGE_SOC]} was written; it is the user's overall cap")
        failed = True
    # The discharge floor carries the reserve, because no export window is running.
    if payload.get(HANCHU_KEY_DISCHARGE_SOC) != 10:
        print(f"ERROR: discharge floor {payload.get(HANCHU_KEY_DISCHARGE_SOC)} should be the reserve, 10")
        failed = True
    # Slots 2 and 3 are written as disabled: User-defined mode runs all three, so a slot left over
    # from the Hanchu app must not keep running against the plan.
    for index in (2, 3):
        for key in (HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END, HANCHU_KEY_DISCHARGE_START, HANCHU_KEY_DISCHARGE_END):
            if payload.get(key.format(index)) != HANCHU_SLOT_DISABLED:
                print(f"ERROR: {key.format(index)} = {payload.get(key.format(index))}, expected disabled")
                failed = True
    assert not failed, "test_hanchu_charge_window_fills_slot_one"


def test_hanchu_midnight_spanning_window_uses_slot_two():
    """Predbat spells 'until 02:00 tomorrow' as an end of 26:00; slot 2 carries the remainder."""
    failed = False
    client = ready()
    payload = client.build_write_payload(SN, schedule(charge={"enable": True, "soc": 80, "power": 2000, "start": "23:00:00", "end": "26:00:00"}))
    if payload.get(HANCHU_KEY_CHARGE_START.format(1)) != 82800 or payload.get(HANCHU_KEY_CHARGE_END.format(1)) != HANCHU_SECONDS_PER_DAY - 60:
        print(f"ERROR: slot 1 = {payload.get(HANCHU_KEY_CHARGE_START.format(1))}-{payload.get(HANCHU_KEY_CHARGE_END.format(1))}")
        failed = True
    if payload.get(HANCHU_KEY_CHARGE_START.format(2)) != HANCHU_SLOT_DISABLED or payload.get(HANCHU_KEY_CHARGE_END.format(2)) != 7200:
        print(f"ERROR: slot 2 = {payload.get(HANCHU_KEY_CHARGE_START.format(2))}-{payload.get(HANCHU_KEY_CHARGE_END.format(2))}")
        failed = True
    assert not failed, "test_hanchu_midnight_spanning_window_uses_slot_two"


def test_hanchu_soc_limits_are_clamped_and_explained_once():
    """The narrow SoC ranges are a real limitation, so the clamp is logged - but only once."""
    failed = False
    client = ready()
    # A 10% charge target is below the grid-charge limit's floor of 20, and a 70% export target is
    # above the discharge floor's ceiling of 45. Neither can be expressed on this hardware.
    client.set_mock_clock(13 * 60)
    plan = schedule(charge={"enable": True, "soc": 10, "power": 2000, "start": "01:00:00", "end": "04:00:00"}, export={"enable": True, "soc": 70, "power": 3000, "start": "12:00:00", "end": "16:00:00"})
    payload = client.build_write_payload(SN, plan)
    if payload.get(HANCHU_KEY_GRID_CHARGE_SOC) != 20:
        print(f"ERROR: charge target {payload.get(HANCHU_KEY_GRID_CHARGE_SOC)} should be clamped up to 20")
        failed = True
    if payload.get(HANCHU_KEY_DISCHARGE_SOC) != 45:
        print(f"ERROR: export target {payload.get(HANCHU_KEY_DISCHARGE_SOC)} should be clamped down to 45")
        failed = True
    if not logged(client, "only accepts 20-100"):
        print("ERROR: the charge target clamp was not explained")
        failed = True
    if not logged(client, "only accepts 5-45"):
        print("ERROR: the export target clamp was not explained")
        failed = True
    # Rebuilt on the next cycle with the same out-of-range plan: the clamp still applies, but the
    # explanation must not repeat, or hours of ordinary planning would bury every other log line.
    before = len(client.log_messages)
    payload = client.build_write_payload(SN, plan)
    new_clamp_lines = [message for message in client.log_messages[before:] if "only accepts" in message]
    if new_clamp_lines:
        print(f"ERROR: the clamp was re-explained on a later cycle: {new_clamp_lines}")
        failed = True
    if payload.get(HANCHU_KEY_GRID_CHARGE_SOC) != 20:
        print("ERROR: the clamp itself must keep applying even once it has been explained")
        failed = True
    assert not failed, "test_hanchu_soc_limits_are_clamped_and_explained_once"


def test_hanchu_freeze_sends_a_zero_rate_unclamped():
    """Zero is how Predbat expresses freeze, and it must survive the clamp as zero."""
    failed = False
    client = ready()
    payload = client.build_write_payload(SN, schedule(charge={"enable": True, "soc": 90, "power": 0, "start": "01:00:00", "end": "04:00:00"}))
    if payload.get(HANCHU_KEY_CHARGE_POWER) != 0:
        print(f"ERROR: freeze rate became {payload.get(HANCHU_KEY_CHARGE_POWER)}, not 0")
        failed = True
    if logged(client, "only accepts"):
        print("ERROR: a zero rate must not be reported as clamped")
        failed = True
    assert not failed, "test_hanchu_freeze_sends_a_zero_rate_unclamped"


def test_hanchu_discharge_floor_tracks_the_active_export_window():
    """The floor is device-wide, so it carries the export target only while that window is running."""
    failed = False
    client = ready()
    plan = schedule(export={"enable": True, "soc": 20, "power": 3000, "start": "12:00:00", "end": "16:00:00"}, reserve=8)

    # Inside the window: the floor is the export target.
    client.set_mock_clock(13 * 60)
    payload = client.build_write_payload(SN, plan)
    if payload.get(HANCHU_KEY_DISCHARGE_SOC) != 20:
        print(f"ERROR: inside the window the floor is {payload.get(HANCHU_KEY_DISCHARGE_SOC)}, should be the export target 20")
        failed = True

    # Outside it: the floor is the reserve, so the battery is not drained after the window ends.
    client.set_mock_clock(18 * 60)
    payload = client.build_write_payload(SN, plan)
    if payload.get(HANCHU_KEY_DISCHARGE_SOC) != 8:
        print(f"ERROR: outside the window the floor is {payload.get(HANCHU_KEY_DISCHARGE_SOC)}, should be the reserve 8")
        failed = True

    # A DISABLED export window never claims the floor, whatever the clock says.
    client.set_mock_clock(13 * 60)
    payload = client.build_write_payload(SN, schedule(export={"enable": False, "soc": 20, "start": "12:00:00", "end": "16:00:00"}, reserve=8))
    if payload.get(HANCHU_KEY_DISCHARGE_SOC) != 8:
        print(f"ERROR: a disabled window claimed the floor: {payload.get(HANCHU_KEY_DISCHARGE_SOC)}")
        failed = True
    assert not failed, "test_hanchu_discharge_floor_tracks_the_active_export_window"


def test_hanchu_every_unused_slot_is_disabled():
    """Predbat owns all six slots: a superseded window is retracted and unused slots are disabled.

    User-defined mode runs all three charge and all three discharge slots, and 00:00-00:00 is how a
    slot is switched off (confirmed on hardware, batpred#5305). A slot left over from the Hanchu app
    would otherwise keep running against the plan.
    """
    failed = False
    client = ready()
    first = client.build_write_payload(SN, schedule(charge={"enable": True, "soc": 90, "power": 2000, "start": "01:00:00", "end": "04:00:00"}))
    client.applied_payload[SN] = dict(first)

    # Predbat no longer wants a window: every slot, including the one we filled, is disabled.
    second = client.build_write_payload(SN, schedule())
    for index in (1, 2, 3):
        for key in (HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END, HANCHU_KEY_DISCHARGE_START, HANCHU_KEY_DISCHARGE_END):
            if second.get(key.format(index)) != HANCHU_SLOT_DISABLED:
                print(f"ERROR: {key.format(index)} = {second.get(key.format(index))}, expected disabled")
                failed = True
    # A cold start with no plan still disables every slot, so an app slot cannot run.
    cold = MockHanchu()
    empty = cold.build_write_payload(SN, schedule())
    slot_keys = sorted(key for key in empty if key.startswith(("TCT_", "TDT_")))
    if len(slot_keys) != 12 or any(empty[key] != HANCHU_SLOT_DISABLED for key in slot_keys):
        print(f"ERROR: a cold start should disable all twelve slot keys, got {slot_keys}")
        failed = True
    assert not failed, "test_hanchu_every_unused_slot_is_disabled"


def test_hanchu_concurrent_writes_are_serialised():
    """Two writes started together never overlap on the wire: the cloud refuses concurrent control
    calls with error 300004 (batpred#5305)."""
    failed = False
    client = ready()
    client.min_write_interval = 0
    in_flight = {"now": 0, "max": 0, "calls": 0}

    async def slow_post(endpoint_key, body=None, anonymous=False):
        in_flight["now"] += 1
        in_flight["calls"] += 1
        in_flight["max"] = max(in_flight["max"], in_flight["now"])
        await asyncio.sleep(0.05)
        in_flight["now"] -= 1
        return True, {}

    client._post = slow_post
    one = client.build_write_payload(SN, schedule(charge={"enable": True, "soc": 90, "power": 2000, "start": "01:00:00", "end": "04:00:00"}))
    two = client.build_write_payload(SN, schedule(export={"enable": True, "soc": 20, "power": 2000, "start": "17:00:00", "end": "19:00:00"}))

    async def both():
        return await asyncio.gather(client._write_payload(SN, one), client._write_payload(SN, two))

    results = run_async_local(both())
    if in_flight["max"] != 1:
        print(f"ERROR: {in_flight['max']} writes were in flight at once")
        failed = True
    if in_flight["calls"] != 2 or results != [True, True]:
        print(f"ERROR: expected two sequential accepted writes, got calls={in_flight['calls']} results={results}")
        failed = True
    assert not failed, "test_hanchu_concurrent_writes_are_serialised"


def test_hanchu_work_mode_is_asserted_only_with_a_window_and_only_when_enabled():
    """The work mode is the least well evidenced write, so it is never sent speculatively."""
    failed = False
    client = ready()
    # No window at all: the mode is the user's business.
    if HANCHU_KEY_WORK_MODE in client.build_write_payload(SN, schedule()):
        print("ERROR: the work mode was written with no window enabled")
        failed = True
    # An export-only window still needs the timed mode.
    payload = client.build_write_payload(SN, schedule(export={"enable": True, "soc": 20, "power": 3000, "start": "12:00:00", "end": "16:00:00"}))
    if payload.get(HANCHU_KEY_WORK_MODE) != HANCHU_WORK_MODE_FOR_SCHEDULE:
        print(f"ERROR: an export window did not assert the work mode: {payload.get(HANCHU_KEY_WORK_MODE)}")
        failed = True
    # The escape hatch: with work_mode_control off, the windows still go out and the mode never does.
    opted_out = ready(client=MockHanchu(work_mode_control=False))
    payload = opted_out.build_write_payload(SN, schedule(charge={"enable": True, "soc": 90, "power": 2000, "start": "01:00:00", "end": "04:00:00"}))
    if HANCHU_KEY_WORK_MODE in payload:
        print("ERROR: hanchu_work_mode_control: False still wrote the work mode")
        failed = True
    if payload.get(HANCHU_KEY_CHARGE_START.format(1)) != 3600:
        print("ERROR: opting out of work mode control must not stop the window being written")
        failed = True
    assert not failed, "test_hanchu_work_mode_is_asserted_only_with_a_window_and_only_when_enabled"


def test_hanchu_write_is_one_call_carrying_every_setting():
    """The whole control state goes out in ONE iotSet - the batching the API needs."""
    failed = False
    client = ready()
    client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 90, "power": 3000, "start": "01:00:00", "end": "04:00:00"})
    with patched_session([(200, envelope(data={}))]) as session_cls:
        ok = run_async_local(client.apply_schedule(SN))
    if not ok:
        print("ERROR: the write reported failure")
        failed = True
    if session_cls.return_value.post.call_count != 1:
        print(f"ERROR: the write took {session_cls.return_value.post.call_count} calls, must be exactly 1")
        failed = True
    body = session_cls.return_value.post.call_args.kwargs["json"]
    if body.get("sn") != SN or body.get("devType") != "2":
        print(f"ERROR: iotSet body {body}")
        failed = True
    value = body.get("value") or {}
    for key in (HANCHU_KEY_CHARGE_POWER, HANCHU_KEY_DISCHARGE_POWER, HANCHU_KEY_GRID_CHARGE_SOC, HANCHU_KEY_DISCHARGE_SOC, HANCHU_KEY_CHARGE_START.format(1), HANCHU_KEY_WORK_MODE):
        if key not in value:
            print(f"ERROR: the batched value dict is missing {key}")
            failed = True
    if client.applied_payload.get(SN) != value:
        print("ERROR: an accepted payload was not cached as applied")
        failed = True
    assert not failed, "test_hanchu_write_is_one_call_carrying_every_setting"


def test_hanchu_unchanged_payload_sends_nothing():
    """Predbat presses the write button every cycle, so change detection is what stops a write storm."""
    failed = False
    client = ready()
    client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 90, "power": 3000, "start": "01:00:00", "end": "04:00:00"})
    with patched_session([(200, envelope(data={}))]) as session_cls:
        run_async_local(client.apply_schedule(SN))
        first_calls = session_cls.return_value.post.call_count
    with patched_session([(200, envelope(data={}))]) as session_cls:
        ok = run_async_local(client.apply_schedule(SN))
        second_calls = session_cls.return_value.post.call_count
    if first_calls != 1:
        print(f"ERROR: the first write took {first_calls} calls")
        failed = True
    if second_calls != 0:
        print(f"ERROR: an unchanged payload sent {second_calls} call(s)")
        failed = True
    if not ok:
        print("ERROR: 'already matches' must report True - the device does match the plan")
        failed = True
    # Said on every tick, so it is only said while the API trace is on (batpred#5672).
    if logged(client, "unchanged"):
        print("ERROR: the skipped write was logged with the API trace off")
        failed = True
    client.api_debug = True
    run_async_local(client.apply_schedule(SN))
    if not logged(client, "Debug: Hanchu {} settings unchanged".format(SN)):
        print("ERROR: with the API trace on, the skipped write should be explained at debug level")
        failed = True
    assert not failed, "test_hanchu_unchanged_payload_sends_nothing"


def test_hanchu_write_button_does_not_force():
    """The button is Predbat's ordinary per-cycle apply, so forcing it would write every cycle."""
    failed = False
    client = ready()
    client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 90, "power": 3000, "start": "01:00:00", "end": "04:00:00"})
    entity = client._control_name("switch", SN, "battery_schedule_charge_write")
    with patched_session([(200, envelope(data={}))]) as session_cls:
        run_async_local(client.switch_event(entity, "turn_on"))
        first_calls = session_cls.return_value.post.call_count
    with patched_session([(200, envelope(data={}))]) as session_cls:
        run_async_local(client.switch_event(entity, "turn_on"))
        second_calls = session_cls.return_value.post.call_count
    if first_calls != 1 or second_calls != 0:
        print(f"ERROR: repeated button presses produced {first_calls} then {second_calls} writes; the second must be 0")
        failed = True
    # The press is what marks the device as Predbat-driven, so the reconcile loop may act from here.
    if SN not in client.control_active:
        print("ERROR: the button press did not mark the device as actively controlled")
        failed = True
    assert not failed, "test_hanchu_write_button_does_not_force"


def test_hanchu_read_only_blocks_the_reconcile_write():
    """The payload is time-aware, so a window transition would write in read-only mode without this."""
    failed = False
    client = ready()
    client.control_active.add(SN)
    client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 90, "power": 3000, "start": "01:00:00", "end": "04:00:00"})
    client.state["switch.predbat_set_read_only"] = "on"
    with patched_session([(200, envelope(data={}))]) as session_cls:
        run_async_local(client._reconcile_control(SN))
    if session_cls.return_value.post.call_count:
        print(f"ERROR: {session_cls.return_value.post.call_count} write(s) went out in read-only mode")
        failed = True
    # And with read-only off it does write, so the test above is not passing for the wrong reason.
    client.state["switch.predbat_set_read_only"] = "off"
    with patched_session([(200, envelope(data={}))]) as session_cls:
        run_async_local(client._reconcile_control(SN))
    if session_cls.return_value.post.call_count != 1:
        print(f"ERROR: with read-only off the reconcile should write once, got {session_cls.return_value.post.call_count}")
        failed = True
    assert not failed, "test_hanchu_read_only_blocks_the_reconcile_write"


def test_hanchu_reconcile_ignores_a_device_predbat_does_not_drive():
    """A startup cycle must never clobber an inverter's slots before there is a plan to apply."""
    failed = False
    client = ready()
    client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 90, "power": 3000, "start": "01:00:00", "end": "04:00:00"})
    with patched_session([(200, envelope(data={}))]) as session_cls:
        run_async_local(client._reconcile_control(SN))
    if session_cls.return_value.post.call_count:
        print(f"ERROR: {session_cls.return_value.post.call_count} write(s) went to a device whose write button has never been pressed")
        failed = True
    assert not failed, "test_hanchu_reconcile_ignores_a_device_predbat_does_not_drive"


def test_hanchu_control_disabled_writes_nothing():
    """hanchu_control_enable: False is monitoring only."""
    failed = False
    client = ready(client=MockHanchu(control_enable=False))
    client.control_active.add(SN)
    client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 90, "power": 3000, "start": "01:00:00", "end": "04:00:00"})
    with patched_session([(200, envelope(data={}))]) as session_cls:
        ok = run_async_local(client.apply_schedule(SN))
    if ok or session_cls.return_value.post.call_count:
        print(f"ERROR: control disabled still wrote: ok={ok} calls={session_cls.return_value.post.call_count}")
        failed = True
    assert not failed, "test_hanchu_control_disabled_writes_nothing"


def test_hanchu_pacing_holds_a_change_rather_than_dropping_it():
    """A held change is retried on the next eligible cycle, so the applied cache must not advance."""
    failed = False
    client = ready(client=MockHanchu(min_write_interval=300))
    client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 90, "power": 3000, "start": "01:00:00", "end": "04:00:00"})
    with patched_session([(200, envelope(data={}))]):
        run_async_local(client.apply_schedule(SN))
    applied_after_first = dict(client.applied_payload.get(SN) or {})

    # A new plan moments later is inside the pacing window.
    client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 80, "power": 2000, "start": "02:00:00", "end": "05:00:00"})
    with patched_session([(200, envelope(data={}))]) as session_cls:
        ok = run_async_local(client.apply_schedule(SN))
    if ok:
        print("ERROR: a held change must not report the device as matching the plan")
        failed = True
    if session_cls.return_value.post.call_count:
        print(f"ERROR: {session_cls.return_value.post.call_count} write(s) escaped the pacing interval")
        failed = True
    if client.applied_payload.get(SN) != applied_after_first:
        print("ERROR: the applied cache advanced for a change that was never sent, so it would never be retried")
        failed = True
    if not logged(client, "hanchu_min_write_interval"):
        print("ERROR: the held change was not explained, and the config key was not named")
        failed = True

    # Once the interval has elapsed the held change goes out.
    client.last_write_time[SN] = time.time() - 301
    with patched_session([(200, envelope(data={}))]) as session_cls:
        ok = run_async_local(client.apply_schedule(SN))
    if not ok or session_cls.return_value.post.call_count != 1:
        print(f"ERROR: the held change was not retried: ok={ok} calls={session_cls.return_value.post.call_count}")
        failed = True
    assert not failed, "test_hanchu_pacing_holds_a_change_rather_than_dropping_it"


def test_hanchu_rejected_write_is_retried_once_then_paced():
    """A rejected batch strands every setting in it, so one retry - then pacing, not hammering."""
    failed = False
    client = ready()
    client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 90, "power": 3000, "start": "01:00:00", "end": "04:00:00"})
    responses = [(200, envelope(success=False, code=100, msg="device busy")), (200, envelope(success=False, code=100, msg="device busy"))]
    with patched_session(responses) as session_cls:
        ok = run_async_local(client.apply_schedule(SN))
    if ok:
        print("ERROR: a rejected write must not report success")
        failed = True
    if session_cls.return_value.post.call_count != 2:
        print(f"ERROR: expected the original write plus one retry, got {session_cls.return_value.post.call_count}")
        failed = True
    if client.applied_payload.get(SN):
        print("ERROR: a rejected payload must not be cached as applied, or it would never be resent")
        failed = True
    # The attempt is still stamped, so the reconcile loop cannot re-post it on every tick forever.
    if SN not in client.last_write_time:
        print("ERROR: a failed write did not stamp the pacing timestamp, so a retry storm is possible")
        failed = True
    assert not failed, "test_hanchu_rejected_write_is_retried_once_then_paced"


def test_hanchu_partial_accept_is_not_treated_as_applied():
    """A per-key rejection map means the write only half landed, so it must be rebuilt and resent."""
    failed = False
    client = ready()
    client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 90, "power": 3000, "start": "01:00:00", "end": "04:00:00"})
    ack = {"responseSemMap": {HANCHU_KEY_CHARGE_POWER: "1", HANCHU_KEY_CHARGE_SOC: "0"}}
    with patched_session([(200, envelope(data=ack))]):
        ok = run_async_local(client.apply_schedule(SN))
    if ok:
        print("ERROR: a partial accept must not report success")
        failed = True
    if client.applied_payload.get(SN):
        print("ERROR: a partially accepted payload must not be cached as applied")
        failed = True
    if not logged(client, HANCHU_KEY_CHARGE_SOC):
        print("ERROR: the refused key was not named in the log")
        failed = True
    # The map is single-source evidence, so its ABSENCE must never be read as a failure.
    client.applied_payload.pop(SN, None)
    with patched_session([(200, envelope(data={}))]):
        ok = run_async_local(client.apply_schedule(SN))
    if not ok:
        print("ERROR: a response with no acknowledgement map must count as accepted")
        failed = True
    assert not failed, "test_hanchu_partial_accept_is_not_treated_as_applied"


def test_hanchu_rejected_keys_reads_only_a_present_map():
    """rejected_keys is tolerant of every shape a response could take."""
    failed = False
    client = MockHanchu()
    cases = [
        (None, []),
        ({}, []),
        ({"responseSemMap": None}, []),
        ({"responseSemMap": {}}, []),
        ({"responseSemMap": {"A": "1", "B": "1"}}, []),
        ({"responseSemMap": {"A": "1", "B": "0"}}, ["B"]),
        ({"responseSemMap": {"B": 2, "A": "no"}}, ["A", "B"]),
    ]
    for data, expect in cases:
        got = client.rejected_keys(data)
        if got != expect:
            print(f"ERROR: rejected_keys({data!r}) = {got} != {expect}")
            failed = True
    assert not failed, "test_hanchu_rejected_keys_reads_only_a_present_map"


def test_hanchu_entity_routing_does_not_confuse_prefixed_serials():
    """An entity for HC701 must never route to HC70 - that would write to the wrong inverter."""
    failed = False
    client = MockHanchu()
    client.device_list = ["HC70", "HC701"]
    for serial in ("HC70", "HC701"):
        entity = client._control_name("number", serial, "battery_schedule_reserve")
        got = client._sn_from_entity(entity)
        if got != serial:
            print(f"ERROR: {entity} routed to {got}, not {serial}")
            failed = True
    if client._sn_from_entity("number.predbat_hanchu_unknown_battery_schedule_reserve") is not None:
        print("ERROR: an unknown serial should not resolve")
        failed = True
    assert not failed, "test_hanchu_entity_routing_does_not_confuse_prefixed_serials"


def test_hanchu_control_events_update_the_local_schedule():
    """Each control entity change lands on the right schedule field, with junk tolerated."""
    failed = False
    client = ready()
    updates = [
        ("number", "battery_schedule_reserve", 12, lambda s: s["reserve"] == 12),
        ("select", "battery_schedule_charge_start_time", "01:30:00", lambda s: s["charge"]["start"] == "01:30:00"),
        ("select", "battery_schedule_charge_end_time", "04:30:00", lambda s: s["charge"]["end"] == "04:30:00"),
        ("number", "battery_schedule_charge_soc", 95, lambda s: s["charge"]["soc"] == 95),
        ("number", "battery_schedule_charge_power", 2600, lambda s: s["charge"]["power"] == 2600),
        ("switch", "battery_schedule_charge_enable", "turn_on", lambda s: s["charge"]["enable"] is True),
        ("switch", "battery_schedule_export_enable", "turn_on", lambda s: s["export"]["enable"] is True),
        ("number", "battery_schedule_export_soc", 20, lambda s: s["export"]["soc"] == 20),
    ]
    for domain, leaf, value, check in updates:
        entity = client._control_name(domain, SN, leaf)
        if domain == "switch":
            run_async_local(client.switch_event(entity, value))
        elif domain == "select":
            run_async_local(client.select_event(entity, value))
        else:
            run_async_local(client.number_event(entity, value))
        if not check(client.local_schedule[SN]):
            print(f"ERROR: {leaf} = {value} did not reach the schedule: {client.local_schedule[SN]}")
            failed = True
    # A toggle flips whatever is held, and junk leaves the value alone rather than raising.
    entity = client._control_name("switch", SN, "battery_schedule_charge_enable")
    run_async_local(client.switch_event(entity, "toggle"))
    if client.local_schedule[SN]["charge"]["enable"] is not False:
        print("ERROR: toggle did not flip the enable switch")
        failed = True
    entity = client._control_name("number", SN, "battery_schedule_charge_soc")
    run_async_local(client.number_event(entity, "unavailable"))
    if client.local_schedule[SN]["charge"]["soc"] != 0:
        print(f"ERROR: an unavailable number should fall back to 0, got {client.local_schedule[SN]['charge']['soc']}")
        failed = True
    assert not failed, "test_hanchu_control_events_update_the_local_schedule"


def test_hanchu_schedule_read_back_survives_unavailable_entities():
    """Right after a Home Assistant restart the entities can read 'unknown' - that must not raise."""
    failed = False
    client = ready()
    for leaf in ("battery_schedule_charge_soc", "battery_schedule_charge_power", "battery_schedule_reserve"):
        client.state[client._control_name("number", SN, leaf)] = "unavailable"
    got = run_async_local(client.get_schedule_settings_ha(SN))
    if got["reserve"] != 0 or got["charge"]["soc"] != 0 or got["charge"]["power"] != 0:
        print(f"ERROR: unavailable entities did not fall back to 0: {got}")
        failed = True
    # A genuinely cold start lands on exactly the empty-schedule shape, so nothing is overwritten.
    cold = ready()
    if run_async_local(cold.get_schedule_settings_ha(SN)) != cold._empty_schedule():
        print("ERROR: a cold read should equal _empty_schedule()")
        failed = True
    assert not failed, "test_hanchu_schedule_read_back_survives_unavailable_entities"


def test_hanchu_collapsed_window_is_disabled_not_wrapped():
    """An inverted or zero-length window is written as disabled, and the decision is logged."""
    failed = False
    client = ready()
    payload = client.build_write_payload(SN, schedule(charge={"enable": True, "soc": 90, "power": 2000, "start": "05:00:00", "end": "04:00:00"}))
    # Slot 1 is absent (never written before, nothing to put in it) rather than wrapped around.
    if payload.get(HANCHU_KEY_CHARGE_START.format(1), HANCHU_SLOT_DISABLED) != HANCHU_SLOT_DISABLED:
        print(f"ERROR: an inverted window was written as {payload.get(HANCHU_KEY_CHARGE_START.format(1))}")
        failed = True
    if not logged(client, "no usable time"):
        print("ERROR: the collapsed window was not explained")
        failed = True
    assert not failed, "test_hanchu_collapsed_window_is_disabled_not_wrapped"


def test_hanchu_restore_state_rebuilds_the_range_tuples():
    """Ranges round-trip through JSON as lists, so restore must hand clamp_range tuples again."""
    failed = False
    client = MockHanchu()
    cached = {
        "static": {"device_list": [SN], "device_detail": {SN: {"capacity_kwh": 10.24}}},
        "config": {"device_ranges": {SN: [[HANCHU_KEY_CHARGE_POWER, [0, 7000]]]}, "device_settings": {SN: {"WORK_MODE_CMB": "3"}}},
        "control": {"local_schedule": {SN: schedule()}, "applied_payload": {SN: {HANCHU_KEY_CHARGE_POWER: 2000}}, "control_active": [SN], "last_write_time": {SN: 1234.0}},
    }

    async def load_cache(name):
        """Stand in for the Storage component."""
        return cached.get(name, {})

    client.load_cache = load_cache
    run_async_local(client.restore_state())
    if client.device_list != [SN]:
        print(f"ERROR: device list not restored: {client.device_list}")
        failed = True
    if client.device_ranges.get(SN, {}).get(HANCHU_KEY_CHARGE_POWER) != (0, 7000):
        print(f"ERROR: range not rebuilt as a tuple: {client.device_ranges}")
        failed = True
    if client.battery_rate_max(SN) != 7000.0:
        print(f"ERROR: the restored range did not reach battery_rate_max: {client.battery_rate_max(SN)}")
        failed = True
    if client.control_active != {SN} or client.last_write_time.get(SN) != 1234.0:
        print(f"ERROR: control state not restored: {client.control_active} {client.last_write_time}")
        failed = True
    if not client._cache_restored:
        print("ERROR: a clean restore should set the guard so it is not repeated")
        failed = True
    # The restored applied payload is what makes the "only zero our own slots" rule survive a
    # restart, and what stops a restart re-sending a payload the device already holds.
    if client.applied_payload.get(SN) != {HANCHU_KEY_CHARGE_POWER: 2000}:
        print(f"ERROR: applied payload not restored: {client.applied_payload}")
        failed = True
    assert not failed, "test_hanchu_restore_state_rebuilds_the_range_tuples"


def test_hanchu_empty_payload_sends_nothing():
    """An empty batch is a no-op, not a request carrying an empty value dict."""
    failed = False
    client = ready()
    with patched_session([(200, envelope(data={}))]) as session_cls:
        ok = run_async_local(client._write_payload(SN, {}))
    if not ok or session_cls.return_value.post.call_count:
        print(f"ERROR: an empty payload produced ok={ok} calls={session_cls.return_value.post.call_count}")
        failed = True
    assert not failed, "test_hanchu_empty_payload_sends_nothing"


def test_hanchu_mid_window_end_changes_are_sent():
    """Predbat moves a running window's end time; each change must reach the inverter.

    On hardware (batpred#5305) rewriting a slot mid-window works, and 00:00-00:00 stops a running
    window at once. A shorten that were deduplicated away would run the battery past the plan.
    """
    failed = False
    client = ready()
    client.set_mock_clock(13 * 60)
    start = 12 * 3600

    def write(end, enable=True):
        client.local_schedule[SN] = schedule(export={"enable": enable, "soc": 20, "power": 3000, "start": "12:00:00", "end": end})
        with patched_session([(200, envelope(data={}))]) as session_cls:
            ok = run_async_local(client.apply_schedule(SN))
        body = session_cls.return_value.post.call_args
        sent = (body.kwargs.get("json") or {}).get("value", {}) if body else {}
        return ok, session_cls.return_value.post.call_count, sent

    for label, end, expected in (
        ("initial", "16:00:00", (start, 16 * 3600)),
        ("shortened", "14:00:00", (start, 14 * 3600)),
        ("lengthened", "17:00:00", (start, 17 * 3600)),
        ("ended now", "13:00:00", (start, 13 * 3600)),
    ):
        ok, calls, sent = write(end)
        got = (sent.get(HANCHU_KEY_DISCHARGE_START.format(1)), sent.get(HANCHU_KEY_DISCHARGE_END.format(1)))
        if not ok or calls != 1 or got != expected:
            print(f"ERROR: {label}: ok={ok} calls={calls} slot 1 = {got}, expected {expected}")
            failed = True

    # Cancelling the running window disables its slot outright.
    ok, calls, sent = write("17:00:00", enable=False)
    got = (sent.get(HANCHU_KEY_DISCHARGE_START.format(1)), sent.get(HANCHU_KEY_DISCHARGE_END.format(1)))
    if not ok or calls != 1 or got != (HANCHU_SLOT_DISABLED, HANCHU_SLOT_DISABLED):
        print(f"ERROR: cancelled window: ok={ok} calls={calls} slot 1 = {got}")
        failed = True
    assert not failed, "test_hanchu_mid_window_end_changes_are_sent"


def test_hanchu_persistent_write_failure_notifies_once():
    """Three rejected writes in a row notify the user once; an accepted write clears the streak."""
    failed = False
    client = ready()
    client.write_retry_delay = 0
    client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 90, "power": 3000, "start": "01:00:00", "end": "04:00:00"})
    busy = (200, envelope(success=False, code=300004, msg="device busy"))
    for attempt in range(1, 5):
        with patched_session([busy, busy]):
            run_async_local(client.apply_schedule(SN))
        notified = client.base.call_notify.call_count
        expected = 0 if attempt < 3 else 1
        if notified != expected:
            print(f"ERROR: after {attempt} failures, {notified} notification(s), expected {expected}")
            failed = True
    if client.base.had_errors is not True:
        print("ERROR: a persistent write failure did not flag a non-fatal error")
        failed = True

    with patched_session([(200, envelope(data={}))]):
        ok = run_async_local(client.apply_schedule(SN))
    if not ok or client.write_failures.get(SN) or SN in client.write_failure_notified:
        print(f"ERROR: an accepted write did not clear the failure streak: {client.write_failures}")
        failed = True
    if not logged(client, "accepted again"):
        print("ERROR: recovery after a notified failure was not logged")
        failed = True
    assert not failed, "test_hanchu_persistent_write_failure_notifies_once"


def test_hanchu_failed_write_is_retried_before_the_pacing_interval():
    """A failed write is retried on the next cycle, not held for the full pacing interval.

    A rejected shorten leaves the inverter running past the plan, so waiting the full interval
    costs real energy. A write that SUCCEEDED is still paced normally.
    """
    failed = False
    client = ready(client=MockHanchu(min_write_interval=300))
    client.write_retry_delay = 0
    client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 90, "power": 3000, "start": "01:00:00", "end": "04:00:00"})
    busy = (200, envelope(success=False, code=300004, msg="device busy"))
    with patched_session([busy, busy]):
        run_async_local(client.apply_schedule(SN))
    # One cycle later: well inside 300s, but past the failed-write interval.
    client.last_write_time[SN] = time.time() - 31
    with patched_session([(200, envelope(data={}))]) as session_cls:
        ok = run_async_local(client.apply_schedule(SN))
    if not ok or session_cls.return_value.post.call_count != 1:
        print(f"ERROR: a failed write was held by pacing: ok={ok} calls={session_cls.return_value.post.call_count}")
        failed = True

    # After that success, an ordinary change is paced for the full interval again.
    client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 80, "power": 3000, "start": "01:00:00", "end": "04:00:00"})
    client.last_write_time[SN] = time.time() - 31
    with patched_session([(200, envelope(data={}))]) as session_cls:
        ok = run_async_local(client.apply_schedule(SN))
    if ok or session_cls.return_value.post.call_count:
        print(f"ERROR: a normal change escaped the 300s pacing: ok={ok} calls={session_cls.return_value.post.call_count}")
        failed = True
    assert not failed, "test_hanchu_failed_write_is_retried_before_the_pacing_interval"


def test_hanchu_overlapping_windows_keep_only_one():
    """The vendor card refuses overlapping charge and discharge slots, so the payload never carries them.

    The window running now is kept; if neither is running, the one that starts first. Windows that only
    touch at an edge do not overlap.
    """
    failed = False

    def slots(payload, start_key, end_key):
        """Return the enabled (start, end) pairs of one direction's slots."""
        pairs = [(payload.get(start_key.format(i)), payload.get(end_key.format(i))) for i in (1, 2, 3)]
        return [pair for pair in pairs if pair != (HANCHU_SLOT_DISABLED, HANCHU_SLOT_DISABLED)]

    client = ready()
    client.set_mock_clock(13 * 60 + 30)
    running = schedule(charge={"enable": True, "soc": 90, "power": 2000, "start": "13:00:00", "end": "15:00:00"}, export={"enable": True, "soc": 20, "power": 3000, "start": "14:00:00", "end": "16:00:00"})
    payload = client.build_write_payload(SN, running)
    if slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END) != [(46800, 54000)] or slots(payload, HANCHU_KEY_DISCHARGE_START, HANCHU_KEY_DISCHARGE_END):
        print(f"ERROR: the running charge window should be kept and the export dropped: {payload}")
        failed = True
    if not logged(client, "overlap"):
        print("ERROR: dropping a window should be logged")
        failed = True

    client = ready()
    client.set_mock_clock(10 * 60)
    future = schedule(charge={"enable": True, "soc": 90, "power": 2000, "start": "12:00:00", "end": "14:00:00"}, export={"enable": True, "soc": 20, "power": 3000, "start": "13:00:00", "end": "15:00:00"})
    payload = client.build_write_payload(SN, future)
    if not slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END) or slots(payload, HANCHU_KEY_DISCHARGE_START, HANCHU_KEY_DISCHARGE_END):
        print(f"ERROR: neither running, so the earlier charge window should be kept: {payload}")
        failed = True

    client = ready()
    client.set_mock_clock(10 * 60)
    adjacent = schedule(charge={"enable": True, "soc": 90, "power": 2000, "start": "12:00:00", "end": "13:00:00"}, export={"enable": True, "soc": 20, "power": 3000, "start": "13:00:00", "end": "14:00:00"})
    payload = client.build_write_payload(SN, adjacent)
    if not slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END) or not slots(payload, HANCHU_KEY_DISCHARGE_START, HANCHU_KEY_DISCHARGE_END):
        print(f"ERROR: windows that only touch should both be kept: {payload}")
        failed = True
    assert not failed, "test_hanchu_overlapping_windows_keep_only_one"


def enabled_slots(payload, start_key, end_key):
    """Return {slot index: (start, end)} for one direction's enabled slots."""
    slots = {}
    for index in range(1, 4):
        pair = (payload.get(start_key.format(index)), payload.get(end_key.format(index)))
        if pair != (HANCHU_SLOT_DISABLED, HANCHU_SLOT_DISABLED):
            slots[index] = pair
    return slots


def test_hanchu_hold_opens_a_charge_slot_at_zero_power():
    """A hold (discharge rate 0, no export running) is written as a charge slot covering now with no charge power.

    Hardware (batpred#5305): on a HESS-HY-S-6.0K a zero discharge rate alone did not stop the battery
    feeding the house, but an open charge slot at zero charge power held it at 0 W. The slot runs from
    the current half hour to an hour on, so it changes - and is written - only every 30 minutes, and if
    Predbat stops renewing it the inverter is back in self-use within the hour.
    """
    failed = False
    client = ready()
    client.device_values[SN] = {"soc": 20.0}
    client.set_mock_clock(19 * 60 + 47)
    payload = client.build_write_payload(SN, schedule(export={"power": 0}, reserve=21))
    if enabled_slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END) != {3: (19 * 3600 + 1800, 20 * 3600 + 1800)}:
        print(f"ERROR: the hold should be a charge slot 19:30-20:30 in slot 3: {enabled_slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END)}")
        failed = True
    if payload.get(HANCHU_KEY_CHARGE_POWER) != 0 or payload.get(HANCHU_KEY_DISCHARGE_POWER) != 0:
        print(f"ERROR: the hold should write zero charge and discharge power: {payload.get(HANCHU_KEY_CHARGE_POWER)} / {payload.get(HANCHU_KEY_DISCHARGE_POWER)}")
        failed = True
    if payload.get(HANCHU_KEY_WORK_MODE) != HANCHU_WORK_MODE_FOR_SCHEDULE:
        print("ERROR: the hold slot only runs in User-defined, so the work mode must be written")
        failed = True
    # The reserve is never written above the SoC: the slot holds the battery, and a reserve above the SoC
    # could make the inverter charge from the grid to reach it.
    if payload.get(HANCHU_KEY_DISCHARGE_SOC) != 20:
        print(f"ERROR: reserve {payload.get(HANCHU_KEY_DISCHARGE_SOC)} should be capped at the 20% SoC")
        failed = True
    # Near midnight the slot stops at 23:59 rather than wrapping.
    client.set_mock_clock(23 * 60 + 50)
    payload = client.build_write_payload(SN, schedule(export={"power": 0}, reserve=21))
    if enabled_slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END) != {3: (23 * 3600 + 1800, HANCHU_SECONDS_PER_DAY - 60)}:
        print(f"ERROR: the late hold slot should be 23:30-23:59: {enabled_slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END)}")
        failed = True
    # A charge window Predbat has planned for later keeps slot 1.
    client.set_mock_clock(19 * 60)
    payload = client.build_write_payload(SN, schedule(charge={"enable": True, "soc": 90, "power": 3000, "start": "23:30:00", "end": "23:59:00"}, export={"power": 0}))
    slots = enabled_slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END)
    if slots.get(1) != (23 * 3600 + 1800, 23 * 3600 + 59 * 60) or 3 not in slots:
        print(f"ERROR: Predbat's later window should stay in slot 1 beside the hold in slot 3: {slots}")
        failed = True
    assert not failed, "test_hanchu_hold_opens_a_charge_slot_at_zero_power"


def test_hanchu_hold_inside_a_charge_window_stops_charging_only_at_the_target():
    """Inside Predbat's charge window a zero discharge rate is a hold once the SoC has reached the target, and charging below it."""
    failed = False
    client = ready()
    client.set_mock_clock(19 * 60 + 30)
    window = {"enable": True, "soc": 50, "power": 3000, "start": "19:00:00", "end": "21:00:00"}
    client.device_values[SN] = {"soc": 60.0}
    payload = client.build_write_payload(SN, schedule(charge=window, export={"power": 0}))
    if payload.get(HANCHU_KEY_CHARGE_POWER) != 0 or enabled_slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END) != {1: (19 * 3600, 21 * 3600)}:
        print(f"ERROR: at 60% with a 50% target the window should hold at zero charge power: {payload}")
        failed = True
    client.device_values[SN] = {"soc": 40.0}
    payload = client.build_write_payload(SN, schedule(charge=window, export={"power": 0}))
    if payload.get(HANCHU_KEY_CHARGE_POWER) != 3000:
        print(f"ERROR: at 40% with a 50% target the window is charging, so the rate stays 3000: {payload.get(HANCHU_KEY_CHARGE_POWER)}")
        failed = True
    assert not failed, "test_hanchu_hold_inside_a_charge_window_stops_charging_only_at_the_target"


def test_hanchu_hold_charging_above_the_target_leaves_the_slot_out():
    """A charge window whose target is more than 1% below the SoC, with discharge allowed, writes no charge slot (batpred#5955).

    Predbat's Hold charging keeps the window armed and leaves the discharge rate set, because the plan has
    the battery cover the house until it is within 1% of the target (prediction.py). HARDWARE (batpred#5955):
    this firmware will not discharge at all inside an armed charge slot, even above DTU_AC_CHG_SOC_LMT, so the
    battery sat at 84% against a 68% target. Leaving the slot out lets it run the house down; once it is within
    1% the slot goes back in and holds there, with the plan's target still in the grid-charge limit.
    """
    failed = False
    client = ready()
    client.set_mock_clock(12 * 60 + 35)
    window = {"enable": True, "soc": 68, "power": 3000, "start": "12:30:00", "end": "14:00:00"}

    # 84% against 68%: no charge slot, the discharge rate untouched and the plan's target still written.
    client.device_values[SN] = {"soc": 84.0}
    payload = client.build_write_payload(SN, schedule(charge=window))
    if enabled_slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END):
        print(f"ERROR: at 84% with a 68% target no charge slot should be written: {enabled_slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END)}")
        failed = True
    if payload.get(HANCHU_KEY_DISCHARGE_POWER) != 5000:
        print(f"ERROR: the battery should be free to discharge at the plan's 5000 W: {payload.get(HANCHU_KEY_DISCHARGE_POWER)}")
        failed = True
    if payload.get(HANCHU_KEY_GRID_CHARGE_SOC) != 68:
        print(f"ERROR: the plan's 68% target should stay in the grid-charge limit for when the slot returns: {payload.get(HANCHU_KEY_GRID_CHARGE_SOC)}")
        failed = True

    # Within 1% of the target the slot is back and holds, as before.
    for soc in (69.0, 68.0):
        client.device_values[SN] = {"soc": soc}
        payload = client.build_write_payload(SN, schedule(charge=window))
        if enabled_slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END) != {1: (12 * 3600 + 1800, 14 * 3600)}:
            print(f"ERROR: at {soc}% the window should be armed to hold at the target: {enabled_slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END)}")
            failed = True

    # A zero discharge rate is Predbat asking for a hold - set_discharge_during_charge off, or a car or iBoost
    # hold - so the slot stays and holds at the current SoC exactly as before.
    client.device_values[SN] = {"soc": 84.0}
    payload = client.build_write_payload(SN, schedule(charge=window, export={"power": 0}))
    if enabled_slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END) != {1: (12 * 3600 + 1800, 14 * 3600)} or payload.get(HANCHU_KEY_CHARGE_POWER) != 0:
        print(f"ERROR: a zero discharge rate is a hold, so the window should stay armed at zero charge power: {payload}")
        failed = True

    # A target below the 20% the device accepts is judged against the 20% actually written, so the slot
    # returns at 21% and holds there rather than coming back at 11% and charging from the grid to 20%.
    low = dict(window, soc=10)
    for soc, armed in ((22.0, False), (21.0, True)):
        client.device_values[SN] = {"soc": soc}
        payload = client.build_write_payload(SN, schedule(charge=low))
        if bool(enabled_slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END)) != armed:
            print(f"ERROR: with a 10% target (written as 20%) at {soc}% the window should be {'armed' if armed else 'left out'}: {payload}")
            failed = True

    # Before the window starts nothing changes: the slot is written for later.
    client.set_mock_clock(11 * 60)
    client.device_values[SN] = {"soc": 84.0}
    payload = client.build_write_payload(SN, schedule(charge=window))
    if enabled_slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END) != {1: (12 * 3600 + 1800, 14 * 3600)}:
        print(f"ERROR: a window that has not started yet should still be written: {enabled_slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END)}")
        failed = True

    # With no SoC reading yet nothing can be judged, so the window is written as planned.
    client.set_mock_clock(12 * 60 + 35)
    client.device_values[SN] = {}
    payload = client.build_write_payload(SN, schedule(charge=window))
    if enabled_slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END) != {1: (12 * 3600 + 1800, 14 * 3600)}:
        print(f"ERROR: with no SoC the window should be written as planned: {enabled_slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END)}")
        failed = True
    assert not failed, "test_hanchu_hold_charging_above_the_target_leaves_the_slot_out"


def test_hanchu_freeze_export_passes_the_zero_charge_rate_through_without_a_slot():
    """A zero charge rate with no window running adds no slot: the battery must stay free to cover the house.

    Predbat no longer plans Freeze Export here (support_discharge_freeze is False - hardware, batpred#5665:
    CHG_PWR_LMT only limits grid charging, so solar fills the battery regardless), but a zero charge rate
    set by hand still arrives. Hardware (batpred#5305): a discharge slot at zero power stopped the battery
    covering the house, so the rate is passed through to self-use rather than turned into a slot.
    """
    failed = False
    client = ready()
    client.device_values[SN] = {"soc": 60.0}
    client.set_mock_clock(12 * 60 + 10)
    payload = client.build_write_payload(SN, schedule(charge={"power": 0}, reserve=10))
    if enabled_slots(payload, HANCHU_KEY_DISCHARGE_START, HANCHU_KEY_DISCHARGE_END) or enabled_slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END):
        print(f"ERROR: freeze export must open no slot: {payload}")
        failed = True
    if payload.get(HANCHU_KEY_CHARGE_POWER) != 0 or payload.get(HANCHU_KEY_DISCHARGE_POWER) != 5000:
        print(f"ERROR: freeze export should pass the zero charge rate through and leave discharge at 5000: {payload.get(HANCHU_KEY_CHARGE_POWER)} / {payload.get(HANCHU_KEY_DISCHARGE_POWER)}")
        failed = True
    if HANCHU_KEY_WORK_MODE in payload:
        print("ERROR: with no slot there is no window to run, so the work mode is left alone")
        failed = True
    assert not failed, "test_hanchu_freeze_export_passes_the_zero_charge_rate_through_without_a_slot"


def test_hanchu_no_rate_signal_adds_no_slot():
    """Demand mode (both rates set) and an unknown schedule (both zero) open no slot and leave the work mode alone."""
    failed = False
    client = ready()
    client.device_values[SN] = {"soc": 60.0}
    client.set_mock_clock(12 * 60)
    for label, plan in (("demand", schedule()), ("unknown", schedule(charge={"power": 0}, export={"power": 0}))):
        payload = client.build_write_payload(SN, plan)
        if enabled_slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END) or enabled_slots(payload, HANCHU_KEY_DISCHARGE_START, HANCHU_KEY_DISCHARGE_END) or HANCHU_KEY_WORK_MODE in payload:
            print(f"ERROR: {label} should open no slot: {payload}")
            failed = True
    assert not failed, "test_hanchu_no_rate_signal_adds_no_slot"


def _start_owner_loop():
    """Start an event loop on its own thread, as ComponentBase runs the component, and return (loop, thread)."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, name="hanchu-owner-loop", daemon=True)
    thread.start()
    return loop, thread


def _stop_owner_loop(loop, thread):
    """Stop and close a loop started by _start_owner_loop()."""
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.close()


def test_hanchu_write_button_from_another_loop_writes_on_the_component_loop():
    """A write-button press that arrives on another event loop is written on the component's own loop.

    Predbat presses the button from its plan thread through ha.py's run_async(), which runs the event on
    a throwaway loop. The HTTP session and the write lock belong to the component's loop, so writing from
    the throwaway one failed with "Timeout context manager should be used inside a task", and the change
    only reached the device on the component's next tick, about a minute later.
    """
    failed = False
    client = ready()
    button = client._control_name("switch", SN, "battery_schedule_charge_write")
    seen = []

    async def recording_apply(sn, force=False):
        """Stand in for apply_schedule, noting which loop it ran on."""
        seen.append(asyncio.get_running_loop())
        return True

    client.apply_schedule = recording_apply
    owner, thread = _start_owner_loop()
    try:
        client.component_loop = owner
        # From the plan thread's throwaway loop: handed over to the component's loop.
        run_async_local(client._handle_control_event(button, "turn_on"))
        if seen != [owner]:
            print(f"ERROR: the write should run on the component's loop, ran on {seen}")
            failed = True
        if SN not in client.control_active:
            print("ERROR: the press should still mark the device as controlled")
            failed = True
        # From the component's own loop: run in place, not handed to itself.
        seen.clear()
        asyncio.run_coroutine_threadsafe(client._handle_control_event(button, "turn_on"), owner).result(5)
        if seen != [owner]:
            print(f"ERROR: on its own loop the write should run in place: {seen}")
            failed = True
    finally:
        _stop_owner_loop(owner, thread)
    # With the component's loop gone the write runs where it was asked for, as before.
    seen.clear()
    run_async_local(client._handle_control_event(button, "turn_on"))
    if len(seen) != 1 or seen[0] is owner:
        print(f"ERROR: with the component loop closed the write should run on the caller's loop: {seen}")
        failed = True
    assert not failed, "test_hanchu_write_button_from_another_loop_writes_on_the_component_loop"


def test_hanchu_handed_over_write_gives_up_waiting_after_the_timeout():
    """A write handed to the component's loop is not waited on forever, so a stuck loop cannot hang the plan thread - and is not cancelled either."""
    failed = False
    client = ready()
    button = client._control_name("switch", SN, "battery_schedule_charge_write")

    finished = threading.Event()

    async def slow_apply(sn, force=False):
        """Stand in for an apply_schedule that is still waiting on the cloud."""
        await asyncio.sleep(0.3)
        finished.set()
        return True

    client.apply_schedule = slow_apply
    owner, thread = _start_owner_loop()
    try:
        client.component_loop = owner
        with patch("hanchu.HANCHU_LOOP_HANDOVER_TIMEOUT", 0.05):
            started = time.time()
            run_async_local(client._handle_control_event(button, "turn_on"))
            waited = time.time() - started
        if waited > 1:
            print(f"ERROR: the caller should stop waiting after the timeout, waited {waited:.2f}s")
            failed = True
        if not logged(client, "still running on the component's loop"):
            print(f"ERROR: giving up should be logged: {client.log_messages}")
            failed = True
        # Giving up waiting must not cancel the write itself: it carries on to completion.
        if not finished.wait(3):
            print("ERROR: the write was cancelled when the caller stopped waiting for it")
            failed = True
    finally:
        _stop_owner_loop(owner, thread)
    assert not failed, "test_hanchu_handed_over_write_gives_up_waiting_after_the_timeout"


def test_hanchu_handed_over_write_cancelled_by_a_stopping_component_is_logged():
    """A handed-over write that the component's loop cancels as it stops is logged, not raised (#5684 review).

    Stopping or restarting the component ends its asyncio.run(), which cancels the write still in
    flight. That CancelledError used to escape the hand-over, killing run_async()'s thread with a
    traceback instead of saying what happened.
    """
    failed = False
    client = ready()
    button = client._control_name("switch", SN, "battery_schedule_charge_write")
    started = threading.Event()

    async def endless_apply(sn, force=False):
        """Stand in for an apply_schedule still waiting on the cloud when the component stops."""
        started.set()
        await asyncio.sleep(30)
        return True

    def cancel_owner_tasks():
        """Cancel every task on the owner loop, as asyncio.run's shutdown does."""
        started.wait(5)
        owner.call_soon_threadsafe(lambda: [task.cancel() for task in asyncio.all_tasks(owner)])

    client.apply_schedule = endless_apply
    owner, thread = _start_owner_loop()
    try:
        client.component_loop = owner
        threading.Thread(target=cancel_owner_tasks, daemon=True).start()
        result = run_async_local(client._handle_control_event(button, "turn_on"))
        if result is not None:
            print(f"ERROR: the press should complete normally: {result}")
            failed = True
        if not logged(client, "cancelled on the component's loop"):
            print(f"ERROR: the cancelled write should be logged: {client.log_messages}")
            failed = True
    except BaseException as error:
        print(f"ERROR: the cancellation escaped the hand-over: {type(error).__name__}")
        failed = True
    finally:
        _stop_owner_loop(owner, thread)
    assert not failed, "test_hanchu_handed_over_write_cancelled_by_a_stopping_component_is_logged"


def test_hanchu_handed_over_write_stops_waiting_when_the_component_loop_stops():
    """A write handed over just as the component's loop stops is given up at once, not after the full timeout (#5684 review).

    The loop can stop between the is_running() check and running the handed-over callback. The write
    then never starts, so waiting HANCHU_LOOP_HANDOVER_TIMEOUT for it only holds the caller.
    """
    failed = False
    client = ready()
    button = client._control_name("switch", SN, "battery_schedule_charge_write")
    ran = []

    async def recording_apply(sn, force=False):
        """Stand in for apply_schedule; it must never run here."""
        ran.append(True)
        return True

    client.apply_schedule = recording_apply
    owner, thread = _start_owner_loop()
    release = threading.Event()

    def busy_then_stop():
        """Hold the loop busy until the hand-over is queued, then stop it before the queued write runs."""
        release.wait(5)
        owner.stop()

    owner.call_soon_threadsafe(busy_then_stop)
    threading.Timer(0.2, release.set).start()
    try:
        client.component_loop = owner
        with patch("hanchu.HANCHU_LOOP_HANDOVER_TIMEOUT", 30):
            started = time.time()
            run_async_local(client._handle_control_event(button, "turn_on"))
            waited = time.time() - started
        if waited > 5:
            print(f"ERROR: the caller should stop waiting once the loop has stopped, waited {waited:.1f}s")
            failed = True
        if ran:
            print("ERROR: the write should not have run on a stopped loop")
            failed = True
        if not logged(client, "component's loop stopped before Hanchu write ran"):
            print(f"ERROR: giving up should be logged: {client.log_messages}")
            failed = True
    finally:
        thread.join(5)
        if not owner.is_closed():
            owner.close()
    assert not failed, "test_hanchu_handed_over_write_stops_waiting_when_the_component_loop_stops"


def test_hanchu_uses_the_shared_component_loop_hand_over():
    """Hanchu hands writes over with ComponentBase.on_component_loop rather than a copy of its own.

    The hand-over started here and was lifted into ComponentBase so GivTCP and Gateway could share
    it; keeping a second copy would let the two drift apart on the timeout and stopped-loop handling.
    """
    from hanchu import HanchuAPI
    from component_base import ComponentBase

    assert "_on_component_loop" not in vars(HanchuAPI), "HanchuAPI should use ComponentBase.on_component_loop, not its own copy"
    assert HanchuAPI.on_component_loop is ComponentBase.on_component_loop, "HanchuAPI must not override the shared hand-over"
    client = MockHanchu(account="", password="")
    assert not hasattr(client, "_loop"), "the component's loop is recorded once, as component_loop"


def test_hanchu_run_records_the_component_loop():
    """run() records the loop it runs on, so events arriving elsewhere know where to hand writes."""
    failed = False
    client = MockHanchu(account="", password="")

    async def tick():
        """Run one tick and return the loop it ran on."""
        await client.run(0, True)
        return asyncio.get_running_loop()

    loop = run_async_local(tick())
    if client.component_loop is not loop:
        print(f"ERROR: run() should record its own loop: {client.component_loop} != {loop}")
        failed = True
    assert not failed, "test_hanchu_run_records_the_component_loop"


def test_hanchu_hold_with_no_room_for_a_slot_keeps_the_charge_rate():
    """A hold that cannot be placed does not zero the charge rate (batpred#5672).

    The rate was zeroed for the hold before _extra_slot() was asked for room, so when there was none the
    hold was dropped but CHG_PWR_LMT=0 was still written, leaving every enabled charge slot at 0 W.
    """
    failed = False
    client = ready()
    client.device_values[SN] = {"soc": 60.0}
    # 19:47: the hold slot would start at 19:30, but Predbat's own charge window still covers 19:30.
    client.set_mock_clock(19 * 60 + 47)
    payload = client.build_write_payload(SN, schedule(charge={"enable": True, "soc": 90, "power": 3000, "start": "19:30:00", "end": "19:45:00"}, export={"power": 0}))
    if 3 in enabled_slots(payload, HANCHU_KEY_CHARGE_START, HANCHU_KEY_CHARGE_END):
        print(f"ERROR: there is no room for a hold slot, so none should be written: {payload}")
        failed = True
    if payload.get(HANCHU_KEY_CHARGE_POWER) != 3000:
        print(f"ERROR: with no hold slot the charge rate should stay at the plan's 3000: {payload.get(HANCHU_KEY_CHARGE_POWER)}")
        failed = True
    assert not failed, "test_hanchu_hold_with_no_room_for_a_slot_keeps_the_charge_rate"


def test_hanchu_settings_changed_on_the_device_are_re_sent():
    """A read-back that no longer matches what Predbat wrote forgets the applied payload, so it is sent again (batpred#5672).

    Change detection compared a new payload only with the last one sent, so a slot edited in the Hanchu
    app, a device reset or a write that never landed left the inverter on the wrong settings until the
    plan itself changed - the same silent drift as batpred#5157.
    """
    failed = False
    client = ready()
    client.control_active.add(SN)
    client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 90, "power": 3000, "start": "01:00:00", "end": "04:00:00"})
    with patched_session([(200, envelope(data={}))]):
        run_async_local(client.apply_schedule(SN))
    applied = dict(client.applied_payload[SN])
    client.last_write_time[SN] = time.time() - 3600
    menu = {"energy": {"items": []}}

    # The device still holds the write, read back as strings and floats the way iotGet returns them.
    same = {key: str(value) for key, value in applied.items()}
    same[HANCHU_KEY_DISCHARGE_SOC] = "{:.2f}".format(applied[HANCHU_KEY_DISCHARGE_SOC])
    with patched_session([(200, envelope(data=menu)), (200, envelope(data=same))]):
        run_async_local(client.refresh_config())
    if client.applied_payload.get(SN) != applied or logged(client, "no longer match"):
        print(f"ERROR: an unchanged read-back was treated as drift: {client.applied_payload.get(SN)}")
        failed = True

    # A key the read-back does not carry is not evidence of a change.
    partial = {key: value for key, value in same.items() if key != HANCHU_KEY_WORK_MODE}
    with patched_session([(200, envelope(data=menu)), (200, envelope(data=partial))]):
        run_async_local(client.refresh_config())
    if client.applied_payload.get(SN) != applied:
        print("ERROR: a key missing from the read-back was treated as drift")
        failed = True

    # The user moves slot 1 in the Hanchu app.
    edited = dict(same, **{HANCHU_KEY_CHARGE_START.format(1): "7200"})
    with patched_session([(200, envelope(data=menu)), (200, envelope(data=edited))]):
        run_async_local(client.refresh_config())
    if SN in client.applied_payload:
        print("ERROR: drift on the device should forget the applied payload")
        failed = True
    if not logged(client, HANCHU_KEY_CHARGE_START.format(1)):
        print("ERROR: the drift warning should name the key that changed")
        failed = True
    with patched_session([(200, envelope(data={}))]) as session_cls:
        run_async_local(client._reconcile_control(SN))
    if session_cls.return_value.post.call_count != 1 or client.applied_payload.get(SN) != applied:
        print(f"ERROR: the next reconcile should re-send the plan: {session_cls.return_value.post.call_count} call(s)")
        failed = True

    # A read that a write may have overtaken is not judged: the write landed after the read began.
    client.log_messages.clear()
    client.last_write_time[SN] = time.time() + 5
    with patched_session([(200, envelope(data=menu)), (200, envelope(data=edited))]):
        run_async_local(client.refresh_config())
    if client.applied_payload.get(SN) != applied or logged(client, "no longer match"):
        print("ERROR: a read overtaken by a write was judged as drift")
        failed = True
    assert not failed, "test_hanchu_settings_changed_on_the_device_are_re_sent"


def test_hanchu_hold_caps_the_grid_charge_limit_at_the_soc():
    """During a hold the grid-charge limit is never above the SoC, so a 0 W write that did not land cannot grid charge (batpred#5667).

    A hold added outside a charge window used to carry the NEXT window's target, up to 100, beside a charge
    slot whose only protection was CHG_PWR_LMT=0. The cap goes in the same iotSet, so it costs no call.
    """
    failed = False
    client = ready()
    client.set_mock_clock(19 * 60 + 47)
    later = {"enable": True, "soc": 100, "power": 3000, "start": "23:30:00", "end": "23:59:00"}
    client.device_values[SN] = {"soc": 63.4}
    payload = client.build_write_payload(SN, schedule(charge=later, export={"power": 0}))
    if payload.get(HANCHU_KEY_GRID_CHARGE_SOC) != 63:
        print(f"ERROR: a hold at 63.4% should cap the grid-charge limit at 63, not the later window's 100: {payload.get(HANCHU_KEY_GRID_CHARGE_SOC)}")
        failed = True
    # Solar raising the SoC during the hold does not change the limit already written, so it sends nothing new.
    client.applied_payload[SN] = dict(payload)
    client.device_values[SN] = {"soc": 70.0}
    if client.build_write_payload(SN, schedule(charge=later, export={"power": 0})).get(HANCHU_KEY_GRID_CHARGE_SOC) != 63:
        print("ERROR: a written limit still at or below the SoC should be kept, not re-sent at every percent")
        failed = True
    # A SoC that has fallen below the written limit brings it down with it.
    client.device_values[SN] = {"soc": 60.0}
    if client.build_write_payload(SN, schedule(charge=later, export={"power": 0})).get(HANCHU_KEY_GRID_CHARGE_SOC) != 60:
        print("ERROR: a SoC below the written limit should lower it")
        failed = True
    # Below the device's 20% floor it is 20, without the clamp warning a plan's own target would earn.
    client.applied_payload.pop(SN, None)
    client.device_values[SN] = {"soc": 12.0}
    if client.build_write_payload(SN, schedule(charge=later, export={"power": 0})).get(HANCHU_KEY_GRID_CHARGE_SOC) != 20:
        print("ERROR: a hold below 20% should write the device's 20% floor")
        failed = True
    if logged(client, "cannot be set to"):
        print(f"ERROR: the hold's own cap should not be reported as a clamped plan: {client.log_messages}")
        failed = True
    # Once the hold ends, the window's real target is written again.
    client.device_values[SN] = {"soc": 63.4}
    if client.build_write_payload(SN, schedule(charge=later)).get(HANCHU_KEY_GRID_CHARGE_SOC) != 100:
        print("ERROR: with no hold the grid-charge limit should carry the window's target")
        failed = True
    # A hold inside a charge window whose target is met already writes that target, which is below the SoC.
    client.set_mock_clock(19 * 60 + 30)
    window = {"enable": True, "soc": 50, "power": 3000, "start": "19:00:00", "end": "21:00:00"}
    client.device_values[SN] = {"soc": 60.0}
    if client.build_write_payload(SN, schedule(charge=window, export={"power": 0})).get(HANCHU_KEY_GRID_CHARGE_SOC) != 50:
        print("ERROR: a met in-window target should still be written as it is")
        failed = True
    assert not failed, "test_hanchu_hold_caps_the_grid_charge_limit_at_the_soc"


# Long enough that the cross-loop hops of a press finish well inside it on a loaded CI runner.
DEBOUNCE_TEST_SECONDS = 1.0


def _commit_a_hold_starting(client, gap=0.0):
    """Replay how Predbat committed a hold at the start of a new window on 09 Nov (batpred#6074).

    Predbat writes the window times and presses the write button, then the hold target and presses
    again, and then - after its per-inverter loop, with no press - the charge rate and then the
    discharge rate. gap is the pause before each of those two rate writes.
    """
    button = client._control_name("switch", SN, "battery_schedule_charge_write")
    # Stage 1: the new 08:00-16:00 window, still carrying the previous cycle's target (100, from
    # inverter_soc_reset) and its 4000 W charge rate.
    client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 100, "power": 4000, "start": "08:00:00", "end": "16:00:00"}, reserve=5)
    run_async_local(client._handle_control_event(button, "turn_on"))
    # Stage 2: the hold target, the current SoC.
    run_async_local(client._handle_control_event(client._control_name("number", SN, "battery_schedule_charge_soc"), 81))
    run_async_local(client._handle_control_event(button, "turn_on"))
    # Stage 3: the rates, with no press. Charge 0 on its own would read as a freeze export; with the
    # discharge rate also 0 it is how Predbat asks this inverter to hold.
    time.sleep(gap)
    run_async_local(client._handle_control_event(client._control_name("number", SN, "battery_schedule_charge_power"), 0))
    time.sleep(gap)
    run_async_local(client._handle_control_event(client._control_name("number", SN, "battery_schedule_export_power"), 0))


def _recording_apply(client, sent):
    """Return an apply_schedule stand-in that records the payload it would send."""

    async def recording_apply(sn, force=False):
        """Note the payload apply_schedule would have built at this moment."""
        sent.append(client.build_write_payload(sn, client.local_schedule[sn]))
        return True

    return recording_apply


def test_hanchu_write_button_debounce_sends_only_the_settled_hold():
    """A hold starting with a new window goes out once, as the hold, never as a full-power grid charge (batpred#6074).

    Without the debounce the first press sent the new slot with CHG_PWR_LMT 4000 and DTU_AC_CHG_SOC_LMT 100,
    and min_write_interval then held the corrected payload back, so the battery charged from the grid for
    about 95 seconds on a live HESS-HY-S-5.0K. The rates that make it a hold arrive with no press, so they
    must restart the wait too, or a write fired between the target press and the rates is the same fault.
    """
    failed = False
    results = {}
    # Each rate lands 0.6 of the debounce after the change before it, so the discharge rate arrives 1.2
    # debounces after the last press: a timer only presses restart has fired by then, half-applied.
    gap = DEBOUNCE_TEST_SECONDS * 0.6
    for label, debounce in (("immediate", 0), ("debounced", DEBOUNCE_TEST_SECONDS)):
        client = ready(write_debounce=debounce)
        client.device_values[SN] = {"soc": 81.0}
        client.set_mock_clock(8 * 60)
        sent = []
        client.apply_schedule = _recording_apply(client, sent)
        owner, thread = _start_owner_loop()
        try:
            client.component_loop = owner
            _commit_a_hold_starting(client, gap=gap if debounce else 0.0)
            if debounce:
                # Still inside the debounce the discharge rate restarted.
                time.sleep(DEBOUNCE_TEST_SECONDS * 0.6)
                if sent:
                    print(f"ERROR: a write went out before the rates had settled: {sent}")
                    failed = True
            time.sleep(DEBOUNCE_TEST_SECONDS * 0.8)
        finally:
            _stop_owner_loop(owner, thread)
        results[label] = sent

    immediate = results["immediate"]
    # The fault being fixed: with no debounce the first write is a live full-power grid charge.
    if len(immediate) != 2 or immediate[0].get(HANCHU_KEY_GRID_CHARGE_SOC) != 100 or immediate[0].get(HANCHU_KEY_CHARGE_POWER) != 4000:
        print(f"ERROR: the immediate path should reproduce the half-applied first write, got {immediate}")
        failed = True

    debounced = results["debounced"]
    if len(debounced) != 1:
        print(f"ERROR: one commit should send exactly one write, sent {len(debounced)}")
        failed = True
    else:
        payload = debounced[0]
        if payload.get(HANCHU_KEY_GRID_CHARGE_SOC) != 81:
            print(f"ERROR: the write should carry the hold's grid-charge limit 81, got {payload.get(HANCHU_KEY_GRID_CHARGE_SOC)}")
            failed = True
        if payload.get(HANCHU_KEY_CHARGE_POWER) != 0 or payload.get(HANCHU_KEY_DISCHARGE_POWER) != 0:
            print(f"ERROR: the hold should go out at zero charge and discharge power, got {payload.get(HANCHU_KEY_CHARGE_POWER)} / {payload.get(HANCHU_KEY_DISCHARGE_POWER)}")
            failed = True
        if payload.get(HANCHU_KEY_CHARGE_START.format(1)) != 8 * 3600:
            print(f"ERROR: the new window should still be written, slot 1 starts at {payload.get(HANCHU_KEY_CHARGE_START.format(1))}")
            failed = True
    assert not failed, "test_hanchu_write_button_debounce_sends_only_the_settled_hold"


def test_hanchu_schedule_change_without_a_pending_write_does_not_start_one():
    """A schedule-entity change before Predbat controls the device, or in read-only, or with control off, starts no write."""
    failed = False
    for label, setup in (
        ("not yet in control", lambda c: None),
        ("read-only", lambda c: (c.control_active.add(SN), setattr(c, "_is_read_only", lambda: True))),
        ("control disabled", lambda c: (c.control_active.add(SN), setattr(c, "control_enable", False))),
    ):
        client = ready(write_debounce=DEBOUNCE_TEST_SECONDS)
        client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 90, "power": 3000, "start": "01:00:00", "end": "04:00:00"})
        setup(client)
        sent = []
        client.apply_schedule = _recording_apply(client, sent)
        owner, thread = _start_owner_loop()
        try:
            client.component_loop = owner
            run_async_local(client._handle_control_event(client._control_name("number", SN, "battery_schedule_export_power"), 0))
            if client._write_pending(SN):
                print(f"ERROR: {label}: a schedule change should not start a debounced write")
                failed = True
            time.sleep(DEBOUNCE_TEST_SECONDS * 1.5)
            if sent:
                print(f"ERROR: {label}: a schedule change should not write: {sent}")
                failed = True
            if client.local_schedule[SN]["export"]["power"] != 0:
                print(f"ERROR: {label}: the change should still reach the local schedule")
                failed = True
        finally:
            _stop_owner_loop(owner, thread)
    assert not failed, "test_hanchu_schedule_change_without_a_pending_write_does_not_start_one"


def test_hanchu_rate_change_in_control_is_sent_after_the_debounce_not_the_next_tick():
    """A low-power rate written with no press goes out after the debounce, not at the next tick (batpred#6190).

    Predbat arms a charge window at full power and only works out the low-power rate once the window is
    running, then writes it with no press. On a live HESS-HY-S-10K that waited for the next tick, so the
    window charged at 10 kW for about a minute before CHG_PWR_LMT 2600 landed.
    """
    failed = False
    client = ready(write_debounce=DEBOUNCE_TEST_SECONDS)
    client.control_active.add(SN)
    client.device_values[SN] = {"soc": 76.0}
    client.set_mock_clock(14 * 60)
    client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 100, "power": 10000, "start": "14:00:00", "end": "16:00:00"}, reserve=5)
    sent = []
    client.apply_schedule = _recording_apply(client, sent)
    owner, thread = _start_owner_loop()
    try:
        client.component_loop = owner
        run_async_local(client._handle_control_event(client._control_name("number", SN, "battery_schedule_charge_power"), 2600))
        if not client._write_pending(SN):
            print("ERROR: a rate change on a controlled device should start the debounced write")
            failed = True
        time.sleep(DEBOUNCE_TEST_SECONDS * 0.5)
        if sent:
            print(f"ERROR: the write should wait out the debounce, sent early: {sent}")
            failed = True
        time.sleep(DEBOUNCE_TEST_SECONDS * 1.0)
        if len(sent) != 1 or sent[0].get(HANCHU_KEY_CHARGE_POWER) != 2600:
            print(f"ERROR: one write carrying the 2600 W rate should go out after the debounce, sent {sent}")
            failed = True
        # A second change straight after restarts the wait rather than sending twice.
        run_async_local(client._handle_control_event(client._control_name("number", SN, "battery_schedule_charge_power"), 2500))
        run_async_local(client._handle_control_event(client._control_name("number", SN, "battery_schedule_charge_power"), 2400))
        time.sleep(DEBOUNCE_TEST_SECONDS * 1.5)
        if len(sent) != 2 or sent[1].get(HANCHU_KEY_CHARGE_POWER) != 2400:
            print(f"ERROR: two quick changes should send one write with the last value, sent {sent}")
            failed = True
    finally:
        _stop_owner_loop(owner, thread)
    assert not failed, "test_hanchu_rate_change_in_control_is_sent_after_the_debounce_not_the_next_tick"


def test_hanchu_debounced_write_is_dropped_if_read_only_turns_on_while_it_waits():
    """Read-only turned on during the debounce stops the waiting write; the reconcile tick sends it once read-only is off."""
    failed = False
    client = ready(write_debounce=DEBOUNCE_TEST_SECONDS)
    client.control_active.add(SN)
    client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 100, "power": 10000, "start": "14:00:00", "end": "16:00:00"}, reserve=5)
    read_only = {"on": False}
    client._is_read_only = lambda: read_only["on"]
    sent = []
    client.apply_schedule = _recording_apply(client, sent)
    owner, thread = _start_owner_loop()
    try:
        client.component_loop = owner
        run_async_local(client._handle_control_event(client._control_name("number", SN, "battery_schedule_charge_power"), 2600))
        if not client._write_pending(SN):
            print("ERROR: the change should arm the debounced write")
            failed = True
        read_only["on"] = True
        time.sleep(DEBOUNCE_TEST_SECONDS * 1.5)
        if sent:
            print(f"ERROR: read-only turned on during the debounce should stop the write, sent {sent}")
            failed = True
        if client.local_schedule[SN]["charge"]["power"] != 2600:
            print("ERROR: the change should stay in the local schedule for later")
            failed = True
        # Once read-only is off the reconcile tick sends it.
        read_only["on"] = False
        asyncio.run_coroutine_threadsafe(client._reconcile_control(SN), owner).result(5)
        if len(sent) != 1 or sent[0].get(HANCHU_KEY_CHARGE_POWER) != 2600:
            print(f"ERROR: the reconcile tick should send the held change once read-only is off, sent {sent}")
            failed = True
    finally:
        _stop_owner_loop(owner, thread)
    assert not failed, "test_hanchu_debounced_write_is_dropped_if_read_only_turns_on_while_it_waits"


def test_hanchu_write_button_press_is_sent_in_read_only():
    """A press of the write button still goes out in read-only, as on AlphaESS and Sunsynk, even if a schedule change restarts its timer."""
    failed = False
    client = ready(write_debounce=DEBOUNCE_TEST_SECONDS)
    client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 100, "power": 10000, "start": "14:00:00", "end": "16:00:00"}, reserve=5)
    read_only = {"on": True}
    client._is_read_only = lambda: read_only["on"]
    button = client._control_name("switch", SN, "battery_schedule_charge_write")
    sent = []
    client.apply_schedule = _recording_apply(client, sent)
    owner, thread = _start_owner_loop()
    try:
        client.component_loop = owner
        # Pressed with read-only already on
        run_async_local(client._handle_control_event(button, "turn_on"))
        time.sleep(DEBOUNCE_TEST_SECONDS * 1.5)
        if len(sent) != 1:
            print(f"ERROR: a press in read-only should still be sent, sent {sent}")
            failed = True
        # Pressed with read-only off, then a change restarts the timer and read-only is turned on while it waits
        sent.clear()
        read_only["on"] = False
        run_async_local(client._handle_control_event(button, "turn_on"))
        run_async_local(client._handle_control_event(client._control_name("number", SN, "battery_schedule_charge_power"), 2600))
        read_only["on"] = True
        time.sleep(DEBOUNCE_TEST_SECONDS * 1.5)
        if len(sent) != 1 or sent[0].get(HANCHU_KEY_CHARGE_POWER) != 2600:
            print(f"ERROR: a change restarting a press's timer should not stop the press, sent {sent}")
            failed = True
        if client.write_debounce_pressed:
            print(f"ERROR: the press mark should clear once the write fires, got {client.write_debounce_pressed}")
            failed = True
        # The mark does not carry over: a later change with no press is stopped by read-only as before
        sent.clear()
        read_only["on"] = False
        run_async_local(client._handle_control_event(client._control_name("number", SN, "battery_schedule_charge_power"), 2700))
        if not client._write_pending(SN):
            print("ERROR: the change should arm the debounced write")
            failed = True
        read_only["on"] = True
        time.sleep(DEBOUNCE_TEST_SECONDS * 1.5)
        if sent:
            print(f"ERROR: a change-armed write should still be stopped by read-only after a press, sent {sent}")
            failed = True
    finally:
        _stop_owner_loop(owner, thread)
    assert not failed, "test_hanchu_write_button_press_is_sent_in_read_only"


def test_hanchu_reconcile_waits_for_a_pending_debounced_write():
    """The reconcile tick does not send the half-applied schedule the debounce is waiting out."""
    failed = False
    client = ready(write_debounce=DEBOUNCE_TEST_SECONDS)
    client.device_values[SN] = {"soc": 81.0}
    client.set_mock_clock(8 * 60)
    button = client._control_name("switch", SN, "battery_schedule_charge_write")
    sent = []
    client.apply_schedule = _recording_apply(client, sent)
    owner, thread = _start_owner_loop()
    try:
        client.component_loop = owner
        client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 100, "power": 4000, "start": "08:00:00", "end": "16:00:00"})
        run_async_local(client._handle_control_event(button, "turn_on"))
        if not client._write_pending(SN):
            print("ERROR: the press should leave a debounced write pending")
            failed = True
        asyncio.run_coroutine_threadsafe(client._reconcile_control(SN), owner).result(5)
        if sent:
            print(f"ERROR: the reconcile tick wrote while a debounced write was pending: {sent}")
            failed = True
        client.local_schedule[SN]["charge"]["soc"] = 81
        time.sleep(DEBOUNCE_TEST_SECONDS * 1.5)
        if len(sent) != 1 or sent[0].get(HANCHU_KEY_GRID_CHARGE_SOC) != 81:
            print(f"ERROR: the debounced write should send the settled schedule once, sent {sent}")
            failed = True
        if client._write_pending(SN):
            print("ERROR: nothing should be pending once the debounced write has gone")
            failed = True
        # With nothing pending the reconcile tick re-applies as before.
        asyncio.run_coroutine_threadsafe(client._reconcile_control(SN), owner).result(5)
        if len(sent) != 2:
            print(f"ERROR: with nothing pending the reconcile tick should apply, {len(sent)} write(s) recorded")
            failed = True
    finally:
        _stop_owner_loop(owner, thread)
    assert not failed, "test_hanchu_reconcile_waits_for_a_pending_debounced_write"


def test_hanchu_stopping_cancels_a_pending_debounced_write():
    """A debounced write still waiting when the component stops is cancelled, not left to run on a dying loop."""
    failed = False
    client = ready(write_debounce=DEBOUNCE_TEST_SECONDS)
    button = client._control_name("switch", SN, "battery_schedule_charge_write")
    sent = []
    client.apply_schedule = _recording_apply(client, sent)
    client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 90, "power": 3000, "start": "01:00:00", "end": "04:00:00"})
    owner, thread = _start_owner_loop()
    try:
        client.component_loop = owner
        run_async_local(client._handle_control_event(button, "turn_on"))

        async def stop():
            """Cancel on the component's loop, as final() does."""
            client._cancel_pending_writes()

        asyncio.run_coroutine_threadsafe(stop(), owner).result(5)
        time.sleep(DEBOUNCE_TEST_SECONDS * 1.5)
        if sent:
            print(f"ERROR: a cancelled debounced write was still sent: {sent}")
            failed = True
        if client.write_debounce_tasks:
            print("ERROR: cancelling should forget the pending writes")
            failed = True
    finally:
        _stop_owner_loop(owner, thread)
    assert not failed, "test_hanchu_stopping_cancels_a_pending_debounced_write"


def test_hanchu_debounce_is_skipped_without_a_running_component_loop():
    """Before the component's loop is running there is nowhere to park a delayed write, so a press writes at once."""
    failed = False
    client = ready(write_debounce=10)
    button = client._control_name("switch", SN, "battery_schedule_charge_write")
    sent = []
    client.apply_schedule = _recording_apply(client, sent)
    client.local_schedule[SN] = schedule(charge={"enable": True, "soc": 90, "power": 3000, "start": "01:00:00", "end": "04:00:00"})
    run_async_local(client._handle_control_event(button, "turn_on"))
    if len(sent) != 1:
        print(f"ERROR: with no component loop the press should write at once, {len(sent)} write(s)")
        failed = True
    if client.write_debounce_tasks:
        print("ERROR: no debounced write should be parked without a component loop")
        failed = True
    assert not failed, "test_hanchu_debounce_is_skipped_without_a_running_component_loop"


def full_cycle_responses(iot_settings=None):
    """The scripted responses a first run() cycle consumes for one DTU, in exact call order.

    login, device_list, menu, iot_get, device_status, device_statistics - the order run() walks
    them in: ensure_token, the static tier, the config tier (one menu + one iotGet per device),
    the power tier and the energy tier. Every tier is due on a fresh client, so none is skipped.
    """
    return [
        (200, envelope(data="tok-scripted")),
        (200, envelope(data=[{"sn": SN, "devType": "2"}])),
        (200, envelope(data=MENU_SAMPLE["data"])),
        (200, envelope(data=iot_settings if iot_settings is not None else {"WORK_MODE_CMB": "3", "CHG_PWR_LMT": "2500"})),
        (200, envelope(data=STATUS_SAMPLE)),
        (200, envelope(data=STATISTICS_SAMPLE)),
    ]


def test_hanchu_run_completes_a_full_cycle_with_a_device():
    """A first cycle with credentials, one DTU and every tier due completes, returning True.

    This is the whole of run()'s success path - restore, login, the four tiers, the per-device
    schedule read/reconcile/publish loop, publish_data, refresh_discovery and the health timestamp.
    Before these tests the only run() test walked was the no-credentials refusal, so every line
    after it was unexercised.
    """
    failed = False
    client = MockHanchu()
    with patched_session(full_cycle_responses()) as session_cls:
        ok = run_async_local(client.run(0, True))
    if not ok:
        print("ERROR: a fully scripted first cycle should complete")
        failed = True
    if session_cls.return_value.post.call_count != 6:
        print(f"ERROR: expected the six cycle calls (login, device_list, menu, iot_get, device_status, device_statistics), got {session_cls.return_value.post.call_count}")
        failed = True
    if client.device_list != [SN]:
        print(f"ERROR: discovery should have found the scripted DTU: {client.device_list}")
        failed = True
    if client._token != "tok-scripted":
        print(f"ERROR: the login token was not held: {client._token!r}")
        failed = True
    if client.device_values.get(SN, {}).get("soc") != 62.0:
        print(f"ERROR: the status poll should have mapped the SoC fraction to a percent: {client.device_values}")
        failed = True
    if "load_today" not in client.device_energy.get(SN, {}):
        print(f"ERROR: the statistics poll should have mapped the energy leaves: {client.device_energy}")
        failed = True
    if SN not in client.local_schedule:
        print("ERROR: the cycle should have read the control entities into the local schedule")
        failed = True
    reserve_entity = client._control_name("number", SN, "battery_schedule_reserve")
    if reserve_entity not in client.published:
        print(f"ERROR: the control surface was not published: {sorted(client.published)}")
        failed = True
    soc_sensor = client._sensor_name(SN, "soc")
    if soc_sensor not in client.published:
        print(f"ERROR: publish_data did not publish the monitoring sensors: {sorted(client.published)}")
        failed = True
    assert not failed, "test_hanchu_run_completes_a_full_cycle_with_a_device"


def test_hanchu_run_defers_startup_when_telemetry_fails():
    """A first cycle whose power poll returns nothing defers startup instead of claiming success.

    Opting in then would have the coordinator configure from a report holding only what cached values
    back; run() returns False to leave ComponentBase's first flag set so the startup path is retried.
    automatic is on so the opt-in check below can fail: with it off run() would never opt in.
    """
    failed = False
    client = MockHanchu(automatic=True)
    opt_ins, _ = opt_in_only(client)
    responses = full_cycle_responses()
    responses[4] = (200, envelope(data=None, success=False, code=500, msg="device offline"))
    with patched_session(responses):
        ok = run_async_local(client.run(0, True))
    if ok:
        print("ERROR: a first cycle with no telemetry should defer startup")
        failed = True
    if not logged(client, "deferring startup"):
        print("ERROR: the deferred startup was not logged")
        failed = True
    if client.device_values.get(SN):
        print("ERROR: no SoC should have been mapped without a status poll")
        failed = True
    if opt_ins:
        print(f"ERROR: a deferred startup must not opt in to automatic configuration: {opt_ins}")
        failed = True
    # A later good poll opts in: the other tiers are fresh, so only the live poll is made again
    with patched_session([(200, envelope(data=STATUS_SAMPLE))]):
        ok = run_async_local(client.run(0, True))
    if not ok or len(opt_ins) != 1:
        print(f"ERROR: a good live poll should complete startup and opt in once: ok={ok}, opt-ins {opt_ins}")
        failed = True
    assert not failed, "test_hanchu_run_defers_startup_when_telemetry_fails"


def test_hanchu_run_refuses_an_account_with_no_devices():
    """An account with no DTU on it refuses startup with a named log line, not an empty success.

    The empty-device-list guard sits between discovery and the tier refreshes: returning False here
    keeps the component in startup backoff so a device added later is found on a retry, and the
    device endpoints are never called for an account that has nothing to poll.
    """
    failed = False
    client = MockHanchu()
    responses = [
        (200, envelope(data="tok-scripted")),
        (200, envelope(data=[])),
    ]
    with patched_session(responses) as session_cls:
        ok = run_async_local(client.run(0, True))
    if ok:
        print("ERROR: an empty account should refuse startup")
        failed = True
    if not logged(client, "Hanchu found no devices on this account"):
        print("ERROR: the empty account was not logged")
        failed = True
    if session_cls.return_value.post.call_count != 2:
        print(f"ERROR: expected login + device_list only, got {session_cls.return_value.post.call_count} calls")
        failed = True
    if client.device_list:
        print("ERROR: no devices should have been discovered after an empty account")
        failed = True
    assert not failed, "test_hanchu_run_refuses_an_account_with_no_devices"


def test_hanchu_run_reports_login_failure():
    """A rejected login refuses startup at the ensure_token guard, without touching the device endpoints.

    run() returns False before discovery, so a bad hanchu_account/hanchu_password pair costs one
    call per cycle and names the credentials in the log rather than reporting a healthy empty run.
    """
    failed = False
    client = MockHanchu()
    with patched_session([(200, envelope(data=None, success=False, code=500, msg="bad credentials"))]) as session_cls:
        ok = run_async_local(client.run(0, True))
    if ok:
        print("ERROR: a rejected login should refuse startup")
        failed = True
    if not logged(client, "Hanchu login failed"):
        print("ERROR: the login failure was not logged")
        failed = True
    if session_cls.return_value.post.call_count != 1:
        print(f"ERROR: only the login call should have been made, got {session_cls.return_value.post.call_count}")
        failed = True
    if client.device_list:
        print("ERROR: no devices should have been discovered after a failed login")
        failed = True
    assert not failed, "test_hanchu_run_reports_login_failure"


def test_hanchu_run_survives_a_schedule_read_failure():
    """A schedule-entity read that raises is logged per device and the cycle completes anyway.

    The read sits in a try/except inside the device loop precisely so one unavailable entity does
    not take the whole component down: the reconcile and publish steps still run for the device and
    the API path is unaffected, so run() still returns True.
    """
    failed = False
    client = MockHanchu()
    patcher = patch.object(client, "get_schedule_settings_ha", side_effect=RuntimeError("entities unavailable"))
    patcher.start()
    try:
        with patched_session(full_cycle_responses()) as session_cls:
            ok = run_async_local(client.run(0, True))
    finally:
        patcher.stop()
    if not ok:
        print("ERROR: a schedule read failure should not fail the cycle")
        failed = True
    if not logged(client, "Hanchu schedule read failed for"):
        print("ERROR: the schedule read failure was not logged")
        failed = True
    if session_cls.return_value.post.call_count != 6:
        print(f"ERROR: the API path should be unaffected by the entity read failure, got {session_cls.return_value.post.call_count} calls")
        failed = True
    assert not failed, "test_hanchu_run_survives_a_schedule_read_failure"


def test_hanchu_run_automatic_config_maps_the_args():
    """With automatic on, a successful first cycle maps the discovered devices into the Predbat args.

    run() opts in and the discovery coordinator configures from the component's record, binding
    inverter_type, num_inverters and the sensor/control entities for every discovered device - the
    mapping a fresh install gets without any apps.yaml editing.
    """
    failed = False
    client = MockHanchu(automatic=True)
    attach_coordinator(client, "hanchu")
    with patched_session(full_cycle_responses()):
        ok = run_async_local(client.run(0, True))
    if not ok:
        print("ERROR: the automatic first cycle should complete")
        failed = True
    if client.base.args.get("inverter_type") != ["HanchuCloud"]:
        print(f"ERROR: inverter_type was not mapped: {client.base.args.get('inverter_type')}")
        failed = True
    if client.base.args.get("num_inverters") != 1:
        print(f"ERROR: num_inverters was not mapped: {client.base.args.get('num_inverters')}")
        failed = True
    load_today = client.base.args.get("load_today")
    if not isinstance(load_today, list) or SN.lower() not in str(load_today[0]):
        print(f"ERROR: the energy args were not mapped: {load_today}")
        failed = True
    assert not failed, "test_hanchu_run_automatic_config_maps_the_args"


def run_hanchu_control_tests(my_predbat):
    """Run all Hanchu control-logic tests."""
    failed = False
    for name, fn in [
        ("charge_window", test_hanchu_charge_window_fills_slot_one),
        ("midnight_split", test_hanchu_midnight_spanning_window_uses_slot_two),
        ("soc_clamping", test_hanchu_soc_limits_are_clamped_and_explained_once),
        ("freeze_rate", test_hanchu_freeze_sends_a_zero_rate_unclamped),
        ("discharge_floor", test_hanchu_discharge_floor_tracks_the_active_export_window),
        ("slot_ownership", test_hanchu_every_unused_slot_is_disabled),
        ("write_serialised", test_hanchu_concurrent_writes_are_serialised),
        ("mid_window_changes", test_hanchu_mid_window_end_changes_are_sent),
        ("failure_notify", test_hanchu_persistent_write_failure_notifies_once),
        ("failed_write_retry", test_hanchu_failed_write_is_retried_before_the_pacing_interval),
        ("work_mode", test_hanchu_work_mode_is_asserted_only_with_a_window_and_only_when_enabled),
        ("batched_write", test_hanchu_write_is_one_call_carrying_every_setting),
        ("change_detection", test_hanchu_unchanged_payload_sends_nothing),
        ("button_not_forced", test_hanchu_write_button_does_not_force),
        ("read_only", test_hanchu_read_only_blocks_the_reconcile_write),
        ("reconcile_gate", test_hanchu_reconcile_ignores_a_device_predbat_does_not_drive),
        ("control_disabled", test_hanchu_control_disabled_writes_nothing),
        ("pacing", test_hanchu_pacing_holds_a_change_rather_than_dropping_it),
        ("rejected_write", test_hanchu_rejected_write_is_retried_once_then_paced),
        ("partial_accept", test_hanchu_partial_accept_is_not_treated_as_applied),
        ("rejected_keys", test_hanchu_rejected_keys_reads_only_a_present_map),
        ("entity_routing", test_hanchu_entity_routing_does_not_confuse_prefixed_serials),
        ("control_events", test_hanchu_control_events_update_the_local_schedule),
        ("schedule_read_back", test_hanchu_schedule_read_back_survives_unavailable_entities),
        ("collapsed_window", test_hanchu_collapsed_window_is_disabled_not_wrapped),
        ("restore_state", test_hanchu_restore_state_rebuilds_the_range_tuples),
        ("empty_payload", test_hanchu_empty_payload_sends_nothing),
        ("overlap", test_hanchu_overlapping_windows_keep_only_one),
        ("hold_slot", test_hanchu_hold_opens_a_charge_slot_at_zero_power),
        ("hold_in_window", test_hanchu_hold_inside_a_charge_window_stops_charging_only_at_the_target),
        ("hold_above_target", test_hanchu_hold_charging_above_the_target_leaves_the_slot_out),
        ("freeze_export_no_slot", test_hanchu_freeze_export_passes_the_zero_charge_rate_through_without_a_slot),
        ("no_rate_signal", test_hanchu_no_rate_signal_adds_no_slot),
        ("event_loop_handover", test_hanchu_write_button_from_another_loop_writes_on_the_component_loop),
        ("event_loop_handover_timeout", test_hanchu_handed_over_write_gives_up_waiting_after_the_timeout),
        ("run_records_loop", test_hanchu_run_records_the_component_loop),
        ("run_full_cycle", test_hanchu_run_completes_a_full_cycle_with_a_device),
        ("run_deferred_startup", test_hanchu_run_defers_startup_when_telemetry_fails),
        ("run_no_devices", test_hanchu_run_refuses_an_account_with_no_devices),
        ("run_login_failure", test_hanchu_run_reports_login_failure),
        ("run_schedule_read_failure", test_hanchu_run_survives_a_schedule_read_failure),
        ("run_automatic", test_hanchu_run_automatic_config_maps_the_args),
        ("shared_hand_over", test_hanchu_uses_the_shared_component_loop_hand_over),
        ("event_loop_handover_cancelled", test_hanchu_handed_over_write_cancelled_by_a_stopping_component_is_logged),
        ("event_loop_handover_stopped", test_hanchu_handed_over_write_stops_waiting_when_the_component_loop_stops),
        ("hold_without_room", test_hanchu_hold_with_no_room_for_a_slot_keeps_the_charge_rate),
        ("device_drift", test_hanchu_settings_changed_on_the_device_are_re_sent),
        ("hold_grid_cap", test_hanchu_hold_caps_the_grid_charge_limit_at_the_soc),
        ("write_debounce", test_hanchu_write_button_debounce_sends_only_the_settled_hold),
        ("write_debounce_change_only", test_hanchu_schedule_change_without_a_pending_write_does_not_start_one),
        ("write_on_change", test_hanchu_rate_change_in_control_is_sent_after_the_debounce_not_the_next_tick),
        ("write_debounce_read_only", test_hanchu_debounced_write_is_dropped_if_read_only_turns_on_while_it_waits),
        ("write_debounce_press_read_only", test_hanchu_write_button_press_is_sent_in_read_only),
        ("write_debounce_reconcile", test_hanchu_reconcile_waits_for_a_pending_debounced_write),
        ("write_debounce_stop", test_hanchu_stopping_cancels_a_pending_debounced_write),
        ("write_debounce_no_loop", test_hanchu_debounce_is_skipped_without_a_running_component_loop),
    ]:
        try:
            if fn():
                print(f"  FAILED: hanchu_control.{name}")
                failed = True
        except Exception as e:
            print(f"  EXCEPTION in hanchu_control.{name}: {e}")
            import traceback

            traceback.print_exc()
            failed = True
    return failed
