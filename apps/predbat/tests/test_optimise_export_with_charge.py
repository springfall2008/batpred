# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Unit tests for the joint charge/export move on combined export windows (GH#6650).

A cheap two-hour charge is followed by one twelve-hour export window, as combine_export_slots makes of a flat export
rate. The battery discharges at 2 kW, so a late export can only sell what fits in its last hours. The plan starts at
8 kWh charged with the export in the last hour: raising the charge alone sells nothing more, and starting the export
earlier alone runs the battery flat while the house still needs it, so neither single-window move improves it. Raising
the charge and starting the export earlier together sells the extra energy at 15p against 5p bought.
"""

from const import EXPORT_MODE_FREEZE, EXPORT_MODE_TARGET
from prediction import Prediction
from prediction_kernel import set_window_start
from tests.test_infra import reset_inverter, reset_rates, clear_manual_times
from utils import export_mode_of, pack_export_limit

HELD_CHARGE = 8.0


def setup_valley(my_predbat, combine=True, charge_rate=5.0):
    """Build the charge-then-long-export plan held at the local optimum, and return its score."""
    reset_inverter(my_predbat)
    now = my_predbat.minutes_now
    my_predbat.forecast_minutes = 24 * 60
    my_predbat.end_record = my_predbat.forecast_minutes
    my_predbat.calculate_best_charge = True
    my_predbat.calculate_best_export = True
    my_predbat.calculate_export_oncharge = False
    my_predbat.combine_export_slots = combine
    my_predbat.set_charge_freeze_only = False
    my_predbat.set_export_freeze = True
    my_predbat.best_soc_max = 0
    my_predbat.best_soc_min = 0
    my_predbat.soc_max = 10.0
    my_predbat.soc_kw = 1.0
    my_predbat.reserve = 0.5
    my_predbat.inverter_limit = 5 / 60.0
    my_predbat.export_limit = 10 / 60.0
    my_predbat.battery_rate_max_charge = 5 / 60.0
    my_predbat.battery_rate_max_charge_dc = 5 / 60.0
    my_predbat.battery_rate_max_discharge = 2 / 60.0
    my_predbat.battery_rate_max_discharge_dc = 2 / 60.0
    my_predbat.charge_keep_target = None
    my_predbat.best_soc_keep = 0.0
    my_predbat.metric_min_improvement = 0.0
    my_predbat.best_soc_step = 0.25
    clear_manual_times(my_predbat)
    my_predbat.iboost_enable = False
    my_predbat.iboost_plan = []
    my_predbat.num_cars = 0
    my_predbat.car_charging_slots = [[]]

    # 30p by day, charge_rate for the charge, 5p overnight after the export, 15p export throughout
    reset_rates(my_predbat, 30.0, 15.0)
    charge = {"start": now, "end": now + 120, "average": charge_rate}
    export = {"start": now + 120, "end": now + 840, "average": 15.0}
    for minute in range(charge["start"], charge["end"]):
        my_predbat.rate_import[minute] = charge_rate
    for minute in range(export["end"], now + my_predbat.forecast_minutes):
        my_predbat.rate_import[minute] = 5.0
    my_predbat.rate_scan(my_predbat.rate_import, print=False)
    my_predbat.rate_scan_export(my_predbat.rate_export, print=False)

    # No solar and a flat 0.5 kW load
    pv_step = {minute: 0.0 for minute in range(0, my_predbat.forecast_minutes, 5)}
    load_step = {minute: 0.5 / 12 for minute in range(0, my_predbat.forecast_minutes, 5)}
    my_predbat.load_minutes_step = load_step
    my_predbat.load_minutes_step10 = load_step
    my_predbat.pv_forecast_minute_step = pv_step
    my_predbat.pv_forecast_minute10_step = pv_step
    my_predbat.prediction = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)

    my_predbat.charge_window_best = [charge]
    my_predbat.charge_limit_best = [HELD_CHARGE]
    my_predbat.export_window_best = [dict(export, start=export["end"] - 60, start_orig=export["start"])]
    my_predbat.export_limits_best = [pack_export_limit(EXPORT_MODE_TARGET, 0)]
    return score(my_predbat)


def refresh_prediction(my_predbat):
    """Rebuild the Prediction, which copies settings such as best_soc_keep and the rates when it is made."""
    my_predbat.prediction = Prediction(my_predbat, my_predbat.pv_forecast_minute_step, my_predbat.pv_forecast_minute10_step, my_predbat.load_minutes_step, my_predbat.load_minutes_step10)


def score(my_predbat):
    """The plan's metric plus its export's share of the threshold, as the detailed pass ranks an export."""
    metric = my_predbat.run_prediction_metric(my_predbat.charge_limit_best, my_predbat.charge_window_best, my_predbat.export_window_best, my_predbat.export_limits_best, end_record=my_predbat.end_record)[0]
    window = my_predbat.export_window_best[0]
    return metric + my_predbat.export_threshold_penalty(my_predbat.export_limits_best[0], window["start"], window["end"])


def run_joint(my_predbat, held_score):
    """Run the joint pass from the held plan, passing the held metric as the passes before it would."""
    window = my_predbat.export_window_best[0]
    held_metric = held_score - my_predbat.export_threshold_penalty(my_predbat.export_limits_best[0], window["start"], window["end"])
    return my_predbat.optimise_export_with_charge(1, 1, held_metric, 0, 0, 0, 0, 0)


def check_all_windows_runs_joint_move(my_predbat):
    """Run optimise_all_windows from the valley and return True when the joint move did not reach the plan."""
    setup_valley(my_predbat)
    held_charge = list(my_predbat.charge_limit_best)
    held_window = dict(my_predbat.export_window_best[0])
    held_export = my_predbat.export_limits_best[0]
    held_start = held_window["start"]

    def plan_metrics():
        """The plan's metric, cost, keep, cycle, carbon and import, as the passes return them."""
        metric = my_predbat.run_prediction_metric(my_predbat.charge_limit_best, my_predbat.charge_window_best, my_predbat.export_window_best, my_predbat.export_limits_best, end_record=my_predbat.end_record)
        return metric[0], metric[2], metric[3], metric[4], metric[5], metric[6], metric[1]

    def levels_to_valley(best_metric, metric_keep, debug_mode=False):
        """Hand back the held valley in place of the levels pass."""
        my_predbat.charge_limit_best = list(held_charge)
        my_predbat.export_window_best = [dict(held_window)]
        my_predbat.export_limits_best = [held_export]
        metric, cost, keep, cycle, carbon, imported, battery_value = plan_metrics()
        return 5.0, 15.0, 5.0, 15.0, metric, cost, keep, 0, cycle, carbon, imported, battery_value

    def detailed_keeps_valley(*args, **kwargs):
        """Leave the plan as the levels stub set it."""
        metric, cost, keep, cycle, carbon, imported, battery_value = plan_metrics()
        return metric, cost, keep, 0, cycle, carbon, imported, battery_value

    failed = False
    # The control run stubs out the joint pass: the other passes must not reach the move by themselves, or this
    # check would not show the joint pass is wired in
    for joint, expect_move in ((None, True), (lambda record_charge, record_export, *metrics, debug_mode=False: metrics, False)):
        setup_valley(my_predbat)
        my_predbat.optimise_levels_pass = levels_to_valley
        my_predbat.optimise_detailed_pass = detailed_keeps_valley
        if joint:
            my_predbat.optimise_export_with_charge = joint
        try:
            my_predbat.optimise_all_windows(0, 0)
        finally:
            del my_predbat.optimise_levels_pass
            del my_predbat.optimise_detailed_pass
            if joint:
                del my_predbat.optimise_export_with_charge
        starts = [window["start"] for window in my_predbat.export_window_best]
        moved = my_predbat.charge_limit_best[0] > HELD_CHARGE and bool(starts) and min(starts) < held_start
        if moved != expect_move:
            print(
                "ERROR: optimise_all_windows {} from the valley, got charge {} and export starts {} (held {})".format(
                    "should take the joint move" if expect_move else "should not move without the joint pass", my_predbat.charge_limit_best, starts, held_start
                )
            )
            failed = True
    return failed


def run_optimise_export_with_charge_tests(my_predbat):
    """Run the joint charge/export move tests and return True on failure."""
    print("**** Running optimise export with charge tests ****")
    failed = False

    # The held plan is a true local optimum: neither window alone can improve it
    held_score = setup_valley(my_predbat)
    held_start = my_predbat.export_window_best[0]["start"]
    window = my_predbat.export_window_best[0]
    set_window_start(window, window["start_orig"])
    n_export, n_start = my_predbat.optimise_export(0, 1, my_predbat.charge_limit_best, my_predbat.charge_window_best, my_predbat.export_window_best, my_predbat.export_limits_best, end_record=my_predbat.end_record)[:2]
    set_window_start(window, held_start)
    if n_start < held_start - 15 and export_mode_of(n_export) == EXPORT_MODE_TARGET:
        print("ERROR: the export alone should not move much earlier at the held charge, got start {} (held {})".format(n_start, held_start))
        failed = True
    for raised in (9.0, 10.0):
        my_predbat.charge_limit_best = [raised]
        if score(my_predbat) < held_score - 0.5:
            print("ERROR: raising the charge alone to {} should not improve the held plan, got {} against {}".format(raised, score(my_predbat), held_score))
            failed = True
    my_predbat.charge_limit_best = [HELD_CHARGE]

    # The joint move raises the charge and starts the export earlier, and the plan improves
    best_metric = run_joint(my_predbat, held_score)[0]
    new_score = score(my_predbat)
    window = my_predbat.export_window_best[0]
    if my_predbat.charge_limit_best[0] <= HELD_CHARGE:
        print("ERROR: the joint move should raise the charge above {}, got {}".format(HELD_CHARGE, my_predbat.charge_limit_best[0]))
        failed = True
    if window["start"] >= held_start or export_mode_of(my_predbat.export_limits_best[0]) != EXPORT_MODE_TARGET:
        print("ERROR: the joint move should start the export before {}, got {} as {}".format(held_start, window["start"], my_predbat.export_limits_best[0]))
        failed = True
    if window.get("start_orig") != my_predbat.minutes_now + 120:
        print("ERROR: the export window should keep its original start, got {}".format(window.get("start_orig")))
        failed = True
    if not new_score < held_score - 5:
        print("ERROR: the joint move should improve the score clearly, held {} new {}".format(held_score, new_score))
        failed = True
    if abs((best_metric + my_predbat.export_threshold_penalty(my_predbat.export_limits_best[0], window["start"], window["end"])) - new_score) > 0.01:
        print("ERROR: the returned metric should be the new plan's, got {} for a score of {}".format(best_metric, new_score))
        failed = True

    # With the charge priced at 60p, twice the import it replaces, raising it only loses. Given a stale, much worse held metric, as
    # the swap passes leave it, the pass must still score the plan as it stands and leave it alone
    setup_valley(my_predbat, charge_rate=60.0)
    before = (list(my_predbat.charge_limit_best), list(my_predbat.export_limits_best), my_predbat.export_window_best[0]["start"])
    real_gate = my_predbat.central_gate_metric

    def central_forecast_agrees(charge_limit, export_window, export_limits):
        """Report any raised charge as a gain in the central forecast, so only the held score can refuse it."""
        return real_gate(charge_limit, export_window, export_limits) - (1000.0 if charge_limit[0] > HELD_CHARGE else 0.0)

    my_predbat.central_gate_metric = central_forecast_agrees
    try:
        my_predbat.optimise_export_with_charge(1, 1, 9999.0, 0, 0, 0, 0, 0)
    finally:
        del my_predbat.central_gate_metric
    after = (list(my_predbat.charge_limit_best), list(my_predbat.export_limits_best), my_predbat.export_window_best[0]["start"])
    if after != before:
        print("ERROR: with a stale held metric a losing joint move should not be taken, got {} from {}".format(after, before))
        failed = True

    # Guards: the plan is left alone when the move does not apply
    guards = {
        "combine_export_slots off": lambda pb: setattr(pb, "combine_export_slots", False),
        "charge optimisation off": lambda pb: setattr(pb, "calculate_best_charge", False),
        "export optimisation off": lambda pb: setattr(pb, "calculate_best_export", False),
        "set_charge_freeze_only": lambda pb: setattr(pb, "set_charge_freeze_only", True),
        "manual charge time": lambda pb: setattr(pb, "manual_charge_times", [pb.charge_window_best[0]["start"]]),
        "charge already at the maximum": lambda pb: setattr(pb, "best_soc_max", HELD_CHARGE),
        "charge window running with a fixed target": lambda pb: setattr(pb, "charge_keep_target", 80),
        "no charge planned": lambda pb: pb.charge_limit_best.__setitem__(0, 0.0),
        "export frozen": lambda pb: pb.export_limits_best.__setitem__(0, pack_export_limit(EXPORT_MODE_FREEZE)),
        "export already from its window start": lambda pb: set_window_start(pb.export_window_best[0], pb.export_window_best[0]["start_orig"]),
        # The valley gains about 14p; optimise_charge_limit asks 4 x 5p of a two-hour charge window
        "gain under the charge window's threshold": lambda pb: setattr(pb, "metric_min_improvement", 5.0),
    }
    for name, apply in guards.items():
        held_score = setup_valley(my_predbat)
        apply(my_predbat)
        before = (list(my_predbat.charge_limit_best), list(my_predbat.export_limits_best), my_predbat.export_window_best[0]["start"])
        run_joint(my_predbat, held_score)
        after = (list(my_predbat.charge_limit_best), list(my_predbat.export_limits_best), my_predbat.export_window_best[0]["start"])
        if after != before:
            print("ERROR: with {} the plan should be unchanged, got {} from {}".format(name, after, before))
            failed = True

    # A charge window after the export cannot feed it
    held_score = setup_valley(my_predbat)
    my_predbat.charge_window_best = [dict(my_predbat.charge_window_best[0], start=my_predbat.minutes_now + 840, end=my_predbat.minutes_now + 960)]
    run_joint(my_predbat, held_score)
    if my_predbat.charge_limit_best != [HELD_CHARGE]:
        print("ERROR: a charge window after the export should not be raised for it, got {}".format(my_predbat.charge_limit_best))
        failed = True

    # The raised charge sits on optimise_charge_limit's grid, counted down from the top in best_soc_step
    held_score = setup_valley(my_predbat)
    my_predbat.charge_limit_best = [7.9]
    real_export = my_predbat.optimise_export
    tried = []

    def record_trials(window_n, record_export_windows, try_charge_limit, *args, **kwargs):
        """Record the charge limit each trial runs at."""
        tried.append(try_charge_limit[0])
        return real_export(window_n, record_export_windows, try_charge_limit, *args, **kwargs)

    my_predbat.optimise_export = record_trials
    try:
        run_joint(my_predbat, score(my_predbat))
    finally:
        del my_predbat.optimise_export
    off_grid = [limit for limit in tried if abs((my_predbat.soc_max - limit) / my_predbat.best_soc_step - round((my_predbat.soc_max - limit) / my_predbat.best_soc_step)) > 1e-6]
    if tried != [8.5, 9.0, 9.5, 10.0] or off_grid:
        print("ERROR: from 7.9 the trials should be 8.5, 9, 9.5 and 10 kWh, on the 0.25 kWh grid down from 10, got {}".format(tried))
        failed = True
    if my_predbat.charge_limit_best[0] <= 7.9:
        print("ERROR: the charge should be raised from 7.9, got {}".format(my_predbat.charge_limit_best[0]))
        failed = True

    # A charge window of one plan interval or less is on optimise_charge_limit's doubled step: from 7.3 kWh the
    # 0.5 kWh grid gives 8, 8.5, 9.5 and 10 where the 0.25 kWh one would give 8, 8.75, 9.25 and 10
    setup_valley(my_predbat)
    my_predbat.charge_window_best = [dict(my_predbat.charge_window_best[0], end=my_predbat.minutes_now + my_predbat.plan_interval_minutes)]
    my_predbat.charge_limit_best = [7.3]
    tried = []
    my_predbat.optimise_export = record_trials
    try:
        run_joint(my_predbat, score(my_predbat))
    finally:
        del my_predbat.optimise_export
    if tried != [8.0, 8.5, 9.5, 10.0]:
        print("ERROR: a short charge window should be tried on the 0.5 kWh grid, 8, 8.5, 9.5 and 10 kWh, got {}".format(tried))
        failed = True

    # Over a car slot freeze cancels nothing, so with set_export_freeze_only there is nothing the export may be
    held_score = setup_valley(my_predbat)
    my_predbat.set_export_freeze_only = True
    my_predbat.export_freeze_over_car = lambda start, end: True
    try:
        run_joint(my_predbat, held_score)
    finally:
        del my_predbat.export_freeze_over_car
        my_predbat.set_export_freeze_only = False
    if my_predbat.charge_limit_best != [HELD_CHARGE] or my_predbat.export_window_best[0]["start"] != my_predbat.minutes_now + 780:
        print("ERROR: with freeze-only over a car slot the plan should be unchanged, got {} from {}".format(my_predbat.charge_limit_best, my_predbat.export_window_best[0]["start"]))
        failed = True

    # Another forced export between the charge and this one would sell the extra energy first, so the pair is not
    # tried; a freeze there holds the battery, so it does not stop the move
    for between, blocks in ((pack_export_limit(EXPORT_MODE_TARGET, 0), True), (pack_export_limit(EXPORT_MODE_FREEZE), False)):
        setup_valley(my_predbat)
        now = my_predbat.minutes_now
        my_predbat.export_window_best = [{"start": now + 120, "end": now + 180, "average": 15.0}, dict(my_predbat.export_window_best[0], start_orig=now + 180)]
        my_predbat.export_limits_best = [between, my_predbat.export_limits_best[0]]
        my_predbat.optimise_export_with_charge(1, 2, 9999.0, 0, 0, 0, 0, 0)
        if (my_predbat.charge_limit_best == [HELD_CHARGE]) != blocks:
            print("ERROR: with {} between the charge and the long export the charge should be {}, got {}".format(between, "unchanged" if blocks else "raised", my_predbat.charge_limit_best))
            failed = True

    # The central forecast must agree: a move that only the blended metric favours is refused, and the nominal-run
    # results left behind describe the plan as it stands, not the refused trial
    held_score = setup_valley(my_predbat)
    real_gate = my_predbat.central_gate_metric

    def central_forecast_disagrees(charge_limit, export_window, export_limits):
        """Report a raised charge as a loss in the central forecast only."""
        return real_gate(charge_limit, export_window, export_limits) + (1000.0 if charge_limit[0] > HELD_CHARGE else 0.0)

    my_predbat.central_gate_metric = central_forecast_disagrees
    try:
        run_joint(my_predbat, held_score)
    finally:
        del my_predbat.central_gate_metric
    if my_predbat.charge_limit_best != [HELD_CHARGE]:
        print("ERROR: a move the central forecast says loses should be refused, got {}".format(my_predbat.charge_limit_best))
        failed = True
    left_behind = list(my_predbat.predict_soc.values()) if isinstance(my_predbat.predict_soc, dict) else list(my_predbat.predict_soc)
    my_predbat.run_prediction_metric(my_predbat.charge_limit_best, my_predbat.charge_window_best, my_predbat.export_window_best, my_predbat.export_limits_best, end_record=my_predbat.end_record)
    held_soc = list(my_predbat.predict_soc.values()) if isinstance(my_predbat.predict_soc, dict) else list(my_predbat.predict_soc)
    if left_behind != held_soc:
        print("ERROR: after a refused move predict_soc should describe the held plan, not the trial")
        failed = True

    # When the best trial fails the central forecast, the next best that passes is taken
    held_score = setup_valley(my_predbat)

    def central_forecast_refuses_top(charge_limit, export_window, export_limits):
        """Report only the full charge as a loss in the central forecast."""
        return real_gate(charge_limit, export_window, export_limits) + (1000.0 if charge_limit[0] >= my_predbat.soc_max else 0.0)

    my_predbat.central_gate_metric = central_forecast_refuses_top
    try:
        run_joint(my_predbat, held_score)
    finally:
        del my_predbat.central_gate_metric
    if not HELD_CHARGE < my_predbat.charge_limit_best[0] < my_predbat.soc_max:
        print("ERROR: with the full charge refused a lower raised charge should be taken, got {}".format(my_predbat.charge_limit_best))
        failed = True

    # The central gate leaves out metric_keep, as optimise_export's export gate does (#2984): the battery held above
    # best_soc_keep must not count as a gain
    setup_valley(my_predbat)
    my_predbat.best_soc_keep = 0.0
    gate_without_keep = my_predbat.central_gate_metric(my_predbat.charge_limit_best, my_predbat.export_window_best, my_predbat.export_limits_best)
    my_predbat.best_soc_keep = 9.0
    refresh_prediction(my_predbat)
    gate_with_keep = my_predbat.central_gate_metric(my_predbat.charge_limit_best, my_predbat.export_window_best, my_predbat.export_limits_best)
    metric_with_keep = my_predbat.run_prediction_metric(my_predbat.charge_limit_best, my_predbat.charge_window_best, my_predbat.export_window_best, my_predbat.export_limits_best, end_record=my_predbat.end_record, nominal_only=True)[0]
    my_predbat.best_soc_keep = 0.0
    refresh_prediction(my_predbat)
    metric_without_keep = my_predbat.run_prediction_metric(my_predbat.charge_limit_best, my_predbat.charge_window_best, my_predbat.export_window_best, my_predbat.export_limits_best, end_record=my_predbat.end_record, nominal_only=True)[0]
    if metric_with_keep <= metric_without_keep:
        print("ERROR: the test plan should carry a keep penalty at best_soc_keep 9, got {} against {}".format(metric_with_keep, metric_without_keep))
        failed = True
    if abs(gate_with_keep - gate_without_keep) > 1e-6:
        print("ERROR: the central gate should not include the keep penalty, got {} with keep and {} without".format(gate_with_keep, gate_without_keep))
        failed = True

    # Through optimise_all_windows: with the levels and detailed passes stubbed to hand back the valley, the plan
    # leaves the pipeline with the charge raised and the export earlier, which no other pass reaches from there
    failed |= check_all_windows_runs_joint_move(my_predbat)

    # The gate's nominal run puts back every piece of nominal-run state it overwrites, including when it raises
    setup_valley(my_predbat)
    names = ("predict_soc", "car_charging_soc_next", "iboost_next", "iboost_running", "iboost_running_solar", "iboost_running_full")
    markers = {name: object() for name in names}
    for name in names:
        setattr(my_predbat, name, markers[name])
    my_predbat.central_gate_metric(my_predbat.charge_limit_best, my_predbat.export_window_best, my_predbat.export_limits_best)
    changed = [name for name in names if getattr(my_predbat, name) is not markers[name]]
    if changed:
        print("ERROR: central_gate_metric should restore the nominal-run state, changed {}".format(changed))
        failed = True

    def run_prediction_fails(*args, **kwargs):
        """Overwrite the state as a real run would, then fail."""
        for name in names:
            setattr(my_predbat, name, None)
        raise RuntimeError("simulated prediction failure")

    my_predbat.run_prediction = run_prediction_fails
    try:
        my_predbat.central_gate_metric(my_predbat.charge_limit_best, my_predbat.export_window_best, my_predbat.export_limits_best)
    except RuntimeError:
        pass
    finally:
        del my_predbat.run_prediction
    changed = [name for name in names if getattr(my_predbat, name) is not markers[name]]
    if changed:
        print("ERROR: central_gate_metric should restore the nominal-run state when the run raises, changed {}".format(changed))
        failed = True

    # charge_window_before: the latest window ending by the start, within the record, else -1
    my_predbat.charge_window_best = [{"start": 0, "end": 60}, {"start": 60, "end": 120}, {"start": 200, "end": 300}, {"start": 400, "end": 500}]
    for start, record, expect in ((120, 4, 1), (119, 4, 0), (300, 4, 2), (1000, 4, 3), (1000, 2, 1), (59, 4, -1)):
        found = my_predbat.charge_window_before(start, record)
        if found != expect:
            print("ERROR: charge_window_before({}, {}) should be {}, got {}".format(start, record, expect, found))
            failed = True
    # Out of time order it still finds the latest end, not the last index
    my_predbat.charge_window_best = [{"start": 200, "end": 300}, {"start": 0, "end": 60}]
    if my_predbat.charge_window_before(1000, 2) != 0:
        print("ERROR: charge_window_before should pick the latest end, got {}".format(my_predbat.charge_window_before(1000, 2)))
        failed = True

    if failed:
        print("**** Optimise export with charge tests FAILED ****")
    else:
        print("**** Optimise export with charge tests passed ****")
    return failed
