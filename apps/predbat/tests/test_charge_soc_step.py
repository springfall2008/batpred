# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""Tests that the charge optimiser's SoC step grows with the battery so it tries at most CHARGE_SOC_STEPS_MAX levels (#6454).

A battery size estimate 1000x too large (thousands of kWh) used to make optimise_charge_limit() try a level every
best_soc_step (0.25 kWh) - tens of thousands of predictions per window - and the plan never finished.
"""

from const import CHARGE_SOC_STEPS_MAX
from tests.test_infra import reset_inverter


class _StopOptimise(Exception):
    """Raised by the stubbed prediction to stop optimise_charge_limit() once its candidate levels are known."""


class _StubResult:
    """Stands in for a launched prediction; its result is never needed."""

    def get(self):
        """Stop the optimiser: the candidates have all been launched by now."""
        raise _StopOptimise()


def _count_candidates(my_predbat, soc_max):
    """Return the distinct SoC levels optimise_charge_limit() launches a prediction for at this soc_max."""
    my_predbat.soc_max = soc_max
    my_predbat.reserve = soc_max * 0.1
    my_predbat.best_soc_min = 0
    my_predbat.best_soc_max = 0
    tried = set()

    def stub_launch(try_soc, *args, **kwargs):
        """Record the candidate instead of running a prediction."""
        tried.add(try_soc)
        return _StubResult()

    original = my_predbat.launch_run_prediction_charge
    my_predbat.launch_run_prediction_charge = stub_launch
    try:
        charge_window = [{"start": my_predbat.minutes_now + 60, "end": my_predbat.minutes_now + 240, "average": 10}]
        my_predbat.optimise_charge_limit(0, 1, [soc_max], charge_window, [], [], all_n=[0], end_record=my_predbat.end_record)
    except _StopOptimise:
        pass
    finally:
        my_predbat.launch_run_prediction_charge = original
    return len(tried)


def run_charge_soc_step_tests(my_predbat):
    """Run the charge optimiser step tests. Returns True on failure."""
    print("**** Running charge SoC step tests ****")
    failed = False

    from unit_test import create_predbat

    my_predbat = create_predbat()
    reset_inverter(my_predbat)
    base_step = my_predbat.best_soc_step

    # Up to best_soc_step * CHARGE_SOC_STEPS_MAX the step is unchanged, so normal batteries plan exactly as before
    for soc_max, expected in [(5.0, base_step), (10.0, base_step), (base_step * CHARGE_SOC_STEPS_MAX, base_step), (50.0, 50.0 / CHARGE_SOC_STEPS_MAX), (4515.12, 4515.12 / CHARGE_SOC_STEPS_MAX)]:
        my_predbat.soc_max = soc_max
        step = my_predbat.charge_soc_step()
        if abs(step - expected) > 1e-9:
            print("ERROR: soc_max {} kWh should give step {} but gave {}".format(soc_max, expected, step))
            failed = True

    # The candidate count is bounded however large soc_max is; at 4515 kWh the old fixed step would try about 16,000 levels
    for soc_max in [10.0, 4515.12]:
        count = _count_candidates(my_predbat, soc_max)
        print("soc_max {} kWh: {} candidate levels".format(soc_max, count))
        if count > CHARGE_SOC_STEPS_MAX + 3:
            print("ERROR: soc_max {} kWh tried {} levels, more than {}".format(soc_max, count, CHARGE_SOC_STEPS_MAX + 3))
            failed = True
        if count < 10:
            print("ERROR: soc_max {} kWh tried only {} levels, the search should still span the battery".format(soc_max, count))
            failed = True

    if not failed:
        print("**** Charge SoC step tests passed ****")
    return failed
