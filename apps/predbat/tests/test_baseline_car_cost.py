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

from const import PV_SCENARIO_NOMINAL, PV_SCENARIO_PV10
from prediction import Prediction
from tests.test_infra import reset_inverter, reset_rates
from tests.test_kernel_parity import kernel_available

# One car charging this much over one hour, starting now
CAR_KW = 7.0
IMPORT_RATE = 10.0


def _run_car(my_predbat, reported_as_load, rate, octopus=False, rate_in_slot=None, gone=False, pv_kwh=0.0, load_kwh=0.0, full_battery=False):
    """Charge one car for an hour with no PV, no house load and an empty battery; return the metric (pence).

    The house import rate is always IMPORT_RATE (10p). `rate` is the slot's average, and `octopus`
    makes in_car_slot() report it - only then does car_rate_slot carry the slot's own rate, as it
    does for an Octopus Intelligent slot. `rate_in_slot` overrides the import rate reset (5p) for
    the beyond-cap IOG case where the slot, not the house, holds the higher rate."""
    reset_inverter(my_predbat)
    reset_rates(my_predbat, rate_in_slot if rate_in_slot is not None else rate, 5.0)
    my_predbat.prediction_kernel_enable = False
    if full_battery:
        # Full battery, no charge or discharge windows: the battery stays idle for
        # the hour, so the car's bill is the only thing the PV surplus can act on
        # (an empty battery charges from the surplus instead and muddies it).
        my_predbat.soc_kw = my_predbat.soc_max
    else:
        my_predbat.soc_kw = 0.0
    my_predbat.reserve = 0.0
    now = my_predbat.minutes_now
    my_predbat.num_cars = 1
    my_predbat.car_charging_slots = [[{"start": now, "end": now + 60, "kwh": CAR_KW, "average": rate, "octopus": octopus}]]
    my_predbat.car_charging_soc = [0.0]
    my_predbat.car_charging_limit = [100.0]
    my_predbat.car_charging_limit_model = None
    my_predbat.car_charging_loss = 1.0
    my_predbat.car_energy_reported_load = reported_as_load
    my_predbat.car_charging_from_battery = True
    scenario = PV_SCENARIO_NOMINAL
    if gone:
        # A dispatch assumed gone: PV10 with io_adjusted set for the slot's hour, as test_kernel_parity's
        # car_dispatch_gone cases set it up. Set before Prediction is built: it copies io_adjusted
        # at construction.
        scenario = PV_SCENARIO_PV10
        now = my_predbat.minutes_now
        my_predbat.io_adjusted = {minute: 1 for minute in range(now, now + 60)}
        my_predbat.rate_max = IMPORT_RATE
        my_predbat.rate_import_tariff_max = IMPORT_RATE
    pv = {minute: 0.0 for minute in range(0, my_predbat.forecast_minutes, 5)}
    load = {minute: 0.0 for minute in range(0, my_predbat.forecast_minutes, 5)}
    if pv_kwh:
        # Only the car's own hour, on the 0-based simulation minutes: run_prediction reads the PV
        # dict by the 0-based simulation minute while the slot's start/end are absolute, so the
        # surplus must sit on minutes 0..60 to land inside the car's hour. The array is kWh per
        # 5-minute step, so 12 steps at pv_kwh/12 are pv_kwh kWh inside the slot and nothing after it.
        for minute in range(0, 60, 5):
            pv[minute] = pv_kwh / 12.0
    if load_kwh:
        # Same 0-based indexing as the PV above: the load meets the car in its own hour too.
        for minute in range(0, 60, 5):
            load[minute] = load_kwh / 12.0
    my_predbat.prediction = Prediction(my_predbat, pv, pv, load, load)
    result = my_predbat.prediction.run_prediction([], [], [], [], scenario, end_record=my_predbat.forecast_minutes)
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

    # The car pays the rate of its own slot when the slot is the more expensive side of max(), not
    # only the house's import rate: an Octopus Intelligent slot at 10p against a 5p import must
    # cost 70p, i.e. max(5p, 10p) per kWh, not the 5p the house rate alone would give (#6601)
    metric = _run_car(my_predbat, False, IMPORT_RATE, octopus=True, rate_in_slot=5.0)
    if abs(metric - CAR_KW * IMPORT_RATE) > 0.1:
        print("  ERROR: car outside the clamp in a 10p octopus slot on a 5p import costed {:.2f}p, expected {:.2f}p".format(metric, CAR_KW * IMPORT_RATE))
        failed += 1
    else:
        print("  OK: car outside the clamp in a 10p octopus slot on a 5p import costed {:.2f}p".format(metric))

    # The dispatch-gone scenario costs the car too: the same car outside the clamp, with the
    # dispatch gone, must pay the slot's own rate at the max() the gone branch charges - not
    # go un-costed while its on-clamp counterpart pays max(dispatch_rate, car_rate_slot)
    metric = _run_car(my_predbat, False, IMPORT_RATE, octopus=True, rate_in_slot=5.0, gone=True)
    if abs(metric - CAR_KW * IMPORT_RATE) > 0.1:
        print("  ERROR: car outside the clamp in a gone dispatch costed {:.2f}p, expected {:.2f}p".format(metric, CAR_KW * IMPORT_RATE))
        failed += 1
    else:
        print("  OK: car outside the clamp in a gone dispatch costed {:.2f}p".format(metric))

    # The proration the metric block mirrors from car_outside_clamp_energy(): with a PV surplus
    # smaller than the car's draw (0 < export < car) inside the car's charging window, the export
    # feeds the car first and only the remainder is billed, so each kWh of surplus under the
    # car's ceiling displaces a billed kWh at the slot's own rate - 70p becomes 45p against a
    # 2.5 kWh surplus. The PV sits on the simulation minutes 0..60, inside the car's hour: placed
    # on now..now+60 it exports twelve hours after the car, and the case would pass for the wrong
    # reason - 70p less 12.5p of export income - without ever exercising the proration. The
    # all-zero PV cases above cannot see this either: a missing fed_by_export term gives 70p, a
    # sign error in it gives more than 70p, and a doubled one less than 45p - all fail here.
    metric_partial = _run_car(my_predbat, False, IMPORT_RATE, pv_kwh=2.5, full_battery=True)
    metric_no_pv = _run_car(my_predbat, False, IMPORT_RATE, full_battery=True)
    expected_partial = metric_no_pv - 2.5 * IMPORT_RATE
    if abs(metric_partial - expected_partial) > 0.1:
        print("  ERROR: car against a partial export costed {:.2f}p, expected {:.2f}p (no-PV {:.2f}p less the 2.5 kWh surplus displacing billed import at the slot rate)".format(metric_partial, expected_partial, metric_no_pv))
        failed += 1
    else:
        print("  OK: car against a partial export costed {:.2f}p (no-PV {:.2f}p, surplus displacing billed import at the slot rate)".format(metric_partial, metric_no_pv))

    if failed:
        print("\n**** baseline_car_cost tests: FAILED ({} failures) ****".format(failed))
    else:
        print("\n**** baseline_car_cost tests: PASSED ****")
    return failed
