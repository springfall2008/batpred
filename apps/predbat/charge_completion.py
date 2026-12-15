# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------

"""Refine the timing of an economically selected battery charge."""

from const import EXPORT_MODE_FREEZE, PREDICT_STEP, PV_SCENARIO_NOMINAL
from utils import dp2, pack_export_limit, remove_intersecting_windows

SOC_TOLERANCE_KWH = 0.02
COST_TOLERANCE = 0.02  # Currency minor units, as used for nominal plan pruning.


def charge_completion_threshold(plan, target):
    """Require the model's full SoC reading for a full charge, allowing tolerance at partial targets."""
    return round(target, 3) if round(target, 3) >= round(plan.soc_max, 3) else target - SOC_TOLERANCE_KWH


def restore_charge_completion(plan):
    """Unpack the ordinary plan for the next replan and remember an active, completed charge."""
    windows, limits = [], []
    hold = None
    day_shift = (plan.now_utc.date() - plan.plan_last_updated.date()).days * 1440 if plan.plan_last_updated else 0
    for window, limit in zip(plan.charge_window_best, plan.charge_limit_best):
        if "charge_complete_by" not in window:
            windows.append(window)
            limits.append(limit)
            continue
        start, end = window["start"] - day_shift, window["end"] - day_shift
        if 0 <= day_shift <= 1440 and start <= plan.minutes_now < end and plan.soc_kw >= limit - SOC_TOLERANCE_KWH:
            hold = (start, end, limit)
        original = window.get("charge_completion_original")
        if original is not None:
            start, end, average, target, original_limit = original
            windows.append({"start": start, "end": end, "average": average, "target": target})
            limits.append(original_limit)
    plan.charge_window_best = windows
    plan.charge_limit_best = limits
    return hold


def charge_completion_periods(plan):
    """Join adjacent low-rate slots and cut them at explicit controls or active exports."""
    periods = []
    for window in plan.low_rates_tariff:
        if periods and periods[-1]["end"] == window["start"]:
            periods[-1]["end"] = window["end"]
        else:
            periods.append(window.copy())

    manual = set(plan.manual_all_times)
    blocks = plan.export_window_best + [{"start": start, "end": start + plan.plan_interval_minutes} for start in manual]
    limits = plan.export_limits_best + [pack_export_limit(EXPORT_MODE_FREEZE)] * len(manual)
    _, windows = remove_intersecting_windows([1] * len(periods), periods, limits, blocks)
    horizon = plan.minutes_now + min(plan.end_record, plan.forecast_minutes - PREDICT_STEP)
    return [(window["start"], window["end"]) for window in windows if plan.minutes_now < window["end"] <= horizon]


def charge_completion_score(plan, limits, windows):
    """Score the economic model and, with low-power charging, check the nominal executed profile."""
    metric, _, cost, _, _, _, _, _ = plan.run_prediction_metric(limits, windows, plan.export_window_best, plan.export_limits_best, end_record=plan.end_record)
    if plan.set_charge_low_power:
        result = plan.prediction.run_prediction(limits, windows, plan.export_window_best, plan.export_limits_best, PV_SCENARIO_NOMINAL, plan.end_record, save="charge_completion")
        return metric, cost, result[0], result[11]
    return metric, cost, cost, plan.predict_soc


def charge_completion_trial(plan, index, start, end, deadline, target, baseline, replace=True):
    """Adopt one trial if it holds its target and passes both forecast and cost checks."""
    windows = plan.charge_window_best.copy()
    limits = plan.charge_limit_best.copy()
    original = None
    if replace:
        window = windows[index]
        # A flat record (also saved with the plan) lets the next replan recover the ordinary schedule.
        original = (window["start"], window["end"], window["average"], window.get("target", limits[index]), limits[index])
    price = dp2(sum(plan.rate_import.get(minute, plan.rate_min) for minute in range(start, end)) / (end - start))
    window = {"start": start, "end": end, "average": price, "target": target, "charge_complete_by": deadline, "charge_completion_original": original}
    windows[index : index + int(replace)] = [window]
    limits[index : index + int(replace)] = [target]
    trial_metric, trial_cost, trial_controlled_cost, trial_soc = charge_completion_score(plan, limits, windows)
    base_metric, base_cost, base_controlled_cost, base_soc = baseline
    # Treat a difference within the normal keep-plan threshold as a tie in the blended
    # objective, while protecting both predicted bills to within the simulation's rounding.
    metric_tolerance = max(COST_TOLERANCE, plan.metric_min_improvement_plan)
    if trial_metric > base_metric + metric_tolerance or trial_cost > base_cost + COST_TOLERANCE or trial_controlled_cost > base_controlled_cost + COST_TOLERANCE:
        return False

    start_sample = max(deadline, plan.minutes_now) - plan.minutes_now
    end_sample = end - plan.minutes_now
    minimum_soc = min(trial_soc.get(minute, 0) for minute in range(start_sample, end_sample + 1, PREDICT_STEP))
    effective_target = max(charge_completion_threshold(plan, target), base_soc.get(end_sample, 0) - SOC_TOLERANCE_KWH)
    if minimum_soc < effective_target:
        return False
    for minute, soc_max_percent in plan.all_active_keep_max.items():
        relative = minute - plan.minutes_now
        soc_ceiling = plan.soc_max * soc_max_percent / 100
        if trial_soc.get(relative, 0) > max(soc_ceiling, base_soc.get(relative, 0)) + SOC_TOLERANCE_KWH:
            return False

    plan.charge_window_best, plan.charge_limit_best = windows, limits
    plan.log("Charge timing: {:.3f} kWh by {}, window {} - {}".format(target, plan.time_abs_str(deadline), plan.time_abs_str(start), plan.time_abs_str(end)))
    return True


def apply_charge_completion(plan, margin, start_at_low_rate, preclip, hold=None):
    """Advance the last planned charge in each eligible period, leaving other decisions in place."""
    if not margin and not start_at_low_rate:
        return
    # The uncut targets record what the optimiser chose. Execution clipping can round a charge
    # ceiling up to full simply to merge slots. That is not a request for a new full charge.
    requested_limits, requested_windows = preclip[:2] if preclip else (plan.charge_limit_best, plan.charge_window_best)
    margin = ((margin + PREDICT_STEP - 1) // PREDICT_STEP) * PREDICT_STEP
    baseline = None
    for start, end in charge_completion_periods(plan):
        deadline = end - margin
        windows = plan.charge_window_best
        limits = plan.charge_limit_best
        active = [index for index, window in enumerate(windows) if limits[index] > 0 and window["start"] < end and window["end"] > max(start, plan.minutes_now)]
        if not active:
            if hold and hold[1] == end and start <= plan.minutes_now < end:
                # The charge can disappear from the economic plan as soon as the battery fills.
                # Keep its original target eligible for the remainder, and recheck tariff and cost.
                hold_start = max(start, hold[0])
                index = next((index for index, window in enumerate(windows) if window["start"] >= end), len(windows))
                baseline = baseline or charge_completion_score(plan, limits, windows)
                if charge_completion_trial(plan, index, hold_start, end, max(hold_start, deadline), hold[2], baseline, replace=False):
                    baseline = None
            continue

        index = active[-1]
        window = windows[index]
        if window["end"] > end or plan.is_freeze_charge(limits[index]):
            continue
        cutover = max(start, plan.minutes_now)
        if index:
            cutover = max(cutover, windows[index - 1]["end"])
        if window["start"] < start and start > plan.minutes_now:
            continue
        requested = next(
            (limit for candidate, limit in reversed(list(zip(requested_windows, requested_limits))) if limit > plan.reserve and candidate["start"] < window["end"] and candidate["end"] > max(start, window["start"])),
            0.0,
        )
        target = min(limits[index], requested)
        if target <= plan.reserve:
            continue

        baseline = baseline or charge_completion_score(plan, limits, windows)
        soc = baseline[3]
        threshold = charge_completion_threshold(plan, target)
        reached = next(
            (minute for minute in range(max(window["start"], cutover), end + 1, PREDICT_STEP) if soc.get(minute - plan.minutes_now, 0) >= threshold),
            end,
        )
        # Try advancing by roughly the time missed. If the estimate is short, offer one more
        # prediction step, one tariff interval and then the whole eligible period.
        estimated_start = max(cutover, window["start"] - max(0, reached - deadline))
        buffered_start = max(cutover, estimated_start - PREDICT_STEP)
        earlier_start = max(cutover, estimated_start - plan.plan_interval_minutes)
        starts = (estimated_start, buffered_start, earlier_start, cutover)
        if start_at_low_rate:
            starts = (cutover, estimated_start, buffered_start, earlier_start) if margin else (cutover,)
        deadlines = (deadline, end) if start_at_low_rate and deadline < end else (deadline,)
        accepted = False
        for complete_by in deadlines:
            for candidate_start in dict.fromkeys(starts):
                if candidate_start >= complete_by:
                    continue
                if charge_completion_trial(plan, index, candidate_start, end, complete_by, target, baseline):
                    baseline = None
                    accepted = True
                    break
            if accepted:
                break
