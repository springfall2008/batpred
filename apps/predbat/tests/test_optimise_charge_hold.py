# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Unit tests for the charge-and-hold optimisation pass.

optimise_charge_hold_pass prices plans that charge in the cheapest windows of a run of back-to-back
charge windows and then hold that charge through the rest of the run, ready for the peak after it.
The scenario below is the shape where nothing else finds that plan: a cheap night between a slightly
dearer evening and a slightly dearer day, all within a few pence of each other, and then a peak. Only
the night is cheap enough to pay for the round trip, and only if the battery is held through the day.
A price threshold that takes in the day windows also takes in the evening, which fills the battery at
the wrong price, and charging the night alone just spends the charge on the day's load.
"""

from prediction import Prediction
from tests.test_infra import reset_rates, reset_inverter, update_rates_import, clear_manual_times
from tests.test_kernel_parity import kernel_available

SOC_MAX = 10.0
RESERVE = 0.5
EVENING_RATE = 41.5
NIGHT_RATE = 38.0
DAY_RATE = 42.2
PEAK_RATE = 50.0


def charge_hold_windows(minutes_now, evening=8, night=16, day=32):
    """Back-to-back 15-minute windows: evening, then night, then day. Everything after them is the peak."""
    windows = []
    start = minutes_now
    for count, rate in ((evening, EVENING_RATE), (night, NIGHT_RATE), (day, DAY_RATE)):
        for _ in range(count):
            windows.append({"start": start, "end": start + 15, "average": rate})
            start += 15
    return windows


def setup_charge_hold(my_predbat, charge_window_best, peak_rate=PEAK_RATE, calculate_best_charge=True, set_charge_freeze_only=False, best_soc_max=0):
    """Configure my_predbat for a charge-and-hold test from an empty battery and an empty plan, returning the starting metric and cost."""
    reset_inverter(my_predbat)
    end_record = my_predbat.forecast_minutes
    my_predbat.end_record = end_record
    my_predbat.calculate_best_charge = calculate_best_charge
    my_predbat.calculate_best_export = False
    my_predbat.calculate_export_oncharge = True
    my_predbat.set_charge_freeze = False
    my_predbat.set_charge_freeze_only = set_charge_freeze_only
    my_predbat.soc_max = SOC_MAX
    my_predbat.soc_kw = RESERVE
    my_predbat.reserve = RESERVE
    my_predbat.best_soc_min = 0
    my_predbat.best_soc_max = best_soc_max
    my_predbat.metric_battery_cycle = 0
    clear_manual_times(my_predbat)
    my_predbat.iboost_enable = False
    my_predbat.iboost_plan = []
    my_predbat.num_cars = 0
    my_predbat.car_charging_slots = [[]]

    # 3.3 kW each way and the losses of a typical AC battery, about 81% round trip
    my_predbat.inverter_limit = 3.3 / 60.0
    my_predbat.battery_rate_max_charge = 3.3 / 60.0
    my_predbat.battery_rate_max_charge_dc = 3.3 / 60.0
    my_predbat.battery_rate_max_discharge = 3.3 / 60.0
    my_predbat.battery_rate_max_discharge_dc = 3.3 / 60.0
    my_predbat.battery_loss = 0.94
    my_predbat.battery_loss_discharge = 0.94
    my_predbat.inverter_loss = 0.96

    # The peak is everything outside the charge windows; export is worth nothing
    reset_rates(my_predbat, peak_rate, 0.0)
    update_rates_import(my_predbat, charge_window_best)

    # No solar and a flat 0.5 kW load
    pv_step = {}
    load_step = {}
    for minute in range(0, my_predbat.forecast_minutes, 5):
        pv_step[minute] = 0.0
        load_step[minute] = 0.5 / (60 / 5)
    my_predbat.load_minutes_step = load_step
    my_predbat.load_minutes_step10 = load_step
    my_predbat.pv_forecast_minute_step = pv_step
    my_predbat.pv_forecast_minute10_step = pv_step
    my_predbat.prediction = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)

    my_predbat.charge_window_best = charge_window_best
    my_predbat.charge_limit_best = [0.0] * len(charge_window_best)
    my_predbat.export_window_best = []
    my_predbat.export_limits_best = []
    return plan_metric(my_predbat)


def plan_metric(my_predbat, charge_limit=None):
    """Metric and cost of the current plan, or of the plan with charge_limit in its place."""
    if charge_limit is None:
        charge_limit = my_predbat.charge_limit_best
    metric, _, cost, _, _, _, _, _ = my_predbat.run_prediction_metric(charge_limit, my_predbat.charge_window_best, my_predbat.export_window_best, my_predbat.export_limits_best, end_record=my_predbat.end_record)
    return metric, cost


def run_pass(my_predbat, start_metric):
    """Run the pass from the current plan and return the metric it reports."""
    best_metric, _, _, _, _, _, _ = my_predbat.optimise_charge_hold_pass(len(my_predbat.charge_window_best), start_metric, 0, 0, 0, 0, 0, 0)
    return best_metric


def threshold_limits(windows, threshold):
    """What a single price threshold gives: charge to full in every window at or below it."""
    return [SOC_MAX if window["average"] <= threshold else 0.0 for window in windows]


def run_planner(my_predbat, windows, with_pass):
    """
    Plan the scenario end to end through optimise_all_windows, with the charge-and-hold pass in place or
    replaced by a stand-in that changes nothing. Returns the final metric and how often the pass ran.
    """
    calls = []
    real_pass = my_predbat.optimise_charge_hold_pass

    def spy(*args):
        """Count the call, then run the real pass or hand its inputs straight back."""
        calls.append(args)
        if with_pass:
            return real_pass(*args)
        return args[1:]

    setup_charge_hold(my_predbat, windows)
    my_predbat.calculate_second_pass = False
    my_predbat.debug_enable = False
    my_predbat.prediction_kernel_enable = kernel_available()[0]
    _, _, _, _, _, _, _, _, metric_keep, _, _ = my_predbat.run_prediction(my_predbat.charge_limit_best, windows, [], [], False, end_record=my_predbat.end_record)
    start_metric, _ = plan_metric(my_predbat)
    my_predbat.optimise_charge_hold_pass = spy
    try:
        my_predbat.optimise_all_windows(start_metric, metric_keep)
    finally:
        del my_predbat.optimise_charge_hold_pass
    end_metric, _ = plan_metric(my_predbat)
    return end_metric, len(calls)


def run_planner_tests(my_predbat, windows, night, day):
    """
    The pass is wired into optimise_all_windows: it runs once, and the planner reaches the charge-and-hold
    plan only through it. A plan pass or swap run after it may fine-tune the windows, so the test asks for
    the shape (night charges, morning holds) and a better metric rather than exact limits.
    """
    failed = False
    without_metric, without_calls = run_planner(my_predbat, windows, with_pass=False)
    without_limits = list(my_predbat.charge_limit_best)
    with_metric, with_calls = run_planner(my_predbat, windows, with_pass=True)
    limits = my_predbat.charge_limit_best

    if without_calls != 1 or with_calls != 1:
        print("ERROR: optimise_all_windows should run the charge-and-hold pass once, ran it {} and {} times".format(without_calls, with_calls))
        failed = True
    if not with_metric < without_metric - 1.0:
        print("ERROR: the planner should do better with the pass, metric with {} without {} (limits without {})".format(with_metric, without_metric, without_limits))
        failed = True
    if not any(limits[n] > RESERVE for n in night):
        print("ERROR: planned end to end, the night windows should charge, limits {}".format(limits))
        failed = True
    if not all(limits[n] > RESERVE for n in day[: len(day) // 2]):
        print("ERROR: planned end to end, the morning windows should hold the charge, limits {}".format(limits))
        failed = True
    return failed


def run_optimise_charge_hold_tests(my_predbat):
    """Run the charge-and-hold pass tests and return True on failure."""
    print("**** Running Optimise charge and hold tests ****")
    failed = False
    windows = charge_hold_windows(my_predbat.minutes_now)
    evening = [n for n, window in enumerate(windows) if window["average"] == EVENING_RATE]
    night = [n for n, window in enumerate(windows) if window["average"] == NIGHT_RATE]
    day = [n for n, window in enumerate(windows) if window["average"] == DAY_RATE]

    # ---------------------------------------------------------------------------------------------
    # The scenario has the shape the pass exists for: no single price threshold beats doing nothing
    # ---------------------------------------------------------------------------------------------
    start_metric, start_cost = setup_charge_hold(my_predbat, windows)
    for threshold in (NIGHT_RATE, EVENING_RATE, DAY_RATE):
        metric, _ = plan_metric(my_predbat, threshold_limits(windows, threshold))
        if metric < start_metric:
            print("ERROR: scenario broken, charging at or below {} already beats an empty plan ({} < {})".format(threshold, metric, start_metric))
            failed = True

    # ---------------------------------------------------------------------------------------------
    # The pass charges in the night, holds through the day, and leaves the evening alone
    # ---------------------------------------------------------------------------------------------
    reported_metric = run_pass(my_predbat, start_metric)
    end_metric, end_cost = plan_metric(my_predbat)
    limits = my_predbat.charge_limit_best
    if not end_metric < start_metric - 1.0:
        print("ERROR: charge and hold expected to improve the metric, start {} end {}".format(start_metric, end_metric))
        failed = True
    if not end_cost < start_cost:
        print("ERROR: charge and hold expected to lower the cost, start {} end {}".format(start_cost, end_cost))
        failed = True
    if abs(reported_metric - end_metric) > 0.01:
        print("ERROR: the pass reported metric {} but the plan it left scores {}".format(reported_metric, end_metric))
        failed = True
    if any(limits[n] > 0 for n in evening):
        print("ERROR: the evening windows should not charge, limits {}".format([limits[n] for n in evening]))
        failed = True
    if not any(limits[n] > RESERVE for n in night):
        print("ERROR: the night windows should charge, limits {}".format([limits[n] for n in night]))
        failed = True
    if not all(limits[n] > RESERVE for n in day[: len(day) // 2]):
        print("ERROR: the morning windows should hold the charge, limits {}".format([limits[n] for n in day]))
        failed = True

    # ---------------------------------------------------------------------------------------------
    # best_soc_max caps the target, as it does in the detailed pass, and the pass still finds a plan under it
    # ---------------------------------------------------------------------------------------------
    capped_soc = 4.0
    start_metric, _ = setup_charge_hold(my_predbat, windows, best_soc_max=capped_soc)
    end_metric = run_pass(my_predbat, start_metric)
    my_predbat.best_soc_max = 0
    if max(my_predbat.charge_limit_best) > capped_soc:
        print("ERROR: best_soc_max {} should cap the target, got limits {}".format(capped_soc, my_predbat.charge_limit_best))
        failed = True
    if not end_metric < start_metric:
        print("ERROR: charge and hold under best_soc_max expected to improve the metric, start {} end {}".format(start_metric, end_metric))
        failed = True

    # ---------------------------------------------------------------------------------------------
    # Never worse: with a peak no dearer than the day there is nothing to gain, so the plan is unchanged
    # ---------------------------------------------------------------------------------------------
    start_metric, _ = setup_charge_hold(my_predbat, windows, peak_rate=DAY_RATE)
    end_metric = run_pass(my_predbat, start_metric)
    if my_predbat.charge_limit_best != [0.0] * len(windows):
        print("ERROR: no peak, so the plan should be unchanged, got {}".format(my_predbat.charge_limit_best))
        failed = True
    if end_metric != start_metric:
        print("ERROR: no peak, so the metric should be unchanged, start {} end {}".format(start_metric, end_metric))
        failed = True

    # ---------------------------------------------------------------------------------------------
    # Guards: charge optimisation off, or no grid charging allowed, leave the plan alone
    # ---------------------------------------------------------------------------------------------
    for label, kwargs in (("calculate_best_charge off", {"calculate_best_charge": False}), ("set_charge_freeze_only on", {"set_charge_freeze_only": True})):
        start_metric = setup_charge_hold(my_predbat, windows, **kwargs)[0]
        run_pass(my_predbat, start_metric)
        if my_predbat.charge_limit_best != [0.0] * len(windows):
            print("ERROR: {} should leave the plan unchanged, got {}".format(label, my_predbat.charge_limit_best))
            failed = True

    # ---------------------------------------------------------------------------------------------
    # Runs: a gap between windows ends a run, and a run of a single window is left out
    # ---------------------------------------------------------------------------------------------
    minutes_now = my_predbat.minutes_now
    gapped = [
        {"start": minutes_now, "end": minutes_now + 15, "average": NIGHT_RATE},
        {"start": minutes_now + 15, "end": minutes_now + 30, "average": NIGHT_RATE},
        {"start": minutes_now + 60, "end": minutes_now + 75, "average": NIGHT_RATE},
        {"start": minutes_now + 90, "end": minutes_now + 105, "average": NIGHT_RATE},
        {"start": minutes_now + 105, "end": minutes_now + 120, "average": NIGHT_RATE},
    ]
    setup_charge_hold(my_predbat, gapped)
    runs = my_predbat.charge_hold_runs(len(gapped))
    if runs != [[0, 1], [3, 4]]:
        print("ERROR: expected runs [[0, 1], [3, 4]], got {}".format(runs))
        failed = True

    # ---------------------------------------------------------------------------------------------
    # End to end through optimise_all_windows
    # ---------------------------------------------------------------------------------------------
    failed |= run_planner_tests(my_predbat, charge_hold_windows(my_predbat.minutes_now), night, day)

    if failed:
        print("**** Optimise charge and hold tests FAILED ****")
    else:
        print("**** Optimise charge and hold tests passed ****")
    return failed
