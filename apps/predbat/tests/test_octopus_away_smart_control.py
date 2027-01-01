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
Completed Octopus Intelligent dispatches reported away from home are judged by Octopus's Smart Control state (#6364).

Octopus lists the charging a car does away from home as completed dispatches, labelled AWAY or UNABLE_TO_IDENTIFY, and
labels a dispatch that ran at home the same way after the event (#4946). So the label cannot tell them apart, but the
Smart Control state can: SMART_CONTROL_IN_PROGRESS while Octopus runs a charge at home, SMART_CONTROL_NOT_AVAILABLE
while the car charges elsewhere, SMART_CONTROL_OFF with Smart Control switched off. Predbat records the state as it
happens, and a completed dispatch reported anywhere but AT_HOME is only off-peak if Smart Control was running a charge
in it. Unless the state was watched for nearly all of it the dispatch is priced as before.
"""

import json
from datetime import timedelta

from const import OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS

TIME_FORMAT = "%Y-%m-%dT%H:%M:%S%z"
RATE_LOW = 4.0
RATE_DAY = 10.0

# Predbat's own Octopus component: the dispatch sensor carries the device's currentState as an attribute
COMPONENT_SENSOR = "binary_sensor.predbat_test_away_intelligent_dispatch"
# The Octopus Energy integration: a dispatching sensor, and a sensor of its own for the state named after it
INTEGRATION_SENSOR = "binary_sensor.octopus_energy_test_away_intelligent_dispatching"
INTEGRATION_STATE = "sensor.octopus_energy_test_away_intelligent_state"

STATE_FIELDS = (
    "num_cars",
    "minutes_now",
    "midnight_utc",
    "forecast_minutes",
    "rate_min",
    "rate_min_base",
    "rate_max_base",
    "io_adjusted",
    "octopus_slots",
    "octopus_smart_seen",
    "octopus_smart_entities",
    "octopus_smart_saved",
    "dynamic_load_car_effective",
    "dynamic_load_car_confirmed_periods",
    "io_slot_log_gate",
    "components",
)
ARG_FIELDS = ("octopus_slot_low_rate", "octopus_slot_max", "octopus_intelligent_slot")


def _check(name, condition, detail=""):
    """
    Print the outcome of one check, returning True when it failed.
    """
    if condition:
        return False
    print("ERROR: {} {}".format(name, detail))
    return True


def _dispatch(my_predbat, start_minute, end_minute, location="AWAY", kwh=2.5, source="unknown"):
    """
    A raw Octopus dispatch entry from start_minute to end_minute past midnight. Completed dispatches come back with
    source unknown, at home or away.
    """
    start = my_predbat.midnight_utc + timedelta(minutes=start_minute)
    end = my_predbat.midnight_utc + timedelta(minutes=end_minute)
    return {"start": start.strftime(TIME_FORMAT), "end": end.strftime(TIME_FORMAT), "charge_in_kwh": kwh, "source": source, "location": location}


def _read(my_predbat, minute, state, entity_id=COMPONENT_SENSOR, car_n=0):
    """
    Record one reading of car_n's Smart Control state at minute past midnight, published as the Octopus component does.
    """
    if entity_id == COMPONENT_SENSOR:
        my_predbat.set_state_wrapper(COMPONENT_SENSOR, "off", attributes={"current_state": state})
    my_predbat.octopus_smart_record(car_n, entity_id, my_predbat.midnight_utc + timedelta(minutes=minute))


def _watch(my_predbat, start_minute, end_minute, state, car_n=0):
    """
    Record car_n's Smart Control state every 2 minutes from start_minute to end_minute, as the sensor refreshes.
    """
    for minute in range(start_minute, end_minute + 1, 2):
        _read(my_predbat, minute, state, car_n=car_n)


def _reset(my_predbat):
    """
    One car, now 10:00, a 4p / 10p tariff, no record of the Smart Control state.
    """
    my_predbat.num_cars = 1
    my_predbat.minutes_now = 600
    my_predbat.forecast_minutes = 3 * 24 * 60
    my_predbat.rate_min = RATE_LOW
    my_predbat.rate_min_base = RATE_LOW
    my_predbat.rate_max_base = RATE_DAY
    my_predbat.io_adjusted = {}
    my_predbat.octopus_slots = [[]]
    my_predbat.octopus_smart_seen = {}
    my_predbat.octopus_smart_entities = {}
    my_predbat.octopus_smart_saved = None
    my_predbat.dynamic_load_car_effective = {}
    my_predbat.dynamic_load_car_confirmed_periods = {}
    my_predbat.args["octopus_slot_low_rate"] = True
    my_predbat.args["octopus_slot_max"] = 12
    my_predbat.set_state_wrapper(COMPONENT_SENSOR, "off", attributes={"current_state": None})
    my_predbat.set_state_wrapper(INTEGRATION_STATE, "unknown")


def _rates(my_predbat, slots):
    """
    Run rate_add_io_slots for car 0 over a flat day-rate tariff and return the rates.
    """
    return my_predbat.rate_add_io_slots(0, {minute: RATE_DAY for minute in range(-96 * 60, 3 * 24 * 60)}, slots)


def _state_tests(my_predbat):
    """
    Reading the state from either source, and recording it per half hour.
    """
    failed = False
    print("\n**** Away Smart Control: reading the state ****")
    _reset(my_predbat)
    my_predbat.set_state_wrapper(COMPONENT_SENSOR, "off", attributes={"current_state": "SMART_CONTROL_NOT_AVAILABLE"})
    failed |= _check("state_component", my_predbat.octopus_smart_state(COMPONENT_SENSOR) == "SMART_CONTROL_NOT_AVAILABLE", my_predbat.octopus_smart_state(COMPONENT_SENSOR))
    my_predbat.set_state_wrapper(INTEGRATION_SENSOR, "off", attributes={})
    my_predbat.set_state_wrapper(INTEGRATION_STATE, OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS)
    failed |= _check("state_integration", my_predbat.octopus_smart_state(INTEGRATION_SENSOR) == OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS, my_predbat.octopus_smart_state(INTEGRATION_SENSOR))
    # Matched whatever the case it is published in
    my_predbat.set_state_wrapper(INTEGRATION_STATE, "smart_control_in_progress")
    failed |= _check("state_integration_lower_case", my_predbat.octopus_smart_state(INTEGRATION_SENSOR) == OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS, my_predbat.octopus_smart_state(INTEGRATION_SENSOR))
    # An integration entity named without the account segment has a state sensor named the same way
    my_predbat.set_state_wrapper("binary_sensor.octopus_energy_intelligent_dispatching", "off", attributes={})
    my_predbat.set_state_wrapper("sensor.octopus_energy_intelligent_state", OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS)
    failed |= _check("state_integration_no_account", my_predbat.octopus_smart_state("binary_sensor.octopus_energy_intelligent_dispatching") == OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS)
    # A state that says nothing about what the device was doing, or one not known yet, is not read, so it is never
    # taken as watching the device and cannot refuse a dispatch
    for state in ("LOST_CONNECTION", "SETUP_COMPLETE", "SOME_NEW_STATE"):
        my_predbat.set_state_wrapper(INTEGRATION_STATE, state)
        failed |= _check("state_not_watched_{}".format(state), my_predbat.octopus_smart_state(INTEGRATION_SENSOR) is None, my_predbat.octopus_smart_state(INTEGRATION_SENSOR))
    for state in ("SMART_CONTROL_CAPABLE", "SMART_CONTROL_OFF", "BOOSTING"):
        my_predbat.set_state_wrapper(INTEGRATION_STATE, state)
        failed |= _check("state_watched_{}".format(state), my_predbat.octopus_smart_state(INTEGRATION_SENSOR) == state)
    for state in ("unavailable", "unknown"):
        my_predbat.set_state_wrapper(INTEGRATION_STATE, state)
        failed |= _check("state_integration_{}".format(state), my_predbat.octopus_smart_state(INTEGRATION_SENSOR) is None)
    failed |= _check("state_unresolved_regex", my_predbat.octopus_smart_state("re:(binary_sensor.octopus_energy_.*_intelligent_dispatching)") is None)
    failed |= _check("state_no_entity", my_predbat.octopus_smart_state(None) is None)
    # The component keeps the last known state through a failed dispatch query: read more than 5 minutes ago it is
    # stale, and neither read nor recorded, so it cannot count as watching a smart charge that ran meanwhile
    now = my_predbat.midnight_utc + timedelta(minutes=120)
    for minutes_ago, expect in ((2, "SMART_CONTROL_NOT_AVAILABLE"), (5, "SMART_CONTROL_NOT_AVAILABLE"), (6, None)):
        read_at = (now - timedelta(minutes=minutes_ago)).strftime(TIME_FORMAT)
        my_predbat.set_state_wrapper(COMPONENT_SENSOR, "off", attributes={"current_state": "SMART_CONTROL_NOT_AVAILABLE", "current_state_time": read_at})
        failed |= _check("state_read_{}_minutes_ago".format(minutes_ago), my_predbat.octopus_smart_state(COMPONENT_SENSOR, now) == expect, my_predbat.octopus_smart_state(COMPONENT_SENSOR, now))
    my_predbat.octopus_smart_record(0, COMPONENT_SENSOR, now)
    failed |= _check("state_stale_not_recorded", my_predbat.octopus_smart_seen == {}, my_predbat.octopus_smart_seen)
    my_predbat.set_state_wrapper(COMPONENT_SENSOR, "off", attributes={"current_state": "SMART_CONTROL_NOT_AVAILABLE", "current_state_time": "garbage"})
    failed |= _check("state_bad_time", my_predbat.octopus_smart_state(COMPONENT_SENSOR, now) is None)

    # Any other slot sensor (a charger's) has no Smart Control state, so nothing is recorded for it
    my_predbat.set_state_wrapper("binary_sensor.charger_slot", "off", attributes={})
    my_predbat.octopus_smart_record(0, "binary_sensor.charger_slot", my_predbat.midnight_utc + timedelta(minutes=120))
    failed |= _check("state_other_sensor_not_recorded", my_predbat.octopus_smart_seen == {}, my_predbat.octopus_smart_seen)

    print("\n**** Away Smart Control: recording per half hour ****")
    _reset(my_predbat)
    _read(my_predbat, 120, "SMART_CONTROL_CAPABLE")
    _read(my_predbat, 125, OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS)
    _read(my_predbat, 132, "SMART_CONTROL_CAPABLE")
    _read(my_predbat, 140, "SMART_CONTROL_CAPABLE")  # a later reading in the same half hour does not undo it
    _read(my_predbat, 150, "SMART_CONTROL_NOT_AVAILABLE")
    record = my_predbat.octopus_smart_seen.get(0, {})
    start_02 = my_predbat.octopus_smart_period(my_predbat.midnight_utc + timedelta(minutes=120))
    failed |= _check("record_in_progress_sticks", start_02 in record.get("charging", ()), record)
    failed |= _check("record_not_available", start_02 + 1800 not in record.get("charging", ()), record)
    # Readings up to 10 minutes apart watched the state all the time between them
    failed |= _check("record_seen_bridged", record.get("seen") == [[int(start_02), int(start_02) + 30 * 60]], record)
    # Kept as long as completed dispatches are (5 days): a reading five days on keeps them, seven days on drops them
    _read(my_predbat, 120 + 5 * 24 * 60, "SMART_CONTROL_CAPABLE")
    failed |= _check("record_kept_5_days", start_02 in my_predbat.octopus_smart_seen[0]["charging"], my_predbat.octopus_smart_seen)
    _read(my_predbat, 120 + 7 * 24 * 60, "SMART_CONTROL_CAPABLE")
    failed |= _check("record_pruned", start_02 not in my_predbat.octopus_smart_seen[0]["charging"] and my_predbat.octopus_smart_seen[0]["seen"][0][0] > start_02 + 4 * 24 * 60 * 60, my_predbat.octopus_smart_seen)

    print("\n**** Away Smart Control: judging a dispatch ****")
    _reset(my_predbat)
    _watch(my_predbat, 120, 148, OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS)  # 02:00-02:30
    _watch(my_predbat, 150, 210, "SMART_CONTROL_NOT_AVAILABLE")  # 02:30-03:30, then nothing
    failed |= _check("ran_true", my_predbat.octopus_smart_control_ran(0, 120, 150) is True)
    failed |= _check("ran_false", my_predbat.octopus_smart_control_ran(0, 150, 210) is False)
    failed |= _check("ran_any_half_hour", my_predbat.octopus_smart_control_ran(0, 120, 210) is True)
    failed |= _check("ran_unread_is_none", my_predbat.octopus_smart_control_ran(0, 180, 240) is None)
    failed |= _check("ran_other_car_none", my_predbat.octopus_smart_control_ran(1, 150, 180) is None)
    failed |= _check("ran_empty_none", my_predbat.octopus_smart_control_ran(0, 150, 150) is None)
    # A dispatch off the half-hour grid is judged by every half hour it touches
    failed |= _check("ran_straddle_true", my_predbat.octopus_smart_control_ran(0, 135, 165) is True)
    failed |= _check("ran_straddle_false", my_predbat.octopus_smart_control_ran(0, 165, 195) is False)
    failed |= _check("ran_straddle_unread", my_predbat.octopus_smart_control_ran(0, 195, 225) is None)

    print("\n**** Away Smart Control: a dispatch only partly watched ****")
    _reset(my_predbat)
    # Predbat stopped from 00:50 and back at 01:27: one reading in the half hour says nothing about 01:00-01:20
    _watch(my_predbat, 0, 50, "SMART_CONTROL_CAPABLE")
    _read(my_predbat, 87, "SMART_CONTROL_CAPABLE")
    failed |= _check("partly_restart_unread", my_predbat.octopus_smart_control_ran(0, 60, 80) is None)
    # A gap of 8 minutes (a long plan run) is bridged, one of 12 minutes is not
    _watch(my_predbat, 300, 320, "SMART_CONTROL_NOT_AVAILABLE")
    _watch(my_predbat, 328, 360, "SMART_CONTROL_NOT_AVAILABLE")
    failed |= _check("partly_short_gap_watched", my_predbat.octopus_smart_control_ran(0, 300, 360) is False)
    _watch(my_predbat, 372, 390, "SMART_CONTROL_NOT_AVAILABLE")
    failed |= _check("partly_long_gap_unread", my_predbat.octopus_smart_control_ran(0, 330, 390) is None)
    # Up to 2 minutes of it unwatched is allowed, more is not
    _watch(my_predbat, 482, 510, "SMART_CONTROL_NOT_AVAILABLE")
    failed |= _check("partly_2_minutes_watched", my_predbat.octopus_smart_control_ran(0, 480, 510) is False)
    failed |= _check("partly_4_minutes_unread", my_predbat.octopus_smart_control_ran(0, 478, 510) is None)
    # A dispatch no longer than the 2 minute allowance, with no reading during it, is unread, not "not charging"
    failed |= _check("partly_short_dispatch_unread", my_predbat.octopus_smart_control_ran(0, 600, 602) is None)
    return failed


def _eligibility_tests(my_predbat):
    """
    dispatch_billed_off_peak() for completed and planned dispatches, with and without a record of the state.
    """
    failed = False
    print("\n**** Away Smart Control: off-peak eligibility ****")
    _reset(my_predbat)
    # No record: the #4946 exemption stands, as before
    failed |= _check("eligible_no_record", my_predbat.dispatch_billed_off_peak(0, "unknown", "AWAY", 120, 150) is True)
    _watch(my_predbat, 120, 150, "SMART_CONTROL_NOT_AVAILABLE")  # away charging, 02:00-02:30
    _read(my_predbat, 180, OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS)  # a home dispatch relabelled after it ran, 03:00-03:30
    _watch(my_predbat, 240, 270, "SMART_CONTROL_OFF")  # Smart Control switched off, 04:00-04:30
    failed |= _check("away_not_available", my_predbat.dispatch_billed_off_peak(0, "unknown", "AWAY", 120, 150) is False)
    failed |= _check("unidentified_not_available", my_predbat.dispatch_billed_off_peak(0, "unknown", "UNABLE_TO_IDENTIFY", 120, 150) is False)
    failed |= _check("away_relabelled_home", my_predbat.dispatch_billed_off_peak(0, "unknown", "AWAY", 180, 210) is True)
    failed |= _check("away_smart_control_off", my_predbat.dispatch_billed_off_peak(0, "unknown", "AWAY", 240, 270) is False)
    # AT_HOME and unlabelled completed dispatches are left alone: idle dispatch half hours are billed off-peak (#6252)
    failed |= _check("at_home_untouched", my_predbat.dispatch_billed_off_peak(0, "unknown", "AT_HOME", 120, 150) is True)
    failed |= _check("unlabelled_untouched", my_predbat.dispatch_billed_off_peak(0, "unknown", None, 120, 150) is True)
    # A held half hour passed the location test while it ran
    failed |= _check("held_untouched", my_predbat.dispatch_billed_off_peak(0, "smart-charge", "AWAY", 120, 150, held=True) is True)
    # A dispatch still to come keeps the location test, record or not
    _read(my_predbat, 660, OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS)
    failed |= _check("planned_away_still_excluded", my_predbat.dispatch_billed_off_peak(0, "smart-charge", "AWAY", 660, 690) is False)
    failed |= _check("planned_home_still_eligible", my_predbat.dispatch_billed_off_peak(0, "smart-charge", "AT_HOME", 660, 690) is True)
    # The reason given for each, which the slot log goes by
    refusal = my_predbat.dispatch_off_peak_refusal
    failed |= _check("refusal_not_charged", refusal(0, "unknown", "AWAY", 120, 150) == "not_charged")
    failed |= _check("refusal_planned_away", refusal(0, "smart-charge", "AWAY", 660, 690) == "away")
    failed |= _check("refusal_planned_away_held", refusal(0, "smart-charge", "AWAY", 660, 690, held=True) == "away")
    failed |= _check("refusal_manual", refusal(0, "bump-charge", "AT_HOME", 120, 150) == "manual")
    failed |= _check("refusal_eligible", refusal(0, "unknown", "AWAY", 180, 210) is None)
    return failed


def _rate_tests(my_predbat):
    """
    The rates and the daily cap, from rate_add_io_slots().
    """
    failed = False
    print("\n**** Away Smart Control: rates and the daily cap ****")
    _reset(my_predbat)
    _watch(my_predbat, 120, 180, "SMART_CONTROL_NOT_AVAILABLE")
    _read(my_predbat, 180, OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS)
    rates = _rates(my_predbat, [_dispatch(my_predbat, 120, 150), _dispatch(my_predbat, 150, 180), _dispatch(my_predbat, 180, 210)])
    failed |= _check("rates_away_day_rate", all(rates[minute] == RATE_DAY for minute in range(120, 180)), [rates[minute] for minute in (120, 179)])
    failed |= _check("rates_relabelled_home_off_peak", all(rates[minute] == RATE_LOW for minute in range(180, 210)), [rates[minute] for minute in (180, 209)])

    # Charging away from home spends none of the day's allowance: with a 1 hour cap, two half hours away earlier in the
    # period leave a planned home dispatch at 11:00 cheap. Without the record they would use it up, as before
    print("\n**** Away Smart Control: away charging leaves the cap alone ****")
    slots = [_dispatch(my_predbat, 120, 150), _dispatch(my_predbat, 150, 180), _dispatch(my_predbat, 660, 690, location="AT_HOME", source="smart-charge")]
    my_predbat.args["octopus_slot_max"] = 2
    rates = _rates(my_predbat, slots)
    failed |= _check("cap_planned_home_still_cheap", all(rates[minute] == RATE_LOW for minute in range(660, 690)), rates[660])
    my_predbat.octopus_smart_seen = {}
    rates = _rates(my_predbat, slots)
    failed |= _check("cap_no_record_as_before", rates[660] == RATE_DAY and rates[120] == RATE_LOW, [rates[120], rates[660]])

    # A state Predbat does not know throughout an away dispatch is not watching it, so the dispatch stays off-peak
    print("\n**** Away Smart Control: an unknown state refuses nothing ****")
    _reset(my_predbat)
    _watch(my_predbat, 120, 150, "LOST_CONNECTION")
    rates = _rates(my_predbat, [_dispatch(my_predbat, 120, 150)])
    failed |= _check("rates_unknown_state_off_peak", all(rates[minute] == RATE_LOW for minute in range(120, 150)), rates[120])

    print("\n**** Away Smart Control: the log says why ****")
    _reset(my_predbat)
    _watch(my_predbat, 120, 150, "SMART_CONTROL_NOT_AVAILABLE")
    lines = []
    missing = object()
    previous_log = my_predbat.__dict__.get("log", missing)
    my_predbat.log = lambda message, *args, **kwargs: lines.append(str(message))
    try:
        _rates(my_predbat, [_dispatch(my_predbat, 120, 150)])
    finally:
        if previous_log is missing:
            del my_predbat.log
        else:
            my_predbat.log = previous_log
    logged = "\n".join(lines)
    failed |= _check("log_reason", "is reported AWAY and Smart Control was not running a charge for car 0 in it" in logged, logged)
    return failed


def _boost_tests(my_predbat):
    """
    A manual boost at home (#6907): an Ohme Max Charge on Intelligent, billed at the tariff, that Octopus reports back
    as half-hourly completed dispatches with source unknown and location UNABLE_TO_IDENTIFY. Dispatches and Smart
    Control readings as in the report's log: smart control until 15:58, BOOSTING 15:59-19:16, then not available.
    """
    failed = False
    print("\n**** Away Smart Control: a manual boost at home (#6907) ****")
    _reset(my_predbat)
    my_predbat.minutes_now = 19 * 60 + 55
    _watch(my_predbat, 15 * 60 + 30, 15 * 60 + 50, "SMART_CONTROL_NOT_AVAILABLE")
    _watch(my_predbat, 15 * 60 + 52, 15 * 60 + 58, OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS)
    _watch(my_predbat, 15 * 60 + 59, 19 * 60 + 17, "BOOSTING")
    _watch(my_predbat, 19 * 60 + 18, 19 * 60 + 55, "SMART_CONTROL_NOT_AVAILABLE")
    slots = [_dispatch(my_predbat, minute, minute + 30, location="UNABLE_TO_IDENTIFY") for minute in range(15 * 60 + 30, 19 * 60 + 30, 30)]
    rates = _rates(my_predbat, slots)
    failed |= _check("boost_billed_at_tariff", all(rates[minute] == RATE_DAY for minute in range(16 * 60, 19 * 60 + 30)), [rates[minute] for minute in range(16 * 60, 19 * 60 + 30, 30)])
    # Smart Control was charging when the boost took over at 15:57, so the half hour it started in stays off-peak
    failed |= _check("boost_start_half_hour_smart", all(rates[minute] == RATE_LOW for minute in range(15 * 60 + 30, 16 * 60)), rates[15 * 60 + 30])
    return failed


def _fetch_tests(my_predbat):
    """
    fetch_sensor_data_cars() fills the record each plan cycle, and notes the sensor octopus_smart_poll() reads between
    cycles; a compare run (save False) leaves both alone.
    """
    failed = False
    print("\n**** Away Smart Control: filled from the plan cycle ****")
    _reset(my_predbat)
    my_predbat.args["octopus_intelligent_slot"] = COMPONENT_SENSOR
    my_predbat.set_state_wrapper(COMPONENT_SENSOR, "off", attributes={"current_state": OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS})
    my_predbat.fetch_sensor_data_cars(save=False)
    failed |= _check("fetch_compare_leaves_record", my_predbat.octopus_smart_seen == {} and my_predbat.octopus_smart_entities == {}, [my_predbat.octopus_smart_seen, my_predbat.octopus_smart_entities])
    my_predbat.fetch_sensor_data_cars(save=True)
    failed |= _check("fetch_entity_noted", my_predbat.octopus_smart_entities == {0: COMPONENT_SENSOR}, my_predbat.octopus_smart_entities)
    record = my_predbat.octopus_smart_seen.get(0, {})
    failed |= _check("fetch_recorded", len(record.get("charging", ())) == 1 and len(record.get("seen", [])) == 1, my_predbat.octopus_smart_seen)
    return failed


def _storage_tests(my_predbat):
    """
    The record survives a restart through storage.
    """
    failed = False
    print("\n**** Away Smart Control: kept through a restart ****")
    store = {}

    class FakeStorage:
        """Storage that keeps what is saved in a dict"""

        async def save(self, module, filename, data, format="yaml", expiry=None):
            """Keep data"""
            store[(module, filename)] = json.loads(json.dumps(data))
            return True

        async def load(self, module, filename):
            """Give back what was kept"""
            return store.get((module, filename))

    fake_storage = FakeStorage()
    _reset(my_predbat)
    my_predbat.components = type("Components", (), {"get_component": lambda self, name: fake_storage if name == "storage" else None})()
    _watch(my_predbat, 120, 150, "SMART_CONTROL_NOT_AVAILABLE")
    _read(my_predbat, 180, OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS)
    my_predbat.octopus_smart_save()
    failed |= _check("saved", store.get(("predbat", "octopus_smart_control")) is not None, store)
    before = {"charging": set(my_predbat.octopus_smart_seen[0]["charging"]), "seen": [list(span) for span in my_predbat.octopus_smart_seen[0]["seen"]]}
    my_predbat.octopus_smart_seen = {}
    my_predbat.octopus_smart_saved = None
    my_predbat.octopus_smart_load()
    failed |= _check("restored", my_predbat.octopus_smart_seen.get(0) == before, my_predbat.octopus_smart_seen)
    failed |= _check("restored_judged", my_predbat.dispatch_billed_off_peak(0, "unknown", "AWAY", 120, 150) is False)
    # Nothing changed since the load, so nothing is written again
    store.clear()
    my_predbat.octopus_smart_save()
    failed |= _check("unchanged_not_saved", not store, store)

    # The poll saves a smart charge the first time it sees one in a half hour, not at the next cycle
    my_predbat.octopus_smart_entities = {0: COMPONENT_SENSOR}
    my_predbat.set_state_wrapper(COMPONENT_SENSOR, "off", attributes={"current_state": OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS})
    my_predbat.octopus_smart_poll(my_predbat.midnight_utc + timedelta(minutes=300))
    failed |= _check("poll_saves_new_charge", 18000 in [period - int(my_predbat.midnight_utc.timestamp()) for period in (store.get(("predbat", "octopus_smart_control")) or {}).get("cars", {}).get("0", {}).get("charging", [])], store)
    store.clear()
    my_predbat.octopus_smart_poll(my_predbat.midnight_utc + timedelta(minutes=301))
    failed |= _check("poll_waits_for_cycle", not store, store)

    print("\n**** Away Smart Control: the poll records between cycles ****")
    _reset(my_predbat)
    my_predbat.octopus_smart_entities = {0: COMPONENT_SENSOR}
    my_predbat.set_state_wrapper(COMPONENT_SENSOR, "off", attributes={"current_state": OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS})
    my_predbat.octopus_smart_poll(my_predbat.midnight_utc + timedelta(minutes=300))
    failed |= _check("poll_recorded", my_predbat.octopus_smart_control_ran(0, 300, 330) is True, my_predbat.octopus_smart_seen)
    return failed


def run_octopus_away_smart_control_tests(my_predbat):
    """
    Completed dispatches reported away from home are judged by the Smart Control state (#6364).
    """
    saved = {key: getattr(my_predbat, key) for key in STATE_FIELDS}
    saved_args = {key: my_predbat.args[key] for key in ARG_FIELDS if key in my_predbat.args}
    failed = False
    try:
        failed |= _state_tests(my_predbat)
        failed |= _eligibility_tests(my_predbat)
        failed |= _rate_tests(my_predbat)
        failed |= _boost_tests(my_predbat)
        failed |= _fetch_tests(my_predbat)
        failed |= _storage_tests(my_predbat)
    finally:
        for key, value in saved.items():
            setattr(my_predbat, key, value)
        for key in ARG_FIELDS:
            if key in saved_args:
                my_predbat.args[key] = saved_args[key]
            else:
                my_predbat.args.pop(key, None)
    print("\n**** Away Smart Control tests: {} ****".format("FAILED" if failed else "PASSED"))
    return failed
