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
The car's rate in an Octopus Intelligent dispatch that a free electricity session overlaps (#6759).

A dispatch within the daily cap is priced at the dispatch rate, and rate_add_io_slots() gives the house the same
rate, so the prediction adds no car premium (the car's rate above the import rate). load_free_slot() then sets the
session's minutes to 0p, and the car slot kept the dispatch rate, so the prediction charged the whole dispatch rate
as a premium through the session while today_cost() billed the car at the 0p import rate. A slot beyond the cap is
billed at the peak rate whatever the house pays, by both, and must keep that.
"""

import copy
from datetime import timedelta

from tests.test_octopus_dispatch_hold import RATE_DAY, RATE_LOW, STATE_FIELDS, TIME_FORMAT, _check, _cycle, _dispatch, _reset
from utils import dp2, in_car_slot

NOW = 780  # 13:00
DISPATCH_START = 810  # 13:30
DISPATCH_END = 960  # 16:00
SESSION_START = 780  # 13:00
SESSION_END = 900  # 15:00


def _session_rates(rates):
    """
    The rates with a 0p free session from 13:00 to 15:00, as load_free_slot() leaves them.
    """
    rates = dict(rates)
    for minute in range(SESSION_START, SESSION_END):
        rates[minute] = min(0, rates[minute])
    return rates


def _premium(my_predbat, minute):
    """
    The prediction's car premium per kWh at minute: the car's rate above the import rate (see prediction.py).
    """
    car_rate = in_car_slot(minute, 1, my_predbat.car_charging_slots)[1][0]
    return max(0, car_rate - my_predbat.rate_import.get(minute, 0))


def _slot(start, end, kwh, average, soc, **extra):
    """
    One expected car slot.
    """
    slot = {"start": start, "end": end, "kwh": kwh, "average": average, "cost": dp2(average * kwh), "soc": soc, "octopus": True}
    slot.update(extra)
    return slot


def _check_slots(name, my_predbat, expected):
    """
    Compare car 0's slots with what is expected, kWh to 2 places, returning True when they differ.
    """
    got = [dict(slot, kwh=dp2(slot["kwh"])) for slot in my_predbat.car_charging_slots[0]]
    return _check(name, got == expected, "\nexpected {}\ngot      {}".format(expected, got))


def _run(my_predbat):
    """
    Run the scenarios, returning True when any check failed.
    """
    failed = False
    dispatch = [_dispatch(my_predbat, DISPATCH_START, DISPATCH_END, kwh=-19.2)]

    print("Test 1: an in-cap dispatch overlapping a free session is priced at 0p for the overlap")
    my_predbat.args["octopus_slot_max"] = 12
    built = [_slot(DISPATCH_START, DISPATCH_END, 19.2, RATE_LOW, 29.2, dispatch_rate=RATE_LOW)]
    rates = _cycle(my_predbat, NOW, planned=dispatch)
    failed |= _check_slots("t1 built at the dispatch rate", my_predbat, built)
    my_predbat.rate_import = _session_rates(rates)
    my_predbat.reprice_dispatch_slots_in_sessions()
    priced = [
        _slot(DISPATCH_START, SESSION_END, 11.52, 0, 21.52, dispatch_rate=RATE_LOW),
        _slot(SESSION_END, DISPATCH_END, 7.68, RATE_LOW, 29.2, dispatch_rate=RATE_LOW),
    ]
    failed |= _check_slots("t1 priced at the session rate", my_predbat, priced)
    for minute in range(DISPATCH_START, DISPATCH_END, 5):
        failed |= _check("t1 no premium at minute {}".format(minute), _premium(my_predbat, minute) == 0, "got {}".format(_premium(my_predbat, minute)))

    print("Test 2: priced again on the same rates, nothing moves")
    my_predbat.reprice_dispatch_slots_in_sessions()
    failed |= _check_slots("t2 priced twice", my_predbat, priced)

    print("Test 3: the next cycle, the session still on - the slots are rebuilt from the dispatch and priced the same")
    # _cycle() builds the car's slots while rate_import still holds the last cycle's session rates, as fetch does
    rates = _cycle(my_predbat, NOW + 5, planned=dispatch)
    failed |= _check_slots("t3 rebuilt at the dispatch rate", my_predbat, built)
    my_predbat.rate_import = _session_rates(rates)
    my_predbat.reprice_dispatch_slots_in_sessions()
    failed |= _check_slots("t3 priced at the session rate", my_predbat, priced)

    print("Test 4: the cycle after, the session withdrawn - the slot is back at the dispatch rate")
    rates = _cycle(my_predbat, NOW + 10, planned=dispatch)
    my_predbat.rate_import = rates
    my_predbat.reprice_dispatch_slots_in_sessions()
    failed |= _check_slots("t4 back at the dispatch rate", my_predbat, built)

    # execute_plan()'s car hold and publish_car_plan() take the first slot as the one covering now
    print("Test 4b: a dispatch in progress past the session's end - no part ending before now is left first")
    now_late = 905  # 15:05, the session (13:00-15:00) over, the dispatch (13:30-16:00) still running
    rates = _cycle(my_predbat, now_late, planned=dispatch)
    failed |= _check_slots("t4b rebuilt at the dispatch rate", my_predbat, built)
    my_predbat.rate_import = _session_rates(rates)
    my_predbat.reprice_dispatch_slots_in_sessions()
    failed |= _check_slots("t4b the session's past part merged back", my_predbat, built)
    # A second, later 0p window still splits out, the past part merged into the part covering now
    rates = _cycle(my_predbat, now_late, planned=dispatch)
    session_rates = _session_rates(rates)
    for minute in range(930, 945):
        session_rates[minute] = 0
    my_predbat.rate_import = session_rates
    my_predbat.reprice_dispatch_slots_in_sessions()
    failed |= _check_slots(
        "t4b later window split, past part merged",
        my_predbat,
        [
            _slot(DISPATCH_START, 930, 15.36, RATE_LOW, 25.36, dispatch_rate=RATE_LOW),
            _slot(930, 945, 1.92, 0, 27.28, dispatch_rate=RATE_LOW),
            _slot(945, DISPATCH_END, 1.92, RATE_LOW, 29.2, dispatch_rate=RATE_LOW),
        ],
    )
    first = my_predbat.car_charging_slots[0][0]
    failed |= _check("t4b first slot covers now", first["start"] <= my_predbat.minutes_now < first["end"], "got {}".format(first))
    for minute in range(now_late, DISPATCH_END, 5):
        failed |= _check("t4b no premium at minute {}".format(minute), _premium(my_predbat, minute) == 0, "got {}".format(_premium(my_predbat, minute)))

    print("Test 5: beyond the cap the car keeps the peak rate, and its premium is the one today_cost() charges")
    my_predbat.args["octopus_slot_max"] = 2  # One hour: 13:30-14:30 in the cap, 14:30-16:00 beyond it
    rates = _cycle(my_predbat, NOW, planned=dispatch)
    failed |= _check_slots(
        "t5 built",
        my_predbat,
        [_slot(DISPATCH_START, 870, 7.68, RATE_LOW, 17.68, dispatch_rate=RATE_LOW), _slot(870, DISPATCH_END, 11.52, RATE_DAY, 29.2)],
    )
    my_predbat.rate_import = _session_rates(rates)
    my_predbat.reprice_dispatch_slots_in_sessions()
    failed |= _check_slots(
        "t5 priced",
        my_predbat,
        [_slot(DISPATCH_START, 870, 7.68, 0, 17.68, dispatch_rate=RATE_LOW), _slot(870, DISPATCH_END, 11.52, RATE_DAY, 29.2)],
    )
    over_cap = my_predbat.octopus_over_cap_minutes(0, my_predbat.octopus_slots[0])
    for minute in range(DISPATCH_START, DISPATCH_END, 5):
        expected = my_predbat.over_cap_premium(over_cap, minute, 1.0)
        failed |= _check("t5 premium at minute {}".format(minute), abs(_premium(my_predbat, minute) - expected) < 1e-9, "got {} today_cost() charges {}".format(_premium(my_predbat, minute), expected))
    failed |= _check("t5 over-cap premium in the session", _premium(my_predbat, 880) == RATE_DAY, "got {}".format(_premium(my_predbat, 880)))

    # The reprice keys on the dispatch_rate load_octopus_slots() sets, never on a slot's average, which for an uncapped
    # slot is the last cycle's import rate at its start: such a slot is left exactly as load_octopus_slots() built it
    print("Test 6: with octopus_slot_low_rate off a dispatch carries no dispatch rate and is left as built, session or not")
    my_predbat.args["octopus_slot_low_rate"] = False
    my_predbat.args["octopus_slot_max"] = 12
    for cycle, minute in enumerate((NOW, NOW + 5, NOW + 10)):
        # The session is on for the first two cycles and withdrawn for the third
        rates = _cycle(my_predbat, minute, planned=dispatch)
        built_slots = copy.deepcopy(my_predbat.car_charging_slots[0])
        failed |= _check("t6 cycle {} no dispatch_rate".format(cycle), not any("dispatch_rate" in slot for slot in built_slots), "got {}".format(built_slots))
        my_predbat.rate_import = _session_rates(rates) if cycle < 2 else rates
        my_predbat.reprice_dispatch_slots_in_sessions()
        failed |= _check("t6 cycle {} left as built".format(cycle), my_predbat.car_charging_slots[0] == built_slots, "\nbuilt {}\ngot   {}".format(built_slots, my_predbat.car_charging_slots[0]))
    my_predbat.args["octopus_slot_low_rate"] = True

    return failed


class _StopFetch(Exception):
    """Raised by the test's hook to stop fetch_sensor_data() once the car's dispatches are priced."""


def _run_fetch(my_predbat):
    """
    The real fetch_sensor_data() prices an in-cap dispatch at a free session's 0p where the session overlaps it.
    """
    failed = False
    print("Test 7: fetch_sensor_data() prices the dispatch at the free session's rate")
    feed_id = "sensor.test_iog_session_car_rate_rates"
    slot_id = "binary_sensor.test_iog_session_car_rate_dispatching"
    # fetch_sensor_data() is stopped part way, so put back everything it touched before returning
    saved_state = dict(my_predbat.__dict__)
    saved_args = copy.deepcopy(my_predbat.args)
    dummy_items = my_predbat.ha_interface.dummy_items
    saved_items = {entity_id: dummy_items.get(entity_id) for entity_id in (feed_id, slot_id)}
    seen = {}

    def hook(save=True):
        """Record the car's slots and the import rates as they are once both are priced, then stop the fetch."""
        seen["slots"] = copy.deepcopy(my_predbat.car_charging_slots[0])
        seen["rates"] = dict(my_predbat.rate_import)
        raise _StopFetch()

    try:
        # A day rate with an off-peak night, so the dispatch rate (rate_min_base) is the night rate
        feed = []
        for period in range(-24 * 60, 3 * 24 * 60, 30):
            start = my_predbat.midnight_utc + timedelta(minutes=period)
            night = (period % (24 * 60)) < 5 * 60
            feed.append({"value_inc_vat": RATE_LOW if night else RATE_DAY, "valid_from": start.strftime(TIME_FORMAT), "valid_to": (start + timedelta(minutes=30)).strftime(TIME_FORMAT)})
        # A two hour dispatch from the next half hour but one, the free session over its first hour
        dispatch_start = (my_predbat.minutes_now // 30 + 2) * 30
        dispatch_end = dispatch_start + 120
        session_end = dispatch_start + 60
        dummy_items[feed_id] = {"state": str(RATE_DAY), "rates": feed}
        dummy_items[slot_id] = {"state": "off", "planned_dispatches": [_dispatch(my_predbat, dispatch_start, dispatch_end, kwh=-14.8)], "completed_dispatches": []}
        my_predbat.args["metric_octopus_import"] = feed_id
        my_predbat.args["octopus_intelligent_slot"] = slot_id
        my_predbat.args["octopus_intelligent_charging"] = True
        my_predbat.args["octopus_slot_low_rate"] = True
        my_predbat.args["octopus_slot_max"] = 12
        my_predbat.args["octopus_free_url"] = "http://test.invalid/free"
        my_predbat.rate_min_base = RATE_LOW
        session = {
            "start": (my_predbat.midnight_utc + timedelta(minutes=dispatch_start)).strftime(TIME_FORMAT),
            "end": (my_predbat.midnight_utc + timedelta(minutes=session_end)).strftime(TIME_FORMAT),
            "rate": 0,
        }
        my_predbat.download_octopus_free = lambda url: [dict(session)]
        my_predbat.io_confirmed_credit_update = hook
        # The shared fixture's sensor history can't feed the load and energy reads ahead of the rates, and they
        # play no part in them
        my_predbat.minute_data_load = lambda *args, **kwargs: ({}, 0)
        my_predbat.minute_data_import_export = lambda *args, **kwargs: {}
        try:
            my_predbat.fetch_sensor_data(save=False)
            failed |= _check("t7 fetch reached io_confirmed_credit_update()", False, "returned without pricing the car's slots")
        except _StopFetch:
            slots = seen["slots"]
            rates = seen["rates"]
            failed |= _check("t7 session at 0p", all(rates.get(minute) == 0 for minute in range(dispatch_start, session_end)), "rate {}".format(rates.get(dispatch_start)))
            failed |= _check("t7 dispatch at the dispatch rate after the session", all(rates.get(minute) == RATE_LOW for minute in range(session_end, dispatch_end)), "rate {}".format(rates.get(session_end)))
            got = [(slot["start"], slot["end"], slot["average"], slot.get("dispatch_rate")) for slot in slots if slot["kwh"] > 0]
            expected = [(dispatch_start, session_end, 0, RATE_LOW), (session_end, dispatch_end, RATE_LOW, RATE_LOW)]
            failed |= _check("t7 car slots priced at the session rate", got == expected, "\nexpected {}\ngot      {}".format(expected, got))
            for minute in range(dispatch_start, dispatch_end, 5):
                car_rate = in_car_slot(minute, 1, [slots])[1][0]
                failed |= _check("t7 no premium at minute {}".format(minute), car_rate <= rates.get(minute, 0), "car {} import {}".format(car_rate, rates.get(minute)))
    finally:
        for name in [name for name in my_predbat.__dict__ if name not in saved_state]:
            delattr(my_predbat, name)
        my_predbat.__dict__.update(saved_state)
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        for entity_id, item in saved_items.items():
            if item is None:
                dummy_items.pop(entity_id, None)
            else:
                dummy_items[entity_id] = item
    return failed


def test_iog_session_car_rate(my_predbat):
    """
    An Intelligent dispatch overlapping a free session is priced at the session rate within the cap, at the peak rate beyond it.
    """
    print("*** Running test: IOG session car rate")
    fields = STATE_FIELDS + ("octopus_intelligent_consider_full",)
    saved_state = {field: copy.deepcopy(getattr(my_predbat, field, None)) for field in fields}
    saved_args = {key: my_predbat.args.get(key) for key in ("octopus_slot_low_rate", "octopus_slot_max", "octopus_intelligent_slot")}
    try:
        _reset(my_predbat)
        my_predbat.args["octopus_slot_low_rate"] = True
        my_predbat.octopus_intelligent_consider_full = False
        failed = _run(my_predbat)
    finally:
        for key, value in saved_args.items():
            if value is None:
                my_predbat.args.pop(key, None)
            else:
                my_predbat.args[key] = value
        for field, value in saved_state.items():
            setattr(my_predbat, field, value)
    # Restores everything itself
    failed |= _run_fetch(my_predbat)
    print("*** IOG session car rate test {}".format("FAILED" if failed else "PASSED"))
    return failed
