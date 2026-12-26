# fmt: off
# pylint: disable=line-too-long
"""
Unit tests for givtcp_rest.py's REST client.

Covers the write methods' retry-until-verified loop and the transport underneath it. Every write
follows the same shape - POST, re-read the whole status, compare, retry up to
INVERTER_MAX_RETRY_REST times - so they are driven from one table rather than a test each: what
differs between them is only the endpoint, the payload, and which field proves the write landed.

The client is given a scripted transport (rest_postCommand/rest_getData) rather than a live
GivTCP, and an InverterRestState to hold the snapshot - the same stand-in GivTCPComponent uses.
"""

import copy
import json
from datetime import datetime, timezone

from givtcp_rest import GivTCPRest, InverterRestState, write_accepted
from tests.test_infra import run_async
from const import INVERTER_MAX_RETRY_REST, INVERTER_REST_TIMEOUT


def _transport(fake):
    """An async_http_request stand-in that routes givtcp_rest's HTTP calls to a fake with get/post methods."""

    async def request(method, url, session=None, **kwargs):
        """Call the fake's get() or post(), as the helper would make the request."""
        return getattr(fake, method.lower())(url, **kwargs)

    return request


class _RestBase:
    """Minimal Predbat stand-in: collects log lines and status records."""

    def __init__(self):
        self.logs = []
        self.status = []

    def log(self, message):
        """Collect a log line."""
        self.logs.append(message)

    def record_status(self, message, had_errors=False, **kwargs):
        """Collect a status record and whether it was flagged as an error."""
        self.status.append((message, had_errors))


class _Response:
    """Stand-in for the response a POST returns; only its truthiness is used."""

    status_code = 200


class _JsonResponse:
    """Stand-in for a response with a JSON body, as GivTCP's write handlers answer."""

    def __init__(self, body, status_code=200):
        self.body = body
        self.status_code = status_code

    def json(self):
        """The body as parsed JSON."""
        return self.body


def _blob(control=None, timeslots=None, raw=None):
    """A GivTCP status snapshot, with optional Control/Timeslots/raw.invertor overrides merged in."""
    data = {
        "Control": {
            "Battery_Power_Reserve": 4,
            "Battery_Charge_Rate": 1000,
            "Battery_Discharge_Rate": 1000,
            "Target_SOC": 50,
            "Mode": "Eco",
            "Battery_pause_mode": "Disabled",
            "Enable_Charge_Schedule": "disable",
            "Enable_Discharge_Schedule": "disable",
            "Enable_Charge_Target": "disable",
            "Discharge_Target_SOC_1": 100,
        },
        "Timeslots": {
            "Charge_start_time_slot_1": "00:00:00",
            "Charge_end_time_slot_1": "00:00:00",
            "Discharge_start_time_slot_1": "00:00:00",
            "Discharge_end_time_slot_1": "00:00:00",
            "Battery_pause_start_time_slot": "00:00:00",
            "Battery_pause_end_time_slot": "00:00:00",
        },
        "Invertor_Details": {"Invertor_Max_Bat_Rate": 6000},
        "raw": {"invertor": {"discharge_target_soc_1": 100, "firmware_version": "D0.449-A0.450", "serial_number": "CE1234G567"}},
        "Stats": {"GivTCP_Version": "3.0.4"},
    }
    data["Control"].update(control or {})
    data["Timeslots"].update(timeslots or {})
    data["raw"]["invertor"].update(raw or {})
    return data


class _Transport:
    """Scripted REST transport: records POSTs and serves a queue of GET responses."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.posts = []
        self.gets = []

    async def post(self, url, json=None):
        """Record the POST and report success."""
        self.posts.append((url, json))
        return _Response()

    async def get(self, url):
        """Serve the next scripted response, repeating the last one once exhausted."""
        self.gets.append(url)
        if len(self.responses) > 1:
            return self.responses.pop(0)
        return self.responses[0]


def _client(responses, rest_data=None):
    """A GivTCPRest wired to a scripted transport, with sleeps counted rather than taken."""
    base = _RestBase()
    state = InverterRestState(id=0, rest_api="http://givtcp:6345")
    state.rest_data = copy.deepcopy(rest_data if rest_data is not None else _blob())
    state.slept = []
    transport = _Transport(responses)
    client = GivTCPRest(base, state, rest_postCommand=transport.post, rest_getData=transport.get)

    async def sleep(seconds):
        """Count the wait instead of taking it."""
        state.slept.append(seconds)

    client.sleep = sleep
    return base, state, transport, client


# name -> (call, endpoint, expected payload, the state that proves it landed, pre-read settle delay)
#
# set_discharge_target is the only one that waits before looking: everything else reads back
# immediately. See its own tests below for the Control-over-raw preference that wait exists for.
WRITE_CASES = {
    "set_charge_target": (lambda c: c.set_charge_target(80), "/setChargeTarget", {"chargeToPercent": 80}, {"control": {"Target_SOC": 80}}, 0),
    "set_charge_rate": (lambda c: c.set_charge_rate(2000), "/setChargeRate", {"chargeRate": 2000}, {"control": {"Battery_Charge_Rate": 2000}}, 0),
    "set_discharge_rate": (lambda c: c.set_discharge_rate(2000), "/setDischargeRate", {"dischargeRate": 2000}, {"control": {"Battery_Discharge_Rate": 2000}}, 0),
    "set_battery_mode": (lambda c: c.set_battery_mode("Timed Export"), "/setBatteryMode", {"mode": "Timed Export"}, {"control": {"Mode": "Timed Export"}}, 0),
    "set_battery_pause_mode": (lambda c: c.set_battery_pause_mode("PauseBoth"), "/setBatteryPauseMode", {"state": "PauseBoth"}, {"control": {"Battery_pause_mode": "PauseBoth"}}, 0),
    "set_reserve": (lambda c: c.set_reserve(20), "/setBatteryReserve", {"reservePercent": 20}, {"control": {"Battery_Power_Reserve": 20}}, 0),
    "enable_charge_target": (lambda c: c.enable_charge_target(True), "/enableChargeTarget", {"state": "enable"}, {"control": {"Enable_Charge_Target": "enable"}}, 0),
    "enable_charge_schedule": (lambda c: c.enable_charge_schedule(True), "/enableChargeSchedule", {"state": "enable"}, {"control": {"Enable_Charge_Schedule": "enable"}}, 0),
    "enable_discharge_schedule": (lambda c: c.enable_discharge_schedule(True), "/enableDischargeSchedule", {"state": "enable"}, {"control": {"Enable_Discharge_Schedule": "enable"}}, 0),
    "set_pause_slot": (lambda c: c.set_pause_slot("01:00:00", "02:00:00"), "/setPauseSlot", {"start": "01:00", "finish": "02:00"}, {"timeslots": {"Battery_pause_start_time_slot": "01:00:00", "Battery_pause_end_time_slot": "02:00:00"}}, 0),
    "set_charge_slot1": (lambda c: c.set_charge_slot1("01:00:00", "02:00:00"), "/setChargeSlot1", {"start": "01:00", "finish": "02:00"}, {"timeslots": {"Charge_start_time_slot_1": "01:00:00", "Charge_end_time_slot_1": "02:00:00"}}, 0),
    "set_discharge_slot1": (lambda c: c.set_discharge_slot1("01:00:00", "02:00:00"), "/setDischargeSlot1", {"start": "01:00", "finish": "02:00"}, {"timeslots": {"Discharge_start_time_slot_1": "01:00:00", "Discharge_end_time_slot_1": "02:00:00"}}, 0),
    "set_discharge_target": (lambda c: c.set_discharge_target(20), "/setDischargeTarget", {"dischargeToPercent": 20, "slot": 1}, {"control": {"Discharge_Target_SOC_1": 20}}, 1),
    # A GivEnergy EMS (#6497): GivTCP routes the slot 1 writes to the EMS's own slots, which it reports under these keys
    "set_ems_charge_slot1": (lambda c: c.set_ems_charge_slot1("01:00:00", "02:00:00"), "/setChargeSlot1", {"start": "01:00", "finish": "02:00"}, {"timeslots": {"EMS_Charge_start_time_slot_1": "01:00:00", "EMS_Charge_end_time_slot_1": "02:00:00"}}, 0),
    "set_ems_export_slot1": (lambda c: c.set_ems_export_slot1("01:00:00", "02:00:00"), "/setExportSlot1", {"start": "01:00", "finish": "02:00"}, {"timeslots": {"Export_start_time_slot_1": "01:00:00", "Export_end_time_slot_1": "02:00:00"}}, 0),
    # Sent without a dischargeToPercent, which would change the slot's target, the EMS's reserve
    "set_ems_discharge_slot1": (lambda c: c.set_ems_discharge_slot1("00:00:00", "23:59:00"), "/setDischargeSlot1", {"start": "00:00", "finish": "23:59"}, {"timeslots": {"EMS_Discharge_start_time_slot_1": "00:00:00", "EMS_Discharge_end_time_slot_1": "23:59:00"}}, 0),
    # Turning off a slot Predbat does not use, one of each kind; the times only again, so its target is left as it was
    "clear_ems_slot charge": (lambda c: c.clear_ems_slot("charge", 2), "/setChargeSlot2", {"start": "00:00", "finish": "00:00"}, {"timeslots": {"EMS_Charge_start_time_slot_2": "00:00:00", "EMS_Charge_end_time_slot_2": "00:00:00"}}, 0),
    "clear_ems_slot discharge": (lambda c: c.clear_ems_slot("discharge", 3), "/setDischargeSlot3", {"start": "00:00", "finish": "00:00"}, {"timeslots": {"EMS_Discharge_start_time_slot_3": "00:00:00", "EMS_Discharge_end_time_slot_3": "00:00:00"}}, 0),
    "clear_ems_slot export": (lambda c: c.clear_ems_slot("export", 2), "/setExportSlot2", {"start": "00:00", "finish": "00:00"}, {"timeslots": {"Export_start_time_slot_2": "00:00:00", "Export_end_time_slot_2": "00:00:00"}}, 0),
    # The EMS's reserve is its discharge slot 1 target, which /setDischargeTarget writes and GivTCP caches under this key
    "set_ems_discharge_target": (lambda c: c.set_ems_discharge_target(20), "/setDischargeTarget", {"dischargeToPercent": 20, "slot": 1}, {"control": {"EMS_Discharge_Target_SOC_1": 20}}, 1),
}


def _expected_sleeps(settle, attempts):
    """The sleeps a write should have taken over `attempts` tries, the last of which may succeed.

    A settling write waits before each read-back and again between attempts; everything else only
    waits between attempts.
    """
    if settle:
        return ([settle, 2] * (attempts - 1)) + [settle]
    return [2] * (attempts - 1)


def test_writes_succeed_when_the_value_reads_back(my_predbat=None):
    """
    Each write posts to its own endpoint with its own payload and confirms against the read-back.

    The endpoint and payload are the part of each method that cannot be checked by any other test:
    a typo in either reaches GivTCP as a silently ignored call, and the read-back then fails for a
    reason that looks like hardware.
    """
    failed = False
    print("**** Testing every REST write posts correctly and verifies its read-back ****")

    for name, (call, endpoint, payload, applied, settle) in WRITE_CASES.items():
        base, state, transport, client = _client([_blob(**applied)])
        result = run_async(call(client))

        if result is not True:
            print("ERROR: {} returned {} for a write that landed".format(name, result))
            failed = True
        if transport.posts != [("http://givtcp:6345" + endpoint, payload)]:
            print("ERROR: {} posted {}, expected one call to {} with {}".format(name, transport.posts, endpoint, payload))
            failed = True
        if state.count_register_writes != 1:
            print("ERROR: {} recorded {} register writes, expected 1".format(name, state.count_register_writes))
            failed = True
        if state.slept != _expected_sleeps(settle, 1):
            print("ERROR: {} slept {} on a write that landed first time, expected {}".format(name, state.slept, _expected_sleeps(settle, 1)))
            failed = True
        if base.status:
            print("ERROR: {} recorded a status on success: {}".format(name, base.status))
            failed = True

    if not failed:
        print("PASS: all {} REST writes post and verify correctly".format(len(WRITE_CASES)))
    return 1 if failed else 0


def test_writes_retry_until_the_value_appears(my_predbat=None):
    """
    A write the inverter has not applied yet is retried, not reported as failed.

    GivTCP acknowledges a POST before the register has necessarily changed, which is the whole
    reason these methods re-read and loop.
    """
    failed = False
    print("**** Testing a REST write retries until the value appears ****")

    for name, (call, endpoint, payload, applied, settle) in WRITE_CASES.items():
        # First read-back still shows the old value, the second shows the write applied
        base, state, transport, client = _client([_blob(), _blob(**applied)])
        result = run_async(call(client))

        if result is not True:
            print("ERROR: {} returned {} for a write that landed on the second look".format(name, result))
            failed = True
        if len(transport.posts) != 2:
            print("ERROR: {} posted {} times, expected 2 (one per retry)".format(name, len(transport.posts)))
            failed = True
        if state.slept != _expected_sleeps(settle, 2):
            print("ERROR: {} slept {}, expected {}".format(name, state.slept, _expected_sleeps(settle, 2)))
            failed = True
        if state.count_register_writes != 1:
            print("ERROR: {} recorded {} register writes, expected 1".format(name, state.count_register_writes))
            failed = True

    if not failed:
        print("PASS: every REST write retries until the read-back agrees")
    return 1 if failed else 0


def test_writes_give_up_and_report_after_the_retry_ladder(my_predbat=None):
    """
    A write that never lands returns False and records an error status, rather than reporting success.

    The caller decides whether to re-issue on the next cycle from this return value, so a write
    silently reported as successful would leave the inverter on the wrong setting until something
    else happened to change it.
    """
    failed = False
    print("**** Testing a REST write that never lands is reported as failed ****")

    for name, (call, endpoint, payload, applied, settle) in WRITE_CASES.items():
        # The read-back never shows the new value
        base, state, transport, client = _client([_blob()])
        result = run_async(call(client))

        if result is not False:
            print("ERROR: {} returned {} for a write that never landed".format(name, result))
            failed = True
        if len(transport.posts) != INVERTER_MAX_RETRY_REST:
            print("ERROR: {} posted {} times, expected {}".format(name, len(transport.posts), INVERTER_MAX_RETRY_REST))
            failed = True
        if state.count_register_writes != 0:
            print("ERROR: {} counted a register write for a write that never landed".format(name))
            failed = True
        if not any(had_errors for _, had_errors in base.status):
            print("ERROR: {} recorded no error status for a failed write, got {}".format(name, base.status))
            failed = True

    if not failed:
        print("PASS: every REST write gives up and reports after the retry ladder")
    return 1 if failed else 0


def test_read_data_retries_a_bad_response_then_gives_up(my_predbat=None):
    """
    read_data retries a response with no Control block, then reports the read as skipped.

    A GivTCP that is still starting up answers with something that is not a status, and treating
    that as data would publish an inverter's worth of missing fields as though they were real.
    """
    failed = False
    print("**** Testing read_data's retry ladder ****")

    # Succeeds first time
    base, state, transport, client = _client([_blob()])
    if run_async(client.read_data()) is None:
        print("ERROR: read_data returned None for a valid response")
        failed = True
    if state.slept:
        print("ERROR: read_data slept {} on a first-time success".format(state.slept))
        failed = True

    # A junk response is retried, and the delays lengthen after the first
    base, state, transport, client = _client([{"nonsense": True}, _blob()])
    if run_async(client.read_data()) is None:
        print("ERROR: read_data returned None when the retry succeeded")
        failed = True
    if state.slept != [20]:
        print("ERROR: read_data slept {}, expected a single 20s first delay".format(state.slept))
        failed = True

    # Never valid: gives up after the ladder and records an error
    base, state, transport, client = _client([{"nonsense": True}])
    if run_async(client.read_data()) is not None:
        print("ERROR: read_data returned data for a response that never had a Control block")
        failed = True
    if state.slept != [20] + [40] * (INVERTER_MAX_RETRY_REST - 1):
        print("ERROR: read_data slept {}, expected 20s then 40s per further retry".format(state.slept))
        failed = True
    if not any(had_errors for _, had_errors in base.status):
        print("ERROR: read_data recorded no error status after exhausting its retries")
        failed = True

    # retry=False takes one attempt only - run_all uses this, inside the write loop
    base, state, transport, client = _client([{"nonsense": True}])
    if run_async(client.read_data(api="runAll", retry=False)) is not None:
        print("ERROR: read_data(retry=False) returned data for a junk response")
        failed = True
    if len(transport.gets) != 1 or state.slept:
        print("ERROR: read_data(retry=False) made {} gets and slept {}, expected one attempt and no sleep".format(len(transport.gets), state.slept))
        failed = True

    if not failed:
        print("PASS: read_data retries, backs off and gives up correctly")
    return 1 if failed else 0


def test_run_all_keeps_the_previous_snapshot_when_the_read_fails(my_predbat=None):
    """
    run_all falls back to the snapshot it was given rather than returning None.

    Every write loop assigns its result straight back to inverter.rest_data, so a None here would
    replace a good snapshot with nothing and make the very next comparison raise instead of retry.
    """
    failed = False
    print("**** Testing run_all's fallback ****")

    previous = _blob(control={"Target_SOC": 42})
    base, state, transport, client = _client([{"nonsense": True}])
    result = run_async(client.run_all(previous))
    if result is not previous:
        print("ERROR: run_all returned {} instead of the previous snapshot".format(result))
        failed = True

    base, state, transport, client = _client([_blob(control={"Target_SOC": 77})])
    result = run_async(client.run_all(previous))
    if result["Control"]["Target_SOC"] != 77:
        print("ERROR: run_all did not return the fresh snapshot, got Target_SOC {}".format(result["Control"]["Target_SOC"]))
        failed = True

    if not failed:
        print("PASS: run_all keeps the previous snapshot when the read fails")
    return 1 if failed else 0


def test_transport_failures_are_contained(my_predbat=None):
    """
    A POST that raises returns None instead of propagating, and a failed GET reads as no data.

    GivTCP is a local network service that can disappear mid-cycle; an exception escaping here
    would take down the whole update rather than one write.
    """
    failed = False
    print("**** Testing the REST transport contains its failures ****")

    base = _RestBase()
    state = InverterRestState(id=0, rest_api="http://givtcp:6345")
    state.rest_data = _blob()
    client = GivTCPRest(base, state)

    class _BoomSession:
        """Stands in for the HTTP helper, refusing every call the way an unreachable host does."""

        @staticmethod
        def post(url, json=None, timeout=None):
            """Raise as the helper does when the host is unreachable."""
            raise OSError("connection refused")

        @staticmethod
        def get(url, timeout=None):
            """Raise as the helper does when the host is unreachable."""
            raise OSError("connection refused")

    import givtcp_rest

    original = givtcp_rest.async_http_request
    givtcp_rest.async_http_request = _transport(_BoomSession)
    try:
        if run_async(client.post_command("http://givtcp:6345/setChargeRate", json={"chargeRate": 1})) is not None:
            print("ERROR: post_command returned a response when the POST raised")
            failed = True
        if run_async(client.get_data("http://givtcp:6345/readData")) is not None:
            print("ERROR: get_data returned data when the GET raised")
            failed = True
    finally:
        givtcp_rest.async_http_request = original

    if not any("failed" in message or "Exception" in message for message in base.logs):
        print("ERROR: transport failures were not logged, got {}".format(base.logs))
        failed = True

    if not failed:
        print("PASS: transport failures are contained and logged")
    return 1 if failed else 0


def test_window_times_need_a_snapshot(my_predbat=None):
    """The window readers return None before any status has been read, and parsed times after."""
    failed = False
    print("**** Testing the charge/export window readers ****")

    base, state, transport, client = _client([_blob()], rest_data=None)
    state.rest_data = None
    if client.charge_window_times() is not None or client.discharge_window_times() is not None:
        print("ERROR: window readers returned a value with no snapshot")
        failed = True

    state.rest_data = _blob(timeslots={"Charge_start_time_slot_1": "01:30:00", "Charge_end_time_slot_1": "04:00:00", "Discharge_start_time_slot_1": "16:00:00", "Discharge_end_time_slot_1": "19:00:00"})
    start, end = client.charge_window_times()
    if start.hour != 1 or start.minute != 30 or end.hour != 4:
        print("ERROR: charge window parsed as {} - {}".format(start, end))
        failed = True
    start, end = client.discharge_window_times()
    if start.hour != 16 or end.hour != 19:
        print("ERROR: export window parsed as {} - {}".format(start, end))
        failed = True

    if not failed:
        print("PASS: window readers need a snapshot and parse it correctly")
    return 1 if failed else 0


def test_export_target_prefers_control_over_a_stale_raw(my_predbat=None):
    """
    The export target is confirmed from Control first, falling back to raw.invertor (#4517/#4421).

    GivTCP updates Control.Discharge_Target_SOC_1 synchronously when it accepts the write, but
    raw.invertor.discharge_target_soc_1 only refreshes on its separate background poll. Reading raw
    alone made the write look unapplied on hardware where that field never caught up, so the caller
    re-issued it every cycle forever. The settle sleep before the read exists for the much smaller
    residual gap and is asserted here so it cannot be dropped silently.
    """
    failed = False
    print("**** Testing the export target's Control-over-raw preference ****")

    # Control has the new value, raw is still stale - this is the #4517 case
    base, state, transport, client = _client([_blob(control={"Discharge_Target_SOC_1": 20}, raw={"discharge_target_soc_1": 0})])
    if run_async(client.set_discharge_target(20)) is not True:
        print("ERROR: a write confirmed by Control was reported as failed because raw was stale")
        failed = True
    if state.slept != [1]:
        print("ERROR: expected a single 1s settle before the read-back, got {}".format(state.slept))
        failed = True

    # Control does not carry the key at all - raw is the fallback
    blob = _blob(raw={"discharge_target_soc_1": 20})
    del blob["Control"]["Discharge_Target_SOC_1"]
    base, state, transport, client = _client([blob])
    if run_async(client.set_discharge_target(20)) is not True:
        print("ERROR: a write confirmed by raw.invertor was reported as failed when Control had no key")
        failed = True

    # GivTCP reports these as strings; comparing without coercion never matches the int target
    base, state, transport, client = _client([_blob(control={"Discharge_Target_SOC_1": "20"}, raw={"discharge_target_soc_1": "20"})])
    if run_async(client.set_discharge_target(20)) is not True:
        print("ERROR: a string read-back of the target was not coerced and never matched")
        failed = True

    # A value that is neither numeric nor present is not mistaken for a match
    base, state, transport, client = _client([_blob(control={"Discharge_Target_SOC_1": "unavailable"}, raw={"discharge_target_soc_1": None})])
    if run_async(client.set_discharge_target(20)) is not False:
        print("ERROR: an unreadable target was treated as a successful write")
        failed = True

    # GivTCP writes an EMS's discharge target from 3.6.12, compared numerically, not as text
    for version, writable in (("3.6.12", True), ("3.7.0", True), ("3.10.0", True), ("4.0.0", True), ("3.6.11", False), ("3.5.9", False), ("2.4.0", False), ("3.6", False), ("Unknown", False), (None, False)):
        base, state, transport, client = _client([_blob()])
        state.rest_data = {"Stats": {"GivTCP_Version": version}}
        if client.ems_reserve_writable is not writable:
            print("ERROR: GivTCP {} ems_reserve_writable is {}, expected {}".format(version, client.ems_reserve_writable, writable))
            failed = True

    # An EMS has no raw register of its own: an inverter's raw target that happens to match does not confirm the EMS write
    base, state, transport, client = _client([_blob(control={"EMS_Discharge_Target_SOC_1": 7}, raw={"discharge_target_soc_1": 20})])
    if run_async(client.set_ems_discharge_target(20)) is not False:
        print("ERROR: an EMS discharge target write was confirmed by the inverter's raw register")
        failed = True

    if not failed:
        print("PASS: the export target prefers Control, falls back to raw, and coerces strings")
    return 1 if failed else 0


def test_ems_recognised_by_type_or_by_its_slots(my_predbat=None):
    """
    An endpoint is an EMS by its Invertor_Type or, should GivTCP label it otherwise, by the EMS charge slots it reports (#6497).

    Taken for an inverter, its slots and controls would be published and written as an inverter's.
    """
    failed = False
    print("**** Testing an EMS is recognised by its type or by its slots ****")
    ems_slots = {"EMS_Charge_start_time_slot_1": "04:00:00"}
    for name, invertor_type, timeslots, expected in (("type", "Ems", None, True), ("slots", "Gen 3", ems_slots, True), ("slots, no type", None, ems_slots, True), ("inverter", "Gen 3", None, False)):
        blob = _blob(timeslots=timeslots)
        if invertor_type is not None:
            blob["Invertor_Details"]["Invertor_Type"] = invertor_type
        _, _, _, client = _client([blob], rest_data=blob)
        if client.is_ems() is not expected:
            print("ERROR: {}: is_ems() is {}, expected {} (type {!r})".format(name, client.is_ems(), expected, client.inverter_type()))
            failed = True

    if not failed:
        print("PASS: an EMS is recognised by its type or by its slots")
    return 1 if failed else 0


def test_readers_return_nothing_without_a_snapshot(my_predbat=None):
    """
    Every reader answers None/False before the first status read, rather than raising.

    Inverter and GivTCPComponent both call these on a cycle that may run before GivTCP has
    answered - on a fresh start, or after a poll failure left rest_data unset - and each one
    documents that "not read yet" is a state callers already handle.
    """
    failed = False
    print("**** Testing every reader copes with no snapshot ****")

    base, state, transport, client = _client([_blob()])
    state.rest_data = None

    none_readers = [
        "charge_enable_time",
        "charge_target_enabled",
        "discharge_enable_time",
        "pause_mode_supported",
        "pause_slots_supported",
        "soc_kwh",
        "target_soc",
    ]
    for name in none_readers:
        value = getattr(client, name)
        if value is not None:
            print("ERROR: {} returned {} with no snapshot, expected None".format(name, value))
            failed = True

    none_methods = ["power_readings", "battery_temperature", "battery_soh", "nominal_capacity", "battery_capacity_kwh", "max_battery_rate", "read_discharge_target"]
    for name in none_methods:
        value = getattr(client, name)()
        if value is not None:
            print("ERROR: {}() returned {} with no snapshot, expected None".format(name, value))
            failed = True

    if client.inverter_details() != {}:
        print("ERROR: inverter_details() returned {} with no snapshot, expected an empty dict".format(client.inverter_details()))
        failed = True
    if client.in_calibration() is not False:
        print("ERROR: in_calibration() returned {} with no snapshot, expected False".format(client.in_calibration()))
        failed = True
    # The version fields are what the component logs at discovery, so they must read as unknown
    for name in ("givtcp_version", "firmware_version", "serial_number"):
        if getattr(client, name) != "Unknown":
            print("ERROR: {} returned {} with no snapshot, expected 'Unknown'".format(name, getattr(client, name)))
            failed = True
    if client.rest_v3 is not False:
        print("ERROR: rest_v3 was True with no snapshot")
        failed = True

    # And with a snapshot they read it, so the None above is the absence of data not a broken reader
    state.rest_data = _blob(control={"Target_SOC": 88})
    if client.target_soc != 88.0:
        print("ERROR: target_soc read {} from a snapshot, expected 88.0".format(client.target_soc))
        failed = True
    if client.serial_number != "CE1234G567":
        print("ERROR: serial_number read {} from a snapshot".format(client.serial_number))
        failed = True

    if not failed:
        print("PASS: every reader copes with no snapshot and reads one when present")
    return 1 if failed else 0


def test_reader_edge_cases(my_predbat=None):
    """
    The branches a well-formed GivTCP response never reaches.

    Every one of these is a shape some real install has produced: a boolean where the schema says
    string, a key present but null, a temperature nested one level deeper on v3, a module with a
    non-numeric capacity. They are cheap to get wrong and, being fallbacks, silent when they are.
    """
    failed = False
    print("**** Testing the readers' edge branches ****")

    base, state, transport, client = _client([_blob()])

    def check(what, got, expected):
        """Compare one reading against what it should be."""
        nonlocal failed
        if got != expected:
            print("ERROR: {} read {}, expected {}".format(what, got, expected))
            failed = True

    # A non-string Enable_Charge_Target (some builds report a real boolean)
    state.rest_data = _blob(control={"Enable_Charge_Target": 1})
    check("charge_target_enabled from an int", client.charge_target_enabled, True)

    # Keys present but null - "reported as nothing" is not "reported as off"
    state.rest_data = _blob(control={"Enable_Discharge_Schedule": None})
    check("discharge_enable_time from a null", client.discharge_enable_time, None)

    state.rest_data = _blob()
    state.rest_data["Power"] = {"Power": {}}
    check("soc_kwh with no SOC_kWh", client.soc_kwh, None)

    state.rest_data = _blob(control={"Target_SOC": "unavailable"})
    check("target_soc from an unparseable value", client.target_soc, None)

    # v3 reports nominal capacity in kWh already; v2 reports Ah and needs the 51.2V scaling
    state.rest_data = _blob(raw={"battery_nominal_capacity": 9.52})
    check("nominal_capacity on v3", client.nominal_capacity(), 9.52)
    state.rest_data = _blob(raw={"battery_nominal_capacity": 186.0})
    state.rest_data["Stats"]["GivTCP_Version"] = "2.4.0"
    check("nominal_capacity on v2", client.nominal_capacity(), 186.0 / 19.53125)

    # v3 nests the pack temperature one level down, under a stack
    state.rest_data = _blob()
    state.rest_data["Battery_Details"] = {"Battery_Stack_1": {"DF2234G370": {"Battery_Temperature": 24.0}, "DF2234G371": {"Battery_Temperature": 26.0}}}
    check("battery_temperature from a v3 stack", client.battery_temperature(), 25.0)

    # A module whose capacity will not parse is skipped, not counted as zero
    state.rest_data = _blob()
    state.rest_data["Battery_Details"] = {"A": {"Battery_Capacity": "bad", "Battery_Design_Capacity": 186.0}, "B": {"Battery_Capacity": 186.0, "Battery_Design_Capacity": 186.0}}
    check("battery_soh skipping a bad module", client.battery_soh(), 1.0)

    # read_discharge_target with neither field usable
    state.rest_data = _blob(control={"Discharge_Target_SOC_1": "unavailable"}, raw={"discharge_target_soc_1": "unavailable"})
    check("read_discharge_target with nothing readable", client.read_discharge_target(), None)

    # Already at the requested state: no POST at all
    state.rest_data = _blob(control={"Enable_Charge_Target": "enable"})
    if run_async(client.enable_charge_target(True)) is not True:
        print("ERROR: enable_charge_target did not report success when already enabled")
        failed = True
    if transport.posts:
        print("ERROR: enable_charge_target posted {} when the register already matched".format(transport.posts))
        failed = True

    if not failed:
        print("PASS: the readers' edge branches behave")
    return 1 if failed else 0


def test_transport_success_paths(my_predbat=None):
    """
    post_command returns the response and get_data decodes JSON only on a 200.

    These are the real HTTP helper calls, which every other test replaces with an injected transport -
    so without this the only exercised path through them is the exception handler.
    """
    failed = False
    print("**** Testing the real transport's success and non-200 paths ****")

    base = _RestBase()
    state = InverterRestState(id=0, rest_api="http://givtcp:6345")
    state.rest_data = _blob()
    client = GivTCPRest(base, state)

    class _Fake:
        """Stands in for the HTTP helper, returning a scripted status code."""

        def __init__(self, status_code):
            self.status_code = status_code

        def post(self, url, json=None, timeout=None):
            """Return self as the response object."""
            return self

        def get(self, url, timeout=None):
            """Return self as the response object."""
            return self

        def json(self):
            """Decode as a status blob."""
            return {"Control": {"ok": True}}

    import givtcp_rest

    original = givtcp_rest.async_http_request
    try:
        givtcp_rest.async_http_request = _transport(_Fake(200))
        response = run_async(client.post_command("http://givtcp:6345/setChargeRate", json={"chargeRate": 1}))
        if response is None or response.status_code != 200:
            print("ERROR: post_command did not return the response on success")
            failed = True
        if run_async(client.get_data("http://givtcp:6345/readData")) != {"Control": {"ok": True}}:
            print("ERROR: get_data did not decode the JSON of a 200 response")
            failed = True

        # A non-200 is not data, however well-formed its body
        givtcp_rest.async_http_request = _transport(_Fake(503))
        if run_async(client.get_data("http://givtcp:6345/readData")) is not None:
            print("ERROR: get_data returned a body from a non-200 response")
            failed = True
    finally:
        givtcp_rest.async_http_request = original

    if not failed:
        print("PASS: the real transport returns responses and rejects non-200")
    return 1 if failed else 0


def _captured(name):
    """A captured /readData response from coverage/cases. Callers mutate their own copy."""
    with open("cases/{}.json".format(name), "r") as handle:
        return json.load(handle)


def test_inverter_details_prefers_named_blocks(my_predbat=None):
    """
    Invertor_Details and the raw-serial key still win when another details-shaped block is present.

    The fallback scans every top-level dict. It must not run once either of the existing lookups
    has already named a block, or a second Invertor_Serial_Number anywhere in the snapshot would
    make a previously valid v2 or v3 capture look ambiguous and return {}.
    """
    failed = False
    print("**** Testing named inverter details keep precedence over other candidate blocks ****")

    def check(what, got, expected):
        """Compare one details result against the block the named lookup should have returned."""
        nonlocal failed
        if got is not expected:
            print("ERROR: {} resolved {!r}, expected the named block".format(what, got if not isinstance(got, dict) else got.get("Invertor_Serial_Number")))
            failed = True

    v2 = _captured("rest_v2")
    v2["Unrelated"] = {"Invertor_Serial_Number": "ZZ9999", "Invertor_Time": "2000-01-01T00:00:00+00:00", "Battery_Capacity_kWh": 1.0}
    _base, state, _transport, client = _client([v2], rest_data=v2)
    check("v2 Invertor_Details", client.inverter_details(), state.rest_data["Invertor_Details"])
    if client.inverter_time() != "2024-12-30T15:32:38+00:00" or client.battery_capacity_kwh() == 1.0:
        print("ERROR: v2 readers did not stay on Invertor_Details, time {} capacity {}".format(client.inverter_time(), client.battery_capacity_kwh()))
        failed = True

    v3 = _captured("rest_v3")
    v3["Unrelated"] = {"Invertor_Serial_Number": "ZZ9999", "Invertor_Time": "2000-01-01T00:00:00+00:00", "Battery_Capacity_kWh": 1.0}
    _base, state, _transport, client = _client([v3], rest_data=v3)
    check("v3 raw serial", client.inverter_details(), state.rest_data["EA2303G082"])
    if client.inverter_time() != "2024-12-30T13:07:22+00:00" or client.battery_capacity_kwh() == 1.0:
        print("ERROR: v3 readers did not stay on the raw-serial block, time {} capacity {}".format(client.inverter_time(), client.battery_capacity_kwh()))
        failed = True

    if not failed:
        print("PASS: named inverter details keep precedence over other candidate blocks")
    return 1 if failed else 0


def test_inverter_details_recovers_a_unique_block_when_the_raw_serial_fails(my_predbat=None):
    """
    A null, missing or unmatched raw serial still resolves the one block that names its serial.

    That is the #5334 gateway shape: the top-level details dict is intact, but
    raw.invertor.serial_number cannot be used as its key. Clock and capacity have to come
    back off that block, because those readers have no other source.
    """
    failed = False
    print("**** Testing a unique details block is recovered when the raw serial cannot name it ****")

    cases = ("null", "missing", "unmatched")
    for label in cases:
        data = _captured("rest_v3")
        invertor = data["raw"]["invertor"]
        if label == "null":
            invertor["serial_number"] = None
        elif label == "missing":
            del invertor["serial_number"]
        else:
            # Present, but not the key of the details block, so the raw-serial lookup misses.
            invertor["serial_number"] = "ZZ9999"
        _base, state, _transport, client = _client([data], rest_data=data)
        try:
            details = client.inverter_details()
        except Exception as exc:
            print("ERROR: {} raw serial raised {}".format(label, exc))
            failed = True
            continue
        if details is not state.rest_data["EA2303G082"]:
            print("ERROR: {} raw serial resolved {!r}, expected the EA2303G082 block".format(label, details if not isinstance(details, dict) else details.get("Invertor_Serial_Number")))
            failed = True
            continue
        if client.inverter_time() != "2024-12-30T13:07:22+00:00":
            print("ERROR: {} raw serial clock was {!r}".format(label, client.inverter_time()))
            failed = True
        if client.battery_capacity_kwh() != 9.52:
            print("ERROR: {} raw serial capacity was {!r}".format(label, client.battery_capacity_kwh()))
            failed = True
        if client.max_battery_rate() != 3600:
            print("ERROR: {} raw serial max battery rate was {!r}".format(label, client.max_battery_rate()))
            failed = True
        if client.inverter_type() != "Gen2 Hybrid":
            print("ERROR: {} raw serial model was {!r}".format(label, client.inverter_type()))
            failed = True

    if not failed:
        print("PASS: a unique details block is recovered when the raw serial cannot name it")
    return 1 if failed else 0


def test_inverter_details_rejects_ambiguous_candidates(my_predbat=None):
    """
    The fallback accepts one clear block and refuses to guess.

    Scalars and lists are not candidates, even when a list holds a dict that looks like details.
    No candidate, two serials, and two time blocks all return {}. Two serials must not then
    fall through to a lone time block.
    """
    failed = False
    print("**** Testing ambiguous inverter details are refused and a single time block is kept ****")

    def resolve(blob):
        """Read inverter_details() for one synthetic snapshot, recording a raise as a failure.

        The client deep-copies the snapshot, so identity is checked against that copy.
        """
        nonlocal failed
        _base, state, _transport, client = _client([blob], rest_data=blob)
        try:
            return client.inverter_details(), state.rest_data
        except Exception as exc:
            print("ERROR: inverter_details() raised {}: {}".format(type(exc).__name__, exc))
            failed = True
            return None, None

    only_time = {
        "count": 4,
        "label": "ignored",
        "flags": [{"Invertor_Serial_Number": "NESTED", "Invertor_Time": "1999-01-01T00:00:00+00:00", "Battery_Capacity_kWh": 1.0}],
        "Control": {"Mode": "Eco"},
        "raw": {"invertor": {"serial_number": None}},
        "OnlyClock": {"Invertor_Time": "2024-12-30T13:07:22+00:00", "Battery_Capacity_kWh": 8.25},
    }
    got, data = resolve(only_time)
    if data is None or got is not data["OnlyClock"]:
        print("ERROR: the only Invertor_Time dict was not used, got {!r}".format(None if not isinstance(got, dict) else got.get("Battery_Capacity_kWh")))
        failed = True

    # An empty serial is not a serial, so the remaining time dict is still the one candidate.
    blank_serial = {
        "Blank": {"Invertor_Serial_Number": "", "Battery_Capacity_kWh": 1.0},
        "OnlyClock": {"Invertor_Serial_Number": None, "Invertor_Time": "2024-12-30T13:07:22+00:00", "Battery_Capacity_kWh": 8.25},
        "raw": {"invertor": {}},
    }
    got, data = resolve(blank_serial)
    if data is None or got is not data["OnlyClock"]:
        print("ERROR: an empty serial was treated as identifying a block, got {!r}".format(got))
        failed = True

    # One real serial wins even when another dict only has a clock.
    one_serial = {
        "Named": {"Invertor_Serial_Number": "EA2303G082", "Invertor_Time": "2024-12-30T13:07:22+00:00", "Battery_Capacity_kWh": 9.52},
        "ClockOnly": {"Invertor_Time": "1999-01-01T00:00:00+00:00", "Battery_Capacity_kWh": 1.0},
    }
    got, data = resolve(one_serial)
    if data is None or got is not data["Named"]:
        print("ERROR: the unique serial block lost to a time-only block, got {!r}".format(got))
        failed = True

    none = {"count": 1, "flags": [{"Invertor_Time": "2024-12-30T13:07:22+00:00", "Invertor_Serial_Number": "HIDDEN"}], "Control": {"Mode": "Eco"}}
    got, _data = resolve(none)
    if got != {}:
        print("ERROR: a snapshot with no top-level details dict did not return {{}}")
        failed = True

    ambiguous_serial = {
        "A": {"Invertor_Serial_Number": "AAA", "Invertor_Time": "2024-01-01T00:00:00+00:00", "Battery_Capacity_kWh": 1.0},
        "B": {"Invertor_Serial_Number": "BBB", "Invertor_Time": "2024-06-01T00:00:00+00:00", "Battery_Capacity_kWh": 2.0},
        "C": {"Invertor_Time": "2024-12-30T13:07:22+00:00", "Battery_Capacity_kWh": 9.52},
    }
    got, _data = resolve(ambiguous_serial)
    if got != {}:
        print("ERROR: two serial blocks fell through or picked one")
        failed = True

    ambiguous_time = {
        "A": {"Invertor_Time": "2024-01-01T00:00:00+00:00", "Battery_Capacity_kWh": 1.0},
        "B": {"Invertor_Time": "2024-06-01T00:00:00+00:00", "Battery_Capacity_kWh": 2.0},
        "count": 2,
        "flags": [1],
    }
    got, _data = resolve(ambiguous_time)
    if got != {}:
        print("ERROR: two Invertor_Time blocks were not refused")
        failed = True

    if not failed:
        print("PASS: ambiguous inverter details are refused and a single time block is kept")
    return 1 if failed else 0




def test_get_data_rejects_a_200_that_is_not_json(my_predbat=None):
    """
    A 200 whose body is not a JSON object is a failed read, not an exception (#2828).

    GivTCP can answer 200 with an empty body while it is still starting up, and a proxy can answer
    with an error page or a bare value. get_data must return None so read_data retries and then
    falls back, rather than the error escaping GivTCPComponent.run() and cutting the poll short.
    """
    failed = False
    print("**** Testing a 200 response whose body is not a JSON object ****")

    import json
    from http_sync import HttpJSONDecodeError
    import givtcp_rest

    class _Body:
        """Stands in for the HTTP helper, answering 200 with a fixed body."""

        status_code = 200

        def __init__(self, text):
            self.text = text

        def get(self, url, timeout=None):
            """Return self as the response object."""
            return self

        def json(self):
            """Decode the body as the helper's response does, raising HttpJSONDecodeError on bad input."""
            try:
                return json.loads(self.text)
            except ValueError as e:
                raise HttpJSONDecodeError(str(e))

    original = givtcp_rest.async_http_request
    try:
        for text, expect_log in [("", "not JSON"), ("<html>502 Bad Gateway</html>", "502 Bad Gateway"), ("503", "not an object")]:
            base = _RestBase()
            client = GivTCPRest(base, InverterRestState(id=0, rest_api="http://givtcp:6345"))
            givtcp_rest.async_http_request = _transport(_Body(text))
            try:
                result = run_async(client.get_data("http://givtcp:6345/readData"))
            except (ValueError, TypeError) as e:
                print("ERROR: get_data raised on body {!r}: {}".format(text, e))
                failed = True
                continue
            if result is not None:
                print("ERROR: get_data returned {!r} for body {!r}".format(result, text))
                failed = True
            if not any(expect_log in line for line in base.logs):
                print("ERROR: get_data did not log {!r} for body {!r}: {}".format(expect_log, text, base.logs))
                failed = True
    finally:
        givtcp_rest.async_http_request = original

    if not failed:
        print("PASS: a 200 that is not a JSON object is a failed read")
    return 1 if failed else 0

def test_requests_use_the_owners_session_and_waits_yield(my_predbat=None):
    """
    The client makes its requests on the session its owner supplies, and waits without blocking.

    GivTCPComponent supplies one long-lived session of its own, so a host or test that replaces
    the component's sessions sees these requests too, and each one reuses the connection. The waits between retries run on the component's
    event loop, so they must be asyncio sleeps: a blocking one would stall every other component
    sharing that loop for up to 40 seconds.
    """
    failed = False
    print("**** Testing the client's session hand-off and non-blocking wait ****")

    import asyncio
    import givtcp_rest

    shared = object()
    asked = []

    def supply():
        """Stands in for GivTCPComponent's shared session, asked for afresh on every request."""
        asked.append(1)
        return shared

    seen = []

    class _Fake:
        """Answers every request with a 200 status blob."""

        status_code = 200

        @staticmethod
        def json():
            """Decode as a status blob."""
            return {"Control": {}}

    async def request(method, url, **kwargs):
        """Record what the client asked the helper for."""
        seen.append((method, url, kwargs))
        return _Fake()

    base = _RestBase()
    client = GivTCPRest(base, InverterRestState(id=0, rest_api="http://givtcp:6345"), http_session=supply)
    original = givtcp_rest.async_http_request
    givtcp_rest.async_http_request = request
    try:
        run_async(client.get_data("http://givtcp:6345/readData"))
        run_async(client.post_command("http://givtcp:6345/setChargeRate", json={"chargeRate": 1}))
    finally:
        givtcp_rest.async_http_request = original
    if [method for method, _, _ in seen] != ["GET", "POST"]:
        print("ERROR: expected one GET and one POST through the helper, got {}".format(seen))
        failed = True
    for method, url, kwargs in seen:
        if kwargs.get("session") is not shared:
            print("ERROR: {} {} did not use the owner's session: {}".format(method, url, kwargs))
            failed = True
        if kwargs.get("timeout") != INVERTER_REST_TIMEOUT:
            print("ERROR: {} {} had timeout {}, expected {}".format(method, url, kwargs.get("timeout"), INVERTER_REST_TIMEOUT))
            failed = True

    if len(asked) != 2:
        print("ERROR: the owner was asked for its session {} times, expected once per request".format(len(asked)))
        failed = True

    # With no owner (a client built on its own) the helper is left to make its own session
    seen.clear()
    lone = GivTCPRest(base, InverterRestState(id=0, rest_api="http://givtcp:6345"))
    givtcp_rest.async_http_request = request
    try:
        run_async(lone.get_data("http://givtcp:6345/readData"))
    finally:
        givtcp_rest.async_http_request = original
    if len(seen) != 1 or seen[0][2].get("session") is not None:
        print("ERROR: a client with no owner passed a session: {}".format(seen))
        failed = True

    waited = []

    async def fake_sleep(seconds):
        """Record the asyncio sleep instead of taking it."""
        waited.append(seconds)

    original_sleep = asyncio.sleep
    asyncio.sleep = fake_sleep
    try:
        run_async(client.sleep(7))
    finally:
        asyncio.sleep = original_sleep
    if waited != [7]:
        print("ERROR: sleep(7) made asyncio sleeps {}, expected [7]".format(waited))
        failed = True

    if not failed:
        print("PASS: requests use the owner's sessions and waits are asyncio sleeps")
    return 1 if failed else 0


def test_last_updated_and_gateway_aio_serials(my_predbat=None):
    """last_updated() parses Stats.Last_Updated_Time; gateway_aio_serials() lists a Gateway's AIOs and nothing for an inverter."""
    print("**** Testing last_updated and gateway_aio_serials ****")
    _, state, _, client = _client([_blob()])
    state.rest_data = {"Stats": {"Last_Updated_Time": "2026-12-04T08:00:00+00:00"}}
    assert client.last_updated() == datetime(2026, 12, 4, 8, 0, tzinfo=timezone.utc), client.last_updated()
    for data in ({}, {"Stats": {"Last_Updated_Time": "garbage"}}, None):
        state.rest_data = data
        assert client.last_updated() is None, data
    state.rest_data = {"Invertor_Details": {"Invertor_Type": "Gateway"}, "Inverters": {"AIO_1": {"AIO_1_Serial_Number": "AA111111"}, "AIO_2": {"AIO_2_Serial_Number": "BB222222"}, "AIO_3": {"AIO_3_Serial_Number": ""}}}
    assert client.gateway_aio_serials() == ["AA111111", "BB222222"], client.gateway_aio_serials()
    state.rest_data = {"Invertor_Details": {"Invertor_Type": "All_in_one"}, "Inverters": {"AIO_1": {"AIO_1_Serial_Number": "AA111111"}}}
    assert client.gateway_aio_serials() == [], client.gateway_aio_serials()
    # The AIO count comes from the Gateway's own details, which GivTCP always writes; the AIO sections only appear once
    # each AIO has charged that day (GivTCP processGatewayInfo())
    state.rest_data = {"Invertor_Details": {"Invertor_Type": "Gateway", "Parallel_Total_AIO_Number": 2}}
    assert client.is_gateway() and client.gateway_aio_count() == 2 and client.gateway_aio_serials() == [], (client.gateway_aio_count(), client.gateway_aio_serials())
    state.rest_data = {"Invertor_Details": {"Invertor_Type": "Gateway"}}
    assert client.is_gateway() and client.gateway_aio_count() is None
    # Without the Gateway type an AIO section says nothing: no fallback guesses a Gateway from it
    state.rest_data = {"Inverters": {"AIO_1": {"AIO_1_Serial_Number": "AA111111"}}}
    assert not client.is_gateway() and client.gateway_aio_serials() == [] and client.gateway_aio_count() is None
    state.rest_data = None
    assert client.gateway_aio_serials() == []
    print("PASS: last_updated and gateway_aio_serials")
    return 0


class _RefusingTransport(_Transport):
    """A transport whose POSTs never reach GivTCP: post_command() returns None, as it does on a connection failure."""

    async def post(self, url, json=None):
        """Record the POST and report no response."""
        self.posts.append((url, json))
        return None


def test_ems_charge_target_goes_with_the_charge_slot(my_predbat=None):
    """
    An EMS's charge target is written through /setChargeSlot1 with the window unchanged, not /setChargeTarget (#6497).

    GivTCP refuses /setChargeTarget on an EMS, and does not update its cached EMS_Charge_Target_SOC_1 when the slot
    write sets the target, so a POST GivTCP accepted counts as made and the snapshot takes the target. A POST that
    never reached GivTCP, with no read-back showing the target, is retried and reported; with no window read yet there
    is nothing to send the target with, so nothing is posted.
    """
    failed = False
    print("**** Testing the EMS charge target is written with the charge slot ****")

    def ems():
        """A fresh EMS snapshot: a scripted read-back is the very dict the write then updates, so each case needs its own."""
        return _blob(timeslots={"EMS_Charge_start_time_slot_1": "04:00:00", "EMS_Charge_end_time_slot_1": "07:00:00"}, control={"EMS_Charge_Target_SOC_1": 100})

    base, state, transport, client = _client([ems()], rest_data=ems())
    result = run_async(client.set_ems_charge_target(80))
    if result is not True:
        print("ERROR: an accepted EMS charge target write returned {}".format(result))
        failed = True
    if transport.posts != [("http://givtcp:6345/setChargeSlot1", {"start": "04:00", "finish": "07:00", "chargeToPercent": 80})]:
        print("ERROR: EMS charge target posted {}, expected the charge slot 1 window with chargeToPercent".format(transport.posts))
        failed = True
    if state.rest_data["Control"]["EMS_Charge_Target_SOC_1"] != 80 or state.count_register_writes != 1:
        print("ERROR: EMS charge target left the snapshot at {} with {} writes counted".format(state.rest_data["Control"]["EMS_Charge_Target_SOC_1"], state.count_register_writes))
        failed = True

    base, state, _, client = _client([ems()], rest_data=ems())
    transport = _RefusingTransport([ems()])
    client.post_command, client.get_data = transport.post, transport.get
    if run_async(client.set_ems_charge_target(80)) is not False or len(transport.posts) != INVERTER_MAX_RETRY_REST or not any(had_errors for _, had_errors in base.status):
        print("ERROR: an EMS charge target that never reached GivTCP was not retried and reported: posts {}, status {}".format(transport.posts, base.status))
        failed = True

    base, state, transport, client = _client([_blob()], rest_data=_blob())
    if run_async(client.set_ems_charge_target(80)) is not False or transport.posts:
        print("ERROR: an EMS charge target with no window read yet posted {}".format(transport.posts))
        failed = True

    # GivTCP answers a write it could not make with a 200 and a failure in its result text: that is no write
    base, state, transport, client = _client([ems()], rest_data=ems())
    refused = _JsonResponse({"result": "Setting Charge Slot 1 failed: timeout"})

    async def post_refused(url, json=None):
        """Record the POST and answer 200 with a failure result."""
        transport.posts.append((url, json))
        return refused

    client.post_command = post_refused
    if run_async(client.set_ems_charge_target(80)) is not False or state.rest_data["Control"]["EMS_Charge_Target_SOC_1"] != 100:
        print("ERROR: an EMS charge target GivTCP reported failing was taken as made: snapshot {}".format(state.rest_data["Control"]["EMS_Charge_Target_SOC_1"]))
        failed = True

    for response, expected in ((None, False), (_JsonResponse({}, status_code=500), False), (_Response(), True), (_JsonResponse({"result": "Setting Charge Slot 1 was a success"}), True), (_JsonResponse({"result": "Error: bad payload"}), False), (_JsonResponse(["not", "a", "dict"]), True)):
        if write_accepted(response) is not expected:
            print("ERROR: write_accepted({}) is not {}".format(getattr(response, "body", response), expected))
            failed = True

    # An EMS whose site has no generation meter leaves the solar counter out: it counts as 0, not as no counters at all
    base, state, transport, client = _client([_blob()], rest_data={"Energy": {"Today": {"Import_Energy_Today_kWh": 5.0, "Export_Energy_Today_kWh": 1.0, "Inverter_Out_Energy_Today_kWh": 2.0, "Inverter_In_Energy_Today_kWh": 3.0}}})
    counters = client.ems_today_counters()
    if counters != {"import": 5.0, "export": 1.0, "solar": 0.0, "discharge": 2.0, "charge": 3.0}:
        print("ERROR: EMS counters with no solar counter are {}".format(counters))
        failed = True
    state.rest_data = {"Energy": {"Today": {"Export_Energy_Today_kWh": 1.0}}}
    if client.ems_today_counters() is not None:
        print("ERROR: EMS counters with no grid import counter must be None, got {}".format(client.ems_today_counters()))
        failed = True

    if not failed:
        print("PASS: the EMS charge target is written with the charge slot")
    return 1 if failed else 0


def run_givtcp_rest_tests(my_predbat):
    """Run every GivTCPRest test, returning a non-zero count on failure."""
    failed = 0
    failed += test_ems_charge_target_goes_with_the_charge_slot(my_predbat)
    failed += test_writes_succeed_when_the_value_reads_back(my_predbat)
    failed += test_writes_retry_until_the_value_appears(my_predbat)
    failed += test_writes_give_up_and_report_after_the_retry_ladder(my_predbat)
    failed += test_read_data_retries_a_bad_response_then_gives_up(my_predbat)
    failed += test_run_all_keeps_the_previous_snapshot_when_the_read_fails(my_predbat)
    failed += test_transport_failures_are_contained(my_predbat)
    failed += test_window_times_need_a_snapshot(my_predbat)
    failed += test_export_target_prefers_control_over_a_stale_raw(my_predbat)
    failed += test_ems_recognised_by_type_or_by_its_slots(my_predbat)
    failed += test_readers_return_nothing_without_a_snapshot(my_predbat)
    failed += test_reader_edge_cases(my_predbat)
    failed += test_transport_success_paths(my_predbat)
    failed += test_inverter_details_prefers_named_blocks(my_predbat)
    failed += test_inverter_details_recovers_a_unique_block_when_the_raw_serial_fails(my_predbat)
    failed += test_inverter_details_rejects_ambiguous_candidates(my_predbat)
    failed += test_get_data_rejects_a_200_that_is_not_json(my_predbat)
    failed += test_requests_use_the_owners_session_and_waits_yield(my_predbat)
    failed += test_last_updated_and_gateway_aio_serials(my_predbat)
    return failed
