# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Unit tests for the pairwise export-window swap optimisation pass.

optimise_swap_export moves an export later in the day when doing so costs no more than
metric_min_improvement_swap (default -0.25p, i.e. a small regression is accepted to defer the
export). Holding charge for longer hedges against the forecast being wrong, so a later export of
equal value is always preferred.

The pass can only defer exports that exist when it runs, so these tests also pin its position in
optimise_all_windows: it has to run after every pass that can turn an export on, otherwise the
exports those passes add are never considered for deferral (#4478). The budgeted plan pass in particular
only reaches the near-term windows, so it can only ever add exports at the front - exactly the ones this
pass exists to push back.

The file also hosts the optimise_detailed_pass tests: the per-window refinement pass runs just before
the swaps in optimise_all_windows, and its debug narration is the only place several of its guard
branches (the high-price charge skip, the low-price export skip, the per-band first-window line) can
be observed from the outside.
"""

from tests.test_infra import reset_rates, reset_inverter, update_rates_export, clear_manual_times
from const import EXPORT_MODE_IDLE, EXPORT_MODE_TARGET
from utils import export_mode_of, export_target_of, pack_export_limit
from prediction import Prediction

# Export limits in the planner's own (mode, target, power) form: export down to 0%, or window off
EXPORT_FULL = pack_export_limit(EXPORT_MODE_TARGET, 0)
EXPORT_OFF = pack_export_limit(EXPORT_MODE_IDLE)


def setup_swap_export(
    my_predbat,
    export_window_best,
    export_limits_best,
    rate_import=30.0,
    rate_export=15.0,
    battery_size=10.0,
    battery_soc=10.0,
    export_rate=10.0,
):
    """Configure my_predbat for an export-swap test and return the starting metric and cost."""
    end_record = my_predbat.forecast_minutes
    my_predbat.end_record = end_record
    my_predbat.calculate_best_charge = True
    my_predbat.calculate_best_export = True
    my_predbat.calculate_export_oncharge = True
    my_predbat.set_export_freeze = True
    my_predbat.soc_max = battery_size
    my_predbat.soc_kw = battery_soc
    my_predbat.reserve = 0.0
    my_predbat.best_soc_keep = 0.0
    clear_manual_times(my_predbat)
    my_predbat.iboost_enable = False
    my_predbat.iboost_plan = []
    my_predbat.iboost_on_export = False
    my_predbat.car_charging_from_battery = True
    my_predbat.num_cars = 0
    my_predbat.car_charging_slots = [[]]
    my_predbat.metric_min_improvement_swap = -0.25

    # A generous battery export rate so a 30 minute window can move a meaningful amount of energy
    my_predbat.battery_rate_max_discharge = export_rate / 60.0
    my_predbat.battery_rate_max_export = export_rate / 60.0

    reset_rates(my_predbat, rate_import, rate_export)
    update_rates_export(my_predbat, export_window_best)

    # No solar and a small flat load
    pv_step = {}
    load_step = {}
    for minute in range(0, my_predbat.forecast_minutes, 5):
        pv_step[minute] = 0.0
        load_step[minute] = 0.2 / (60 / 5)
    my_predbat.load_minutes_step = load_step
    my_predbat.load_minutes_step10 = load_step
    my_predbat.pv_forecast_minute_step = pv_step
    my_predbat.pv_forecast_minute10_step = pv_step
    my_predbat.prediction = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)
    my_predbat.debug_enable = False

    my_predbat.charge_window_best = []
    my_predbat.charge_limit_best = []
    my_predbat.export_window_best = export_window_best
    my_predbat.export_limits_best = list(export_limits_best)

    best_metric, _, best_cost, _, _, _, _, _ = my_predbat.run_prediction_metric(my_predbat.charge_limit_best, my_predbat.charge_window_best, my_predbat.export_window_best, my_predbat.export_limits_best, end_record=end_record)
    return best_metric, best_cost


def _record_pass_order(my_predbat):
    """Stub out every optimisation pass so optimise_all_windows just records the call order.

    Returns (order, restore): order is the list the stubs append to, filled in when
    optimise_all_windows is called, and restore() puts the real methods back. my_predbat is shared
    across the whole test run, so leaving the stubs in place would break every later test.
    """
    order = []
    stubbed = (
        "optimise_levels_pass",
        "optimise_detailed_pass",
        "optimise_plan_pass",
        "optimise_solar",
        "optimise_swap_export",
        "optimise_swap_charge",
        "optimise_charge_windows_reset",
        "optimise_charge_windows_manual",
        "plan_write_debug",
    )
    saved = {name: my_predbat.__dict__.get(name, None) for name in stubbed}

    def restore():
        """Remove the stubs so the class methods are visible again."""
        for name, value in saved.items():
            if value is None:
                my_predbat.__dict__.pop(name, None)
            else:
                my_predbat.__dict__[name] = value

    def stub(name, result):
        """Build a recording stub returning a fixed result."""

        def _call(*args, **kwargs):
            """Record the call and return the canned result."""
            order.append(name)
            return result

        return _call

    zeros12 = tuple([0.0] * 12)
    zeros8 = tuple([0.0] * 8)
    zeros6 = tuple([0.0] * 6)

    my_predbat.optimise_levels_pass = stub("levels", zeros12)
    my_predbat.optimise_detailed_pass = stub("detailed", zeros8)
    my_predbat.optimise_plan_pass = stub("plan_pass", zeros6)
    my_predbat.optimise_solar = stub("solar", zeros6)
    my_predbat.optimise_swap_export = stub("swap_export", None)
    my_predbat.optimise_swap_charge = stub("swap_charge", None)

    # Passes that are not part of the ordering under test but would otherwise touch the plan
    my_predbat.optimise_charge_windows_reset = lambda reset_all: None
    my_predbat.optimise_charge_windows_manual = lambda: None
    my_predbat.plan_write_debug = lambda *args, **kwargs: None

    return order, restore


class _RecordingLimits(list):
    """An export_limits_best that logs every element write, so a test can see when the plan changes"""

    def __init__(self, values, events):
        super().__init__(values)
        self.events = events

    def __setitem__(self, index, value):
        """Record the write, then store the value as a plain list would"""
        self.events.append(("set", index))
        super().__setitem__(index, value)


def _test_partner_swaps_batched_first_pass_kept(my_predbat):
    """A target's partner swaps are priced as one batch, so the plan must not change while trials are
    queued, each trial must change only its partner and the target, and of several passing swaps the
    earliest partner must be kept - the swap a one-at-a-time search stopped at.

    Four equally priced windows exporting in the first two: for target 3 both partners 0 and 1 pass,
    and partner 0 must be the one applied. The partners are 20 minutes with a gap before each, against
    the target's 30, so every trial moves its partner's start back to its end less 30: a start applied
    to the live plan while trials are still queued then shows up as a plan change."""
    failed = False
    now = my_predbat.minutes_now
    export_window_best = [
        {"start": now + 10, "end": now + 30, "average": 15.0},
        {"start": now + 40, "end": now + 60, "average": 15.0},
        {"start": now + 60, "end": now + 90, "average": 15.0},
        {"start": now + 90, "end": now + 120, "average": 15.0},
    ]
    setup_swap_export(my_predbat, export_window_best, export_limits_best=[EXPORT_FULL, EXPORT_FULL, EXPORT_OFF, EXPORT_OFF])

    events = []
    my_predbat.export_limits_best = _RecordingLimits(my_predbat.export_limits_best, events)
    real_launch = my_predbat.launch_run_prediction_metric
    real_get = my_predbat.get_run_prediction_metric
    # Window starts as they stood when the current batch began. A start moved while trials are queued is
    # as much a plan change as a limit write: an earlier trial's untouched windows share their dicts with
    # the live plan, so it would be priced against a start that changed after it was queued
    batch_starts = []

    def record_moved_starts():
        """Log a plan write for every window whose start has moved since the current batch began"""
        for n, window in enumerate(my_predbat.export_window_best):
            if window["start"] != batch_starts[n]:
                events.append(("set_start", n))

    def launch(charge_limit, charge_window, export_window, export_limits, end_record):
        """Record which windows this trial changes relative to the plan as it stands"""
        if not batch_starts:
            batch_starts.extend(window["start"] for window in my_predbat.export_window_best)
        record_moved_starts()
        changed = [n for n in range(len(export_limits)) if export_limits[n] != my_predbat.export_limits_best[n] or export_window[n]["start"] != my_predbat.export_window_best[n]["start"]]
        events.append(("launch", changed))
        return real_launch(charge_limit, charge_window, export_window, export_limits, end_record)

    def get(handles):
        """Check no start moved while the batch was queued, then read the results"""
        if batch_starts:
            record_moved_starts()
            batch_starts.clear()
        events.append(("get",))
        return real_get(handles)

    my_predbat.launch_run_prediction_metric = launch
    my_predbat.get_run_prediction_metric = get
    try:
        my_predbat.optimise_swap_export(0, len(export_window_best))
    finally:
        del my_predbat.launch_run_prediction_metric
        del my_predbat.get_run_prediction_metric
        my_predbat.export_limits_best = list(my_predbat.export_limits_best)

    # The plan may only change once a batch has been read
    queued = False
    for event in events:
        if event[0] == "launch":
            queued = True
        elif event[0] == "get":
            queued = False
        elif queued:
            print("ERROR: the plan changed (window {}) while a batch of swap trials was still queued, events {}".format(event[1], events))
            failed = True
            break

    launches = [event[1] for event in events if event[0] == "launch"]
    if launches[:2] != [[0, 3], [1, 3]]:
        print("ERROR: target 3 should queue partners 0 and 1 as one batch, each changing only itself and the target, got {}".format(launches))
        failed = True
    for changed in launches:
        if len(changed) != 2:
            print("ERROR: a swap trial should change exactly two windows, got {}".format(changed))
            failed = True

    sets = [event[1] for event in events if event[0] == "set"]
    if sets[:2] != [0, 3]:
        print("ERROR: the first kept swap should be partner 0 into target 3 (the earliest passing partner), got writes {}".format(sets))
        failed = True
    if [export_mode_of(limit) for limit in my_predbat.export_limits_best] != [EXPORT_MODE_IDLE, EXPORT_MODE_IDLE, EXPORT_MODE_TARGET, EXPORT_MODE_TARGET]:
        print("ERROR: both exports should end up deferred to windows 2 and 3, got {}".format(my_predbat.export_limits_best))
        failed = True
    return failed


def _test_full_combine(my_predbat):
    """A trimmed target that still has room for the whole partner absorbs it (Full combine): the partner
    turns off and goes back to its original start, and the target takes the deeper of the two limits and
    grows back from its own end by both lengths.

    The target is trimmed to 10 minutes from a 60 minute original (start_orig), and the partner exports
    for 30 minutes, so 10 + 30 <= 60 and neither the Partial combine nor the Swap branch applies."""
    failed = False
    now = my_predbat.minutes_now
    export_window_best = [
        {"start": now, "end": now + 30, "average": 15.0},
        {"start": now + 80, "end": now + 90, "average": 15.0, "start_orig": now + 30},
    ]
    setup_swap_export(my_predbat, export_window_best, export_limits_best=[EXPORT_FULL, EXPORT_FULL])
    my_predbat.optimise_swap_export(0, len(export_window_best))

    partner, target = my_predbat.export_window_best
    if export_mode_of(my_predbat.export_limits_best[0]) != EXPORT_MODE_IDLE or partner["start"] != now:
        print("ERROR: full combine should turn the partner off at its original start {}, got limit {} start {}".format(now, my_predbat.export_limits_best[0], partner["start"]))
        failed = True
    if my_predbat.export_limits_best[1] != EXPORT_FULL or target["start"] != now + 90 - 40:
        print("ERROR: full combine should give the target the deeper limit {} from {} (its end less both lengths), got limit {} start {}".format(EXPORT_FULL, now + 50, my_predbat.export_limits_best[1], target["start"]))
        failed = True
    return failed


def _test_full_combine_keeps_deeper_target(my_predbat):
    """A full combine gives the merged window the deeper of the two export targets, whichever window it
    came from (#6633). Always taking the earlier window's target left the merged window unable to
    discharge below a shallow one, so a merge that was kept lost most of the later export.

    Both windows export for 30 minutes and the later one was trimmed from 60 (start_orig), so it has
    room for the whole of the earlier one."""
    failed = False
    now = my_predbat.minutes_now
    shallow = pack_export_limit(EXPORT_MODE_TARGET, 78)
    deep = pack_export_limit(EXPORT_MODE_TARGET, 13)
    for partner_limit, target_limit in ((shallow, deep), (deep, shallow)):
        export_window_best = [
            {"start": now, "end": now + 30, "average": 15.0},
            {"start": now + 60, "end": now + 90, "average": 15.0, "start_orig": now + 30},
        ]
        setup_swap_export(my_predbat, export_window_best, export_limits_best=[partner_limit, target_limit])
        my_predbat.optimise_swap_export(0, len(export_window_best))

        starts = [window["start"] for window in my_predbat.export_window_best]
        if my_predbat.export_limits_best != [EXPORT_OFF, deep] or starts != [now, now + 30]:
            print("ERROR: full combine of {} into {} should leave limits {} starting {}, got limits {} starting {}".format(partner_limit, target_limit, [EXPORT_OFF, deep], [now, now + 30], my_predbat.export_limits_best, starts))
            failed = True
    return failed


def _test_swap_export_manual_target_is_skipped(my_predbat):
    """A target whose start is a manual export override is pinned in place: the pass skips it outright,
    so the export an identically shaped earlier window would otherwise take never moves. The same two
    windows swap freely when the manual list is empty (the beneficial-swap block in the aggregator)."""
    failed = False
    now = my_predbat.minutes_now
    export_window_best = [
        {"start": now, "end": now + 30, "average": 15.0},
        {"start": now + 30, "end": now + 60, "average": 15.0},
    ]
    setup_swap_export(my_predbat, export_window_best, export_limits_best=[EXPORT_FULL, EXPORT_OFF])
    saved_manual_export_times = my_predbat.manual_export_times
    my_predbat.manual_export_times = [now + 30]
    try:
        my_predbat.optimise_swap_export(0, len(export_window_best))
    finally:
        my_predbat.manual_export_times = saved_manual_export_times
    if my_predbat.export_limits_best != [EXPORT_FULL, EXPORT_OFF]:
        print("ERROR: a manual export override on the target's start should pin the plan in place, got limits {}".format(my_predbat.export_limits_best))
        failed = True
    return failed


def _test_swap_export_drop_rejected_when_export_pays(my_predbat):
    """With drop=True an export window worth more than the charge it empties is kept: the metric values
    the battery left in the pack (compute_metric subtracts a battery-value term), so even a 15p export
    is droppable - but an export priced far above that value is not. The drop trial writes IDLE over
    the target, prices the plan without it, finds the metric worse and restores the target's limit.
    Two identically shaped windows queue no swap trial (same limit and length), so the write-and-restore
    pair is the only thing the pass does to the plan."""
    failed = False
    now = my_predbat.minutes_now
    export_window_best = [
        {"start": now, "end": now + 30, "average": 1000.0},
        {"start": now + 30, "end": now + 60, "average": 1000.0},
    ]
    setup_swap_export(my_predbat, export_window_best, export_limits_best=[EXPORT_FULL, EXPORT_FULL], rate_export=1000.0)
    events = []
    my_predbat.export_limits_best = _RecordingLimits(my_predbat.export_limits_best, events)
    try:
        my_predbat.optimise_swap_export(0, len(export_window_best), drop=True)
    finally:
        my_predbat.export_limits_best = list(my_predbat.export_limits_best)
    if my_predbat.export_limits_best != [EXPORT_FULL, EXPORT_FULL]:
        print("ERROR: a drop trial that worsens the metric must restore the target's limit, got {}".format(my_predbat.export_limits_best))
        failed = True
    sets = [event[1] for event in events]
    if sets != [1, 1]:
        print("ERROR: the rejected drop trial should write the target's limit twice (drop, then restore), got writes {}".format(sets))
        failed = True
    return failed


def _test_swap_export_drop_accepted_when_export_is_free(my_predbat):
    """With drop=True and a zero export rate the export window earns nothing, so dropping it leaves the
    metric unchanged and the drop is accepted (best_metric_drop <= selected_metric): the target's limit
    goes IDLE for good. The partner's start is pinned so no swap trial follows the drop, and the plan
    ends with the export dropped from the target rather than moved elsewhere."""
    failed = False
    now = my_predbat.minutes_now
    export_window_best = [
        {"start": now, "end": now + 30, "average": 0.0},
        {"start": now + 30, "end": now + 60, "average": 0.0},
    ]
    setup_swap_export(my_predbat, export_window_best, export_limits_best=[EXPORT_FULL, EXPORT_FULL], rate_export=0.0)
    my_predbat.debug_enable = True
    log_lines = []
    saved_log = my_predbat.log
    my_predbat.log = log_lines.append
    saved_manual_export_times = my_predbat.manual_export_times
    my_predbat.manual_export_times = [now]
    try:
        my_predbat.optimise_swap_export(0, len(export_window_best), drop=True)
    finally:
        my_predbat.log = saved_log
        my_predbat.manual_export_times = saved_manual_export_times
    if my_predbat.export_limits_best != [EXPORT_FULL, EXPORT_OFF]:
        print("ERROR: a drop that leaves the metric unchanged must be accepted, the target's limit should be IDLE, got {}".format(my_predbat.export_limits_best))
        failed = True
    joined = "\n".join(log_lines)
    if "Drop export window 1" not in joined:
        print("ERROR: the accepted drop should log 'Drop export window 1', logs:\n{}".format(joined))
        failed = True
    return failed


def _test_swap_export_debug_narration(my_predbat):
    """Under debug_enable the swap pass narrates itself: one 'Try target window' line per target, one
    'Try to swap export combine' line per queued trial and one 'Swap export window' line per kept swap.
    The narration must not change the plan it describes - the beneficial swap still happens."""
    failed = False
    now = my_predbat.minutes_now
    export_window_best = [
        {"start": now, "end": now + 30, "average": 15.0},
        {"start": now + 30, "end": now + 60, "average": 15.0},
    ]
    setup_swap_export(my_predbat, export_window_best, export_limits_best=[EXPORT_FULL, EXPORT_OFF])
    my_predbat.debug_enable = True
    log_lines = []
    saved_log = my_predbat.log
    my_predbat.log = log_lines.append
    try:
        my_predbat.optimise_swap_export(0, len(export_window_best))
    finally:
        my_predbat.log = saved_log
    joined = "\n".join(log_lines)
    for fragment in ("Try target window 1", "Try to swap export combine", "Swap export window"):
        if fragment not in joined:
            print("ERROR: the debug narration is missing {!r}, logs:\n{}".format(fragment, joined))
            failed = True
    if not (export_mode_of(my_predbat.export_limits_best[0]) == EXPORT_MODE_IDLE and export_target_of(my_predbat.export_limits_best[1]) == 0):
        print("ERROR: the beneficial swap should still happen under debug narration, got limits {}".format(my_predbat.export_limits_best))
        failed = True
    return failed


def run_optimise_swap_export_tests(my_predbat):
    """Run the pairwise export-window swap optimisation tests and return True on failure."""
    print("**** Running Optimise swap export tests ****")
    reset_inverter(my_predbat)
    failed = False

    # ---------------------------------------------------------------------------------------------
    # Beneficial swap: the plan exports in the first window while an identically priced later window
    # sits idle. Deferring the export holds the charge for longer at no extra cost, so the pass must
    # move it to the later window.
    # ---------------------------------------------------------------------------------------------
    export_window_best = [
        {"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 30, "average": 15.0},
        {"start": my_predbat.minutes_now + 30, "end": my_predbat.minutes_now + 60, "average": 15.0},
    ]
    setup_swap_export(my_predbat, export_window_best, export_limits_best=[EXPORT_FULL, EXPORT_OFF])
    my_predbat.optimise_swap_export(0, len(export_window_best))
    if not (export_mode_of(my_predbat.export_limits_best[0]) == EXPORT_MODE_IDLE and export_target_of(my_predbat.export_limits_best[1]) == 0):
        print("ERROR: equal priced windows should defer the export to the later window, got limits {}".format(my_predbat.export_limits_best))
        failed = True

    # ---------------------------------------------------------------------------------------------
    # Safety invariant: an export already in the latest window has nowhere better to go and must be
    # left alone.
    # ---------------------------------------------------------------------------------------------
    export_window_best = [
        {"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 30, "average": 15.0},
        {"start": my_predbat.minutes_now + 30, "end": my_predbat.minutes_now + 60, "average": 15.0},
    ]
    setup_swap_export(my_predbat, export_window_best, export_limits_best=[EXPORT_OFF, EXPORT_FULL])
    my_predbat.optimise_swap_export(0, len(export_window_best))
    if not (export_mode_of(my_predbat.export_limits_best[0]) == EXPORT_MODE_IDLE and export_target_of(my_predbat.export_limits_best[1]) == 0):
        print("ERROR: an export already in the last window should be unchanged, got limits {}".format(my_predbat.export_limits_best))
        failed = True

    # ---------------------------------------------------------------------------------------------
    # Guard: with export optimisation disabled the pass returns immediately without changes.
    # ---------------------------------------------------------------------------------------------
    export_window_best = [
        {"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 30, "average": 15.0},
        {"start": my_predbat.minutes_now + 30, "end": my_predbat.minutes_now + 60, "average": 15.0},
    ]
    setup_swap_export(my_predbat, export_window_best, export_limits_best=[EXPORT_FULL, EXPORT_OFF])
    my_predbat.calculate_best_export = False
    my_predbat.optimise_swap_export(0, len(export_window_best))
    if my_predbat.export_limits_best != [EXPORT_FULL, EXPORT_OFF]:
        print("ERROR: disabled export optimisation should be unchanged, got {}".format(my_predbat.export_limits_best))
        failed = True
    my_predbat.calculate_best_export = True

    # ---------------------------------------------------------------------------------------------
    # Partial combine regression (#5423): moving export time from an earlier window into a later,
    # trimmed one must shrink the earlier window, never grow it backwards into the slot before it.
    # Here the slot before is a manual demand override, so growing into it exports through it.
    # ---------------------------------------------------------------------------------------------
    now = my_predbat.minutes_now
    export_window_best = [
        {"start": now, "end": now + 30, "average": 50.0},
        {"start": now + 30, "end": now + 60, "average": 50.0},
        {"start": now + 80, "end": now + 90, "average": 50.0, "start_orig": now + 60},
    ]
    setup_swap_export(my_predbat, export_window_best, export_limits_best=[EXPORT_OFF, EXPORT_FULL, EXPORT_FULL], rate_import=30.0, rate_export=50.0)
    saved_manual_export_times = my_predbat.manual_export_times
    my_predbat.manual_export_times = [now]
    try:
        my_predbat.optimise_swap_export(0, len(export_window_best))
    finally:
        my_predbat.manual_export_times = saved_manual_export_times
    middle = my_predbat.export_window_best[1]
    if middle["start"] < now + 30:
        print("ERROR: partial combine grew window 1 back to {} into the manual slot ending {}, windows {}".format(middle["start"], now + 30, my_predbat.export_window_best))
        failed = True

    # ---------------------------------------------------------------------------------------------
    # Batched partners: priced against an unchanged plan, earliest passing partner kept
    # ---------------------------------------------------------------------------------------------
    failed |= _test_partner_swaps_batched_first_pass_kept(my_predbat)

    # ---------------------------------------------------------------------------------------------
    # Full combine: a trimmed target with room for the whole partner absorbs it
    # ---------------------------------------------------------------------------------------------
    failed |= _test_full_combine(my_predbat)
    failed |= _test_full_combine_keeps_deeper_target(my_predbat)

    # ---------------------------------------------------------------------------------------------
    # Manual override pins the target: the pass never moves an export the user pinned by hand
    # ---------------------------------------------------------------------------------------------
    failed |= _test_swap_export_manual_target_is_skipped(my_predbat)

    # ---------------------------------------------------------------------------------------------
    # Drop trials: an export that earns its keep is restored, a free one is dropped for good
    # ---------------------------------------------------------------------------------------------
    failed |= _test_swap_export_drop_rejected_when_export_pays(my_predbat)
    failed |= _test_swap_export_drop_accepted_when_export_is_free(my_predbat)

    # ---------------------------------------------------------------------------------------------
    # Debug narration: the pass narrates its targets, trials and kept swaps under debug_enable
    # ---------------------------------------------------------------------------------------------
    failed |= _test_swap_export_debug_narration(my_predbat)

    # ---------------------------------------------------------------------------------------------
    # Ordering regression (#4478): the export swap must run after every pass that can enable an
    # export, otherwise the exports the plan pass / optimise_solar add are never
    # considered for deferral and stay pinned at the front of the plan.
    # ---------------------------------------------------------------------------------------------
    for second_pass in (False, True):
        my_predbat.calculate_second_pass = second_pass
        my_predbat.export_more_solar = True
        my_predbat.charge_window_best = []
        my_predbat.charge_limit_best = []
        my_predbat.export_window_best = []
        my_predbat.export_limits_best = []
        order, restore = _record_pass_order(my_predbat)
        try:
            my_predbat.optimise_all_windows(0.0, 0.0)
        finally:
            restore()

        adding_pass = "plan_pass"
        if "swap_export" not in order:
            print("ERROR: optimise_swap_export was not called at all, order {}".format(order))
            failed = True
        elif order.count("swap_export") != 1:
            print("ERROR: optimise_swap_export should be called exactly once, order {}".format(order))
            failed = True
        else:
            for earlier in (adding_pass, "solar"):
                if earlier in order and order.index("swap_export") < order.index(earlier):
                    print("ERROR: optimise_swap_export runs before {} so exports it adds are never deferred, order {}".format(earlier, order))
                    failed = True

    if failed:
        print("**** Optimise swap export tests FAILED ****")
    else:
        print("**** Optimise swap export tests passed ****")
    return failed


def _test_detailed_pass_debug_bands(my_predbat):
    """The detailed pass narrates its own decisions under debug_enable: the high-price charge skip, the
    low-price export skip, the per-band first-window line, the adopted limit lines and the end-of-pass
    window summaries. The narration must not change the plan it describes: the pinned full-charge window
    stays at 100 through every pass, and the free-charge window before the 60p export gains a limit only
    because charging at the 30p import rate to export at 60p pays for itself."""
    failed = False
    now = my_predbat.minutes_now
    # C1: free to charge (limit 0) at the 30p import rate, right before the 60p export - charging pays.
    # C0: pinned at a full charge by a manual override, after everything else - the normal pass never
    # trims it and no pass can lower it. E0: the 60p export the C1 charge feeds. E1: an idle window in
    # the same band, below the export price level passed to the pass, so its skip is narrated.
    charge_window_best = [
        {"start": now, "end": now + 30, "average": 50.0},
        {"start": now + 90, "end": now + 120, "average": 5.0},
    ]
    export_window_best = [
        {"start": now + 30, "end": now + 60, "average": 60.0},
        {"start": now + 120, "end": now + 150, "average": 60.0},
    ]
    setup_swap_export(my_predbat, export_window_best, export_limits_best=[EXPORT_FULL, EXPORT_OFF], battery_soc=0.0)
    my_predbat.charge_window_best = charge_window_best
    my_predbat.charge_limit_best = [0, 100]
    my_predbat.debug_enable = True
    saved_manual_charge_times = my_predbat.manual_charge_times
    my_predbat.manual_charge_times = [now + 90]
    log_lines = []
    saved_log = my_predbat.log
    my_predbat.log = log_lines.append
    try:
        metric, cost, keep, soc_min, cycle, carbon, import_kwh, battery_value = my_predbat.run_prediction_metric(
            my_predbat.charge_limit_best, my_predbat.charge_window_best, my_predbat.export_window_best, my_predbat.export_limits_best, end_record=my_predbat.end_record
        )
        result = my_predbat.optimise_detailed_pass(0.0, 0.0, 0.0, 100.0, metric, cost, keep, 0.0, cycle, carbon, import_kwh, battery_value, 2, 2)
    finally:
        my_predbat.log = saved_log
        my_predbat.manual_charge_times = saved_manual_charge_times
    if not (isinstance(result, tuple) and len(result) == 8):
        print("ERROR: the detailed pass should return its eight tracked quantities, got {}".format(result))
        failed = True
    joined = "\n".join(log_lines)
    for fragment in ("Skip high window", "Skip low window", "Optimise price set", "Optimise export window", "Best charge windows", "Best export windows"):
        if fragment not in joined:
            print("ERROR: the detailed pass narration is missing {!r}, logs:\n{}".format(fragment, joined))
            failed = True
    if my_predbat.charge_limit_best[1] != 100:
        print("ERROR: no pass may trim the pinned full-charge window, limit is {}".format(my_predbat.charge_limit_best[1]))
        failed = True
    return failed


def run_optimise_detailed_pass_tests(my_predbat):
    """Run the detailed optimisation pass tests and return True on failure."""
    print("**** Running Optimise detailed pass tests ****")
    reset_inverter(my_predbat)
    failed = False

    # ---------------------------------------------------------------------------------------------
    # Debug narration: every decision the pass narrates under debug_enable, and the plan it describes
    # ---------------------------------------------------------------------------------------------
    failed |= _test_detailed_pass_debug_bands(my_predbat)

    if failed:
        print("**** Optimise detailed pass tests FAILED ****")
    else:
        print("**** Optimise detailed pass tests passed ****")
    return failed
