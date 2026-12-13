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

from tests.test_octopus_dispatch_hold import RATE_DAY, RATE_LOW, STATE_FIELDS, _check, _cycle, _dispatch, _reset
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
    rates = _cycle(my_predbat, NOW, planned=dispatch)
    failed |= _check_slots("t1 built at the dispatch rate", my_predbat, [_slot(DISPATCH_START, DISPATCH_END, 19.2, RATE_LOW, 29.2)])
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

    print("Test 3: the session withdrawn, the slot goes back to the dispatch rate")
    my_predbat.rate_import = rates
    my_predbat.reprice_dispatch_slots_in_sessions()
    restored = [
        _slot(DISPATCH_START, SESSION_END, 11.52, RATE_LOW, 21.52, dispatch_rate=RATE_LOW),
        _slot(SESSION_END, DISPATCH_END, 7.68, RATE_LOW, 29.2, dispatch_rate=RATE_LOW),
    ]
    failed |= _check_slots("t3 back at the dispatch rate", my_predbat, restored)

    print("Test 4: no session, an in-cap dispatch is left as it is")
    rates = _cycle(my_predbat, NOW, planned=dispatch)
    my_predbat.rate_import = rates
    my_predbat.reprice_dispatch_slots_in_sessions()
    failed |= _check_slots("t4 untouched", my_predbat, [_slot(DISPATCH_START, DISPATCH_END, 19.2, RATE_LOW, 29.2)])

    print("Test 5: beyond the cap the car keeps the peak rate, and its premium is the one today_cost() charges")
    my_predbat.args["octopus_slot_max"] = 2  # One hour: 13:30-14:30 in the cap, 14:30-16:00 beyond it
    rates = _cycle(my_predbat, NOW, planned=dispatch)
    failed |= _check_slots(
        "t5 built",
        my_predbat,
        [_slot(DISPATCH_START, 870, 7.68, RATE_LOW, 17.68), _slot(870, DISPATCH_END, 11.52, RATE_DAY, 29.2, over_cap=True)],
    )
    my_predbat.rate_import = _session_rates(rates)
    my_predbat.reprice_dispatch_slots_in_sessions()
    failed |= _check_slots(
        "t5 priced",
        my_predbat,
        [_slot(DISPATCH_START, 870, 7.68, 0, 17.68, dispatch_rate=RATE_LOW), _slot(870, DISPATCH_END, 11.52, RATE_DAY, 29.2, over_cap=True)],
    )
    over_cap = my_predbat.octopus_over_cap_minutes(0, my_predbat.octopus_slots[0])
    for minute in range(DISPATCH_START, DISPATCH_END, 5):
        expected = my_predbat.over_cap_premium(over_cap, minute, 1.0)
        failed |= _check("t5 premium at minute {}".format(minute), abs(_premium(my_predbat, minute) - expected) < 1e-9, "got {} today_cost() charges {}".format(_premium(my_predbat, minute), expected))
    failed |= _check("t5 over-cap premium in the session", _premium(my_predbat, 880) == RATE_DAY, "got {}".format(_premium(my_predbat, 880)))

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
    print("*** IOG session car rate test {}".format("FAILED" if failed else "PASSED"))
    return failed
