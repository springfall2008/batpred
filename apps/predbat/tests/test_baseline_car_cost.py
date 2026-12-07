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
A car outside the CT clamp (car_energy_reported_load off) pays for its import in the baselines too.

today_cost() bills the car's energy from its own sensor (#6023), but a Prediction run - what
calculate_yesterday()'s "Predbat disabled" and "no PV/battery" baselines are built from - only used
the bypassed car energy to reduce export income and never charged for the car's import, so
savings_yesterday_predbat and savings_yesterday_pvbat were understated by about the car's cost on
every charging day (#6601). The prediction now costs the bypassed car energy at the slot's own
rate, the same rate today_cost() charges it at.
"""

from const import PV_SCENARIO_NOMINAL
from prediction import Prediction
from tests.test_infra import reset_inverter, reset_rates
from tests.test_kernel_parity import kernel_available

# One car charging this much over one hour, starting now
CAR_KW = 7.0
IMPORT_RATE = 10.0


def _run_car(my_predbat, reported_as_load, rate, slot_rate=None):
    """Charge one car for an hour at IMPORT_RATE with no PV, no house load and an empty battery; return the metric (pence).

    `slot_rate` overrides the slot's `average` (and marks it octopus, the only kind in_car_slot returns a
    rate for), so the car's own rate can differ from the house's import rate.
    """
    reset_inverter(my_predbat)
    reset_rates(my_predbat, rate, 5.0)
    my_predbat.prediction_kernel_enable = False
    my_predbat.soc_kw = 0.0
    my_predbat.reserve = 0.0
    now = my_predbat.minutes_now
    my_predbat.num_cars = 1
    if slot_rate is None:
        slot = {"start": now, "end": now + 60, "kwh": CAR_KW, "average": rate, "octopus": False}
    else:
        slot = {"start": now, "end": now + 60, "kwh": CAR_KW, "average": slot_rate, "octopus": True}
    my_predbat.car_charging_slots = [[slot]]
    my_predbat.car_charging_soc = [0.0]
    my_predbat.car_charging_limit = [100.0]
    my_predbat.car_charging_limit_model = None
    my_predbat.car_charging_loss = 1.0
    my_predbat.car_energy_reported_load = reported_as_load
    my_predbat.car_charging_from_battery = True
    zero = {minute: 0.0 for minute in range(0, my_predbat.forecast_minutes, 5)}
    my_predbat.prediction = Prediction(my_predbat, zero, zero, zero, zero)
    result = my_predbat.run_prediction([], [], [], [], PV_SCENARIO_NOMINAL, end_record=my_predbat.forecast_minutes)
    return result[0]


def run_baseline_car_cost_tests(my_predbat):
    """
    The baselines cost a car outside the CT clamp at its slot rate, as today_cost() does (#6601).
    """
    print("\n**** Baseline cost of a car outside the CT clamp ****")
    failed = 0
    available, required_failure = kernel_available()
    if required_failure:
        failed += 1

    expected = CAR_KW * IMPORT_RATE

    # Inside the clamp the car is house load and is costed through the import the load causes
    metric = _run_car(my_predbat, True, IMPORT_RATE)
    if abs(metric - expected) > 0.1:
        print("  ERROR: car inside the clamp costed {:.2f}p, expected {:.2f}p".format(metric, expected))
        failed += 1
    else:
        print("  OK: car inside the clamp costed {:.2f}p".format(metric))

    # Outside the clamp the car is no longer house load, but the baseline must still pay for its
    # import at the slot's rate - this was the bug: it paid nothing at all
    metric = _run_car(my_predbat, False, IMPORT_RATE)
    if abs(metric - expected) > 0.1:
        print("  ERROR: car outside the clamp costed {:.2f}p, expected {:.2f}p (#6601)".format(metric, expected))
        failed += 1
    else:
        print("  OK: car outside the clamp costed {:.2f}p".format(metric))

    # The car pays the rate of its own slot when that is the dearer side of the max(): a 15p octopus slot
    # under the house's 10p import bills at 15p - the octopus flag is what makes in_car_slot return the
    # slot's rate at all, so without it car_rate_slot stays 0 and this case collapses to the import rate
    metric = _run_car(my_predbat, False, IMPORT_RATE, slot_rate=15.0)
    if abs(metric - CAR_KW * 15.0) > 0.1:
        print("  ERROR: car outside the clamp at a 15p slot costed {:.2f}p, expected {:.2f}p".format(metric, CAR_KW * 15.0))
        failed += 1
    else:
        print("  OK: car outside the clamp at a 15p slot costed {:.2f}p".format(metric))

    # And a slot cheaper than the house's import: the car is billed at the import rate's 10p side of the
    # max(), matching the on-clamp path (import_rate + car_rate_premium floors at the house's rate)
    metric = _run_car(my_predbat, False, IMPORT_RATE, slot_rate=5.0)
    if abs(metric - CAR_KW * IMPORT_RATE) > 0.1:
        print("  ERROR: car outside the clamp at a 5p slot costed {:.2f}p, expected {:.2f}p".format(metric, CAR_KW * IMPORT_RATE))
        failed += 1
    else:
        print("  OK: car outside the clamp at a 5p slot costed {:.2f}p".format(metric))

    if failed:
        print("\n**** baseline_car_cost tests: FAILED ({} failures) ****".format(failed))
    else:
        print("\n**** baseline_car_cost tests: PASSED ****")
    return failed
