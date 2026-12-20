# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""An export window is never planned shorter than the slowest inverter can act on (#6434).

A Powerwall under Teslemetry takes a couple of minutes to act on an export, and its export band only reaches it once
the window has started, so a 5 minute export is mostly or entirely lost while the plan credits all of it. Each
inverter type carries min_export_minutes (5 unless its INVERTER_DEF row says otherwise, 10 for TESLA), the fleet
takes the largest, and optimise_export never tries an export shorter than that. Turning the window off is still
tried, so a window shorter than the minimum simply comes out idle.
"""

from tests.test_export_gate_nominal import _Sim, setup_stubbed_window, GATE_ATTRS
from tests.test_export_threshold_per_step import _save, _restore
from tests.test_execute import ActiveTestInverter
from tests.test_infra import reset_inverter, reset_rates, update_rates_export
from tests.test_kernel_parity import snapshot_scenario_state, restore_scenario_state, make_step_data
from prediction import Prediction
from const import EXPORT_MODE_TARGET, EXPORT_MODE_IDLE
from utils import pack_export_limit, export_mode_of
from config import INVERTER_DEF
from teslemetry import TESLA_CAPABILITIES
from coordinator import OPTIONAL_CAPABILITY_DEFAULTS, inverter_definition

MIN_ATTRS = GATE_ATTRS + ("min_export_minutes", "export_window_best", "export_limits_best", "launch_run_prediction_export")


def record_trials(my_predbat, window):
    """Stub the simulations: every export wins big, idle scores zero. Returns the list of (mode, start) tried."""
    trials = []

    def launch(this_export_limit, start, window_n, try_charge_limit, charge_window, try_export_window, try_export, pv_scenario, all_n, end_record):
        """Record the trial and score it: any export is a large gain, so the longest allowed one wins."""
        mode = export_mode_of(this_export_limit)
        trials.append((mode, start))
        if mode == EXPORT_MODE_TARGET:
            return _Sim(cost=-100.0 * (window["end"] - start))
        return _Sim()

    my_predbat.launch_run_prediction_export = launch
    return trials


def run_window(my_predbat, start, end, min_export_minutes, exporting=False):
    """Optimise a single window from start to end with the given fleet minimum; returns (trials, chosen mode, chosen start)."""
    window = setup_stubbed_window(my_predbat, _Sim())
    window["start"] = start
    window["end"] = end
    my_predbat.export_window_best = [dict(window)]
    my_predbat.export_limits_best = [pack_export_limit(EXPORT_MODE_IDLE)]
    my_predbat.min_export_minutes = min_export_minutes
    my_predbat.isExporting = exporting
    trials = record_trials(my_predbat, window)
    result = my_predbat.optimise_export(0, 1, [], [], my_predbat.export_window_best, my_predbat.export_limits_best, end_record=my_predbat.end_record)
    return trials, export_mode_of(result[0]), result[1]


def test_tesla_tries_no_export_under_minimum(my_predbat):
    """With a 10 minute fleet minimum no export trial is shorter than 10 minutes, and a 10 minute one is tried."""
    print("**** test_tesla_tries_no_export_under_minimum ****")
    failed = False
    saved = _save(my_predbat, MIN_ATTRS)
    try:
        start = my_predbat.minutes_now + 60
        end = start + 30
        trials, _, _ = run_window(my_predbat, start, end, 10)
        lengths = sorted(end - trial_start for mode, trial_start in trials if mode == EXPORT_MODE_TARGET)
        if not lengths or lengths[0] < 10:
            print("ERROR: export trial lengths {} include one under the 10 minute minimum".format(lengths))
            failed = True
        if 10 not in lengths:
            print("ERROR: export trial lengths {} should include exactly 10 minutes".format(lengths))
            failed = True
    finally:
        _restore(my_predbat, saved)
    return failed


def test_default_still_tries_five_minutes(my_predbat):
    """With the default 5 minute minimum a 5 minute export is still tried, as before."""
    print("**** test_default_still_tries_five_minutes ****")
    failed = False
    saved = _save(my_predbat, MIN_ATTRS)
    try:
        start = my_predbat.minutes_now + 60
        end = start + 30
        trials, _, _ = run_window(my_predbat, start, end, 5)
        lengths = sorted(end - trial_start for mode, trial_start in trials if mode == EXPORT_MODE_TARGET)
        if 5 not in lengths:
            print("ERROR: export trial lengths {} should include 5 minutes with the default minimum".format(lengths))
            failed = True
    finally:
        _restore(my_predbat, saved)
    return failed


def test_short_window_stays_idle(my_predbat):
    """A 5 minute window under a 10 minute minimum tries no export, still tries idle, and comes out idle."""
    print("**** test_short_window_stays_idle ****")
    failed = False
    saved = _save(my_predbat, MIN_ATTRS)
    try:
        start = my_predbat.minutes_now + 60
        trials, mode, _ = run_window(my_predbat, start, start + 5, 10)
        if any(trial_mode == EXPORT_MODE_TARGET for trial_mode, _ in trials):
            print("ERROR: a 5 minute window was tried as an export under a 10 minute minimum: {}".format(trials))
            failed = True
        if not any(trial_mode == EXPORT_MODE_IDLE for trial_mode, _ in trials):
            print("ERROR: a 5 minute window under a 10 minute minimum should still be tried idle: {}".format(trials))
            failed = True
        if mode != EXPORT_MODE_IDLE:
            print("ERROR: a 5 minute window under a 10 minute minimum should come out idle, got mode {}".format(mode))
            failed = True
    finally:
        _restore(my_predbat, saved)
    return failed


def test_running_export_not_cut(my_predbat):
    """An export that started 25 minutes ago with 5 left is still tried and kept: the minimum is on the window, not on what remains."""
    print("**** test_running_export_not_cut ****")
    failed = False
    saved = _save(my_predbat, MIN_ATTRS)
    try:
        start = my_predbat.minutes_now - 25
        trials, mode, best_start = run_window(my_predbat, start, my_predbat.minutes_now + 5, 10, exporting=True)
        if (EXPORT_MODE_TARGET, start) not in trials:
            print("ERROR: the running export's full window was not tried: {}".format(trials))
            failed = True
        if mode != EXPORT_MODE_TARGET or best_start != start:
            print("ERROR: the running export should be kept over its full window, got mode {} start {}".format(mode, best_start))
            failed = True
    finally:
        _restore(my_predbat, saved)
    return failed


def test_new_export_in_last_minutes_not_tried(my_predbat):
    """A window with 5 minutes left that is not already exporting cannot start a new export under a 10 minute minimum."""
    print("**** test_new_export_in_last_minutes_not_tried ****")
    failed = False
    saved = _save(my_predbat, MIN_ATTRS)
    try:
        start = my_predbat.minutes_now - 25
        trials, mode, _ = run_window(my_predbat, start, my_predbat.minutes_now + 5, 10, exporting=False)
        if any(trial_mode == EXPORT_MODE_TARGET for trial_mode, _ in trials):
            print("ERROR: a new export with 5 minutes left was tried under a 10 minute minimum: {}".format(trials))
            failed = True
        if mode != EXPORT_MODE_IDLE:
            print("ERROR: a window with 5 minutes left and no export running should come out idle, got mode {}".format(mode))
            failed = True
    finally:
        _restore(my_predbat, saved)
    return failed


def test_short_exports_dropped_after_search(my_predbat):
    """After the search, any target export with less than the minimum left is turned off, except one already running."""
    print("**** test_short_exports_dropped_after_search ****")
    failed = False
    saved = _save(my_predbat, MIN_ATTRS + ("isExporting",))
    try:
        now = my_predbat.minutes_now
        target = pack_export_limit(EXPORT_MODE_TARGET, 4)
        cases = [
            # (fleet minimum, exporting now, windows, limits in, limits expected out)
            (10, False, [{"start": now + 60, "end": now + 65}, {"start": now + 90, "end": now + 120}], [target, target], [pack_export_limit(EXPORT_MODE_IDLE), target]),
            (10, True, [{"start": now - 25, "end": now + 5}, {"start": now + 60, "end": now + 65}], [target, target], [target, pack_export_limit(EXPORT_MODE_IDLE)]),
            (10, False, [{"start": now - 25, "end": now + 5}], [target], [pack_export_limit(EXPORT_MODE_IDLE)]),
            (10, False, [{"start": now + 60, "end": now + 70}], [target], [target]),
            (5, False, [{"start": now + 60, "end": now + 65}], [target], [target]),
        ]
        for minimum, exporting, windows, limits, expected in cases:
            my_predbat.min_export_minutes = minimum
            my_predbat.isExporting = exporting
            my_predbat.export_window_best = [dict(window, average=30.0) for window in windows]
            my_predbat.export_limits_best = list(limits)
            my_predbat.drop_short_exports()
            if my_predbat.export_limits_best != expected:
                print("ERROR: minimum {} exporting {} windows {} should leave limits {}, got {}".format(minimum, exporting, windows, expected, my_predbat.export_limits_best))
                failed = True
    finally:
        _restore(my_predbat, saved)
    return failed


def plan_short_window(my_predbat, minimum, late_pass_exports=False):
    """Plan a single 5 minute 60p export window through optimise_all_windows; returns the window's export mode, or None if dropped.

    With late_pass_exports the last pass (the charge swap) is made to leave that window exporting, as the levels and
    swap passes can, so the result shows whether optimise_all_windows still enforces the minimum after every pass.
    """
    reset_inverter(my_predbat)
    my_predbat.rate_min_forward = {}
    my_predbat.prediction_kernel_enable = False
    my_predbat.debug_enable = False
    my_predbat.calculate_best_charge = True
    my_predbat.calculate_best_export = True
    my_predbat.calculate_second_pass = False
    my_predbat.isExporting = False
    my_predbat.soc_max = 10.0
    my_predbat.soc_kw = 9.0
    my_predbat.reserve = 0.5
    for name in ("inverter_limit", "export_limit", "battery_rate_max_charge", "battery_rate_max_charge_dc", "battery_rate_max_discharge", "battery_rate_max_export"):
        setattr(my_predbat, name, 5 / 60.0)
    my_predbat.metric_min_improvement_export = 0.0
    my_predbat.pv_metric10_weight = 0.0
    my_predbat.pv_metric90_weight = 0.0
    my_predbat.min_export_minutes = minimum
    start = my_predbat.minutes_now + 60
    export_window_best = [{"start": start, "end": start + 5, "average": 60.0}]
    reset_rates(my_predbat, 30.8, 0.0)
    update_rates_export(my_predbat, export_window_best)
    pv_step, _, load_step, _ = make_step_data(my_predbat, pv_kw=0.0, load_kw=0.5)
    my_predbat.load_minutes_step = load_step
    my_predbat.load_minutes_step10 = load_step
    my_predbat.pv_forecast_minute_step = pv_step
    my_predbat.pv_forecast_minute10_step = pv_step
    my_predbat.prediction = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)
    export_limits_best = [pack_export_limit(EXPORT_MODE_IDLE)]
    result = my_predbat.run_prediction([], [], export_window_best, export_limits_best, False, end_record=my_predbat.forecast_minutes)
    my_predbat.charge_limit_best = []
    my_predbat.charge_window_best = []
    my_predbat.export_window_best = export_window_best
    my_predbat.export_limits_best = export_limits_best
    if late_pass_exports:
        real_swap_charge = my_predbat.optimise_swap_charge

        def swap_charge_leaving_short_export(*args, **kwargs):
            """Run the real charge swap, then leave the short window exporting as a late pass could."""
            real_swap_charge(*args, **kwargs)
            for window_n, window in enumerate(my_predbat.export_window_best):
                if window["end"] == start + 5:
                    my_predbat.export_limits_best[window_n] = pack_export_limit(EXPORT_MODE_TARGET, 5)

        my_predbat.optimise_swap_charge = swap_charge_leaving_short_export
    try:
        my_predbat.optimise_all_windows(result[0], result[8])
    finally:
        if late_pass_exports:
            del my_predbat.optimise_swap_charge
    for window, limit in zip(my_predbat.export_window_best, my_predbat.export_limits_best):
        if window["end"] == start + 5:
            return export_mode_of(limit)
    return None


def test_short_window_not_planned_end_to_end(my_predbat):
    """Through the whole optimiser a 5 minute high-rate window is exported with the default minimum and left off under 10."""
    print("**** test_short_window_not_planned_end_to_end ****")
    failed = False
    state = snapshot_scenario_state(my_predbat)
    saved = _save(my_predbat, MIN_ATTRS + ("isExporting", "charge_window_best", "charge_limit_best", "prediction"))
    try:
        default_mode = plan_short_window(my_predbat, 5)
        tesla_mode = plan_short_window(my_predbat, 10)
        late_default_mode = plan_short_window(my_predbat, 5, late_pass_exports=True)
        late_tesla_mode = plan_short_window(my_predbat, 10, late_pass_exports=True)
        print("Short window: export mode {} with a 5 minute minimum, {} with 10; after a late pass {} and {}".format(default_mode, tesla_mode, late_default_mode, late_tesla_mode))
        if late_default_mode != EXPORT_MODE_TARGET:
            print("ERROR: with the default minimum a late pass's 5 minute export should stand, got mode {}".format(late_default_mode))
            failed = True
        if late_tesla_mode == EXPORT_MODE_TARGET:
            print("ERROR: with a 10 minute minimum a late pass's 5 minute export must be turned off")
            failed = True
        if default_mode != EXPORT_MODE_TARGET:
            print("ERROR: with the default minimum the 5 minute 60p window should be exported, got mode {}".format(default_mode))
            failed = True
        if tesla_mode == EXPORT_MODE_TARGET:
            print("ERROR: with a 10 minute minimum the 5 minute window must not be exported")
            failed = True
    finally:
        _restore(my_predbat, saved)
        restore_scenario_state(my_predbat, state)
    return failed


def test_fleet_min_export_is_max(my_predbat):
    """The fleet minimum is the largest inverter minimum, rounded up to a 5 minute step."""
    print("**** test_fleet_min_export_is_max ****")
    failed = False
    saved = (my_predbat.inverters, my_predbat.args.get("num_inverters"), my_predbat.min_export_minutes)
    try:
        for minimums, expected in (((5, 5), 5), ((5, 10), 10), ((7, 5), 10), ((10, 15), 15)):
            inverters = []
            for inverter_id, minimum in enumerate(minimums):
                inverter = ActiveTestInverter(inverter_id, soc_kw=5, soc_max=10, now_utc=my_predbat.now_utc)
                inverter.inv_min_export_minutes = minimum
                inverters.append(inverter)
            my_predbat.inverters = inverters
            my_predbat.args["num_inverters"] = len(inverters)
            my_predbat.fetch_inverter_data()
            if my_predbat.min_export_minutes != expected:
                print("ERROR: inverter minimums {} should give a fleet minimum of {}, got {}".format(minimums, expected, my_predbat.min_export_minutes))
                failed = True
    finally:
        my_predbat.inverters, num_inverters, my_predbat.min_export_minutes = saved
        if num_inverters is None:
            my_predbat.args.pop("num_inverters", None)
        else:
            my_predbat.args["num_inverters"] = num_inverters
    return failed


def test_tesla_definition():
    """TESLA needs 10 minutes, stated in its INVERTER_DEF row and its discovery record; every other type keeps 5."""
    print("**** test_tesla_definition ****")
    failed = False
    if INVERTER_DEF["TESLA"].get("min_export_minutes") != 10:
        print("ERROR: INVERTER_DEF TESLA min_export_minutes should be 10, got {}".format(INVERTER_DEF["TESLA"].get("min_export_minutes")))
        failed = True
    if TESLA_CAPABILITIES.get("min_export_minutes") != 10:
        print("ERROR: TESLA_CAPABILITIES min_export_minutes should be 10, got {}".format(TESLA_CAPABILITIES.get("min_export_minutes")))
        failed = True
    if OPTIONAL_CAPABILITY_DEFAULTS.get("min_export_minutes") != 5:
        print("ERROR: OPTIONAL_CAPABILITY_DEFAULTS min_export_minutes should be 5, got {}".format(OPTIONAL_CAPABILITY_DEFAULTS.get("min_export_minutes")))
        failed = True
    others = sorted(name for name, row in INVERTER_DEF.items() if name != "TESLA" and row.get("min_export_minutes", 5) != 5)
    if others:
        print("ERROR: only TESLA should change min_export_minutes, also set on {}".format(others))
        failed = True
    return failed


def test_record_minutes_capability():
    """A discovery record's min_export_minutes is kept as a whole number of minutes; True/False or nonsense falls back to 5."""
    print("**** test_record_minutes_capability ****")
    failed = False
    for value, expected in ((10, 10), (True, 5), (0, 5), ("10", 5), (None, 5)):
        capabilities = {} if value is None else {"min_export_minutes": value}
        definition, _, _ = inverter_definition({"inverter_type": "TESLA", "capabilities": capabilities}, 2)
        if definition.get("min_export_minutes") != expected:
            print("ERROR: record min_export_minutes {!r} should rebuild as {}, got {}".format(value, expected, definition.get("min_export_minutes")))
            failed = True
    return failed


def test_reset_inverter_restores_minimum(my_predbat):
    """reset_inverter() puts both new fleet scalars back, so a test that raises the export minimum cannot leak it into later ones."""
    print("**** test_reset_inverter_restores_minimum ****")
    failed = False
    saved = (my_predbat.min_export_minutes, my_predbat.inverter_reserve_full_only_above_80)
    try:
        my_predbat.min_export_minutes = 10
        my_predbat.inverter_reserve_full_only_above_80 = True
        reset_inverter(my_predbat)
        if my_predbat.min_export_minutes != 5 or my_predbat.inverter_reserve_full_only_above_80:
            print("ERROR: reset_inverter should restore min_export_minutes 5 and the band flag off, got {} and {}".format(my_predbat.min_export_minutes, my_predbat.inverter_reserve_full_only_above_80))
            failed = True
    finally:
        my_predbat.min_export_minutes, my_predbat.inverter_reserve_full_only_above_80 = saved
    return failed


def run_min_export_length_tests(my_predbat):
    """Run the minimum export window length tests."""
    failed = False
    failed |= test_tesla_definition()
    failed |= test_record_minutes_capability()
    failed |= test_reset_inverter_restores_minimum(my_predbat)
    failed |= test_tesla_tries_no_export_under_minimum(my_predbat)
    failed |= test_default_still_tries_five_minutes(my_predbat)
    failed |= test_short_window_stays_idle(my_predbat)
    failed |= test_running_export_not_cut(my_predbat)
    failed |= test_new_export_in_last_minutes_not_tried(my_predbat)
    failed |= test_short_exports_dropped_after_search(my_predbat)
    failed |= test_short_window_not_planned_end_to_end(my_predbat)
    failed |= test_fleet_min_export_is_max(my_predbat)
    return failed
