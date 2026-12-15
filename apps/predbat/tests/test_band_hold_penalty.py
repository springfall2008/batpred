# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""A Powerwall hold in the 81-96% band costs its grid top-up losses in metric_keep (#6423).

Since firmware 25.18.4 a Powerwall honours no reserve between 81 and 99, so teslemetry._settable_reserve() runs a
hold there as a sawtooth: reserve 80 lets the battery cover the house, and a 100 reserve with grid charging tops it
back up once the SoC is 3% below the hold. The prediction keeps the hold flat with the house on the grid, which is
the right energy picture but misses the round-trip loss of serving the house from the battery and re-importing it.

With inverter_reserve_full_only_above_80 set, each step of a band hold adds the energy the hold kept the battery
from supplying, times (1 / round trip - 1), times the import rate, to metric_keep. Cost, imports and the SoC trace
are unchanged, so the plan's figures stay as they were and only the optimiser's choice moves.
"""

from tests.test_infra import reset_inverter, reset_rates, update_rates_export
from tests.test_kernel_parity import snapshot_scenario_state, restore_scenario_state, make_step_data, kernel_available
from tests.test_execute import ActiveTestInverter
from prediction import Prediction, BAND_HOLD_MIN_PERCENT, BAND_HOLD_ROUND_UP_PERCENT
from teslemetry import SIGNAL_MAX_SETTABLE_RESERVE, SIGNAL_HOLD_ROUND_UP_PERCENT
from const import PV_SCENARIO_NOMINAL, EXPORT_MODE_IDLE
from utils import calc_percent_limit, pack_export_limit

IMPORT_RATE = 30.8
WINDOW_MINUTES = 120
LOAD_KW = 0.5

# Result tuple fields from Prediction.run_prediction
COST, IMPORT_BATTERY, IMPORT_HOUSE, EXPORT, SOC_MIN, FINAL_SOC, SOC_MIN_MINUTE, BATTERY_CYCLE, METRIC_KEEP = range(9)


def run_hold(my_predbat, flag, soc_percent, limit_percent, pv_kw=0.0, losses=(1.0, 0.9, 0.9), freeze=False):
    """Run the Python prediction over a 2 hour charge window held at limit_percent, starting at soc_percent.

    losses is (inverter_loss, battery_loss, battery_loss_discharge). With freeze the window's limit is the reserve, as
    a freeze charge is planned. Returns the result tuple.
    """
    reset_inverter(my_predbat)
    reset_rates(my_predbat, IMPORT_RATE, 0.0)
    my_predbat.io_confirmed_credit = {}
    my_predbat.inverter_loss, my_predbat.battery_loss, my_predbat.battery_loss_discharge = losses
    my_predbat.set_reserve_enable = True
    my_predbat.set_charge_freeze = freeze
    my_predbat.soc_kw = my_predbat.soc_max * soc_percent / 100.0
    my_predbat.inverter_reserve_full_only_above_80 = flag
    my_predbat.prediction_kernel_enable = False
    if freeze:
        my_predbat.reserve = my_predbat.soc_max * limit_percent / 100.0
        my_predbat.reserve_percent = limit_percent
    pv_step, pv10_step, load_step, load10_step = make_step_data(my_predbat, pv_kw=pv_kw, load_kw=LOAD_KW)
    window = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + WINDOW_MINUTES, "average": IMPORT_RATE}]
    prediction = Prediction(my_predbat, pv_step, pv10_step, load_step, load10_step)
    limit = [my_predbat.soc_max * limit_percent / 100.0]
    return prediction.run_prediction(limit, window, [], [], PV_SCENARIO_NOMINAL, my_predbat.forecast_minutes, save=None, cache=False, export_floor=False)


def test_band_hold_penalised(my_predbat):
    """A 93% hold adds held-back load x (1/round trip - 1) x import rate to metric_keep."""
    print("**** test_band_hold_penalised ****")
    failed = False
    off = run_hold(my_predbat, False, 93, 93)
    on = run_hold(my_predbat, True, 93, 93)
    # Inverter loss 1.0 and 0.9 each way on the battery: the 2 hours of 0.5 kW house load (1 kWh) held off the battery
    # would really be served from it and re-imported at 1 / 0.81 kWh
    expected = LOAD_KW * WINDOW_MINUTES / 60.0 * (1.0 / (0.9 * 0.9) - 1.0) * IMPORT_RATE
    gained = on[METRIC_KEEP] - off[METRIC_KEEP]
    if abs(gained - expected) > 1e-3:
        print("ERROR: a 93% band hold should add {:.4f} to metric_keep, added {:.4f}".format(expected, gained))
        failed = True
    lossy_off = run_hold(my_predbat, False, 93, 93, losses=(0.96, 0.95, 0.95))
    lossy_on = run_hold(my_predbat, True, 93, 93, losses=(0.96, 0.95, 0.95))
    if not lossy_on[METRIC_KEEP] > lossy_off[METRIC_KEEP]:
        print("ERROR: with inverter losses a band hold should still add to metric_keep: on {} off {}".format(lossy_on[METRIC_KEEP], lossy_off[METRIC_KEEP]))
        failed = True
    if lossy_on[COST] != lossy_off[COST]:
        print("ERROR: the band hold penalty must not change cost: on {} off {}".format(lossy_on[COST], lossy_off[COST]))
        failed = True
    return failed


def test_band_hold_cost_unchanged(my_predbat):
    """The penalty is steering only: cost, imports, export and the battery are identical with and without it."""
    print("**** test_band_hold_cost_unchanged ****")
    failed = False
    off = run_hold(my_predbat, False, 93, 93)
    on = run_hold(my_predbat, True, 93, 93)
    for index, name in ((COST, "cost"), (IMPORT_BATTERY, "import_kwh_battery"), (IMPORT_HOUSE, "import_kwh_house"), (EXPORT, "export_kwh"), (FINAL_SOC, "final soc"), (SOC_MIN, "soc_min")):
        if on[index] != off[index]:
            print("ERROR: the band hold penalty changed {}: on {} off {}".format(name, on[index], off[index]))
            failed = True
    return failed


def test_hold_at_80_and_97_not_penalised(my_predbat):
    """A hold at 80% is honoured as asked and one at 97% goes to a 100 reserve, so neither is penalised."""
    print("**** test_hold_at_80_and_97_not_penalised ****")
    failed = False
    for percent in (80, 97):
        off = run_hold(my_predbat, False, percent, percent)
        on = run_hold(my_predbat, True, percent, percent)
        if on[METRIC_KEEP] != off[METRIC_KEEP]:
            print("ERROR: a {}% hold should not be penalised: metric_keep on {} off {}".format(percent, on[METRIC_KEEP], off[METRIC_KEEP]))
            failed = True
    return failed


def test_freeze_charge_in_band_penalised(my_predbat):
    """A freeze charge above 80% is a band hold on the device too, so it is penalised."""
    print("**** test_freeze_charge_in_band_penalised ****")
    failed = False
    off = run_hold(my_predbat, False, 90, 90, freeze=True)
    on = run_hold(my_predbat, True, 90, 90, freeze=True)
    if not on[METRIC_KEEP] > off[METRIC_KEEP]:
        print("ERROR: a 90% freeze charge should be penalised: metric_keep on {} off {}".format(on[METRIC_KEEP], off[METRIC_KEEP]))
        failed = True
    return failed


def test_pv_covering_load_no_penalty(my_predbat):
    """With solar covering the house nothing is held off the battery, so there is nothing to top up."""
    print("**** test_pv_covering_load_no_penalty ****")
    failed = False
    off = run_hold(my_predbat, False, 93, 93, pv_kw=1.0)
    on = run_hold(my_predbat, True, 93, 93, pv_kw=1.0)
    if on[METRIC_KEEP] != off[METRIC_KEEP]:
        print("ERROR: a band hold with solar covering the house should not be penalised: metric_keep on {} off {}".format(on[METRIC_KEEP], off[METRIC_KEEP]))
        failed = True
    return failed


def test_band_constants_match_teslemetry():
    """The prediction's band is the one the Teslemetry component runs as a sawtooth."""
    print("**** test_band_constants_match_teslemetry ****")
    failed = False
    if BAND_HOLD_MIN_PERCENT != SIGNAL_MAX_SETTABLE_RESERVE or BAND_HOLD_ROUND_UP_PERCENT != SIGNAL_HOLD_ROUND_UP_PERCENT:
        print("ERROR: prediction band {}-{} differs from teslemetry's {}-{}".format(BAND_HOLD_MIN_PERCENT, BAND_HOLD_ROUND_UP_PERCENT, SIGNAL_MAX_SETTABLE_RESERVE, SIGNAL_HOLD_ROUND_UP_PERCENT))
        failed = True
    return failed


def test_fleet_flag_any(my_predbat):
    """One Powerwall in the fleet turns the band penalty on; none leaves it off."""
    print("**** test_fleet_flag_any ****")
    failed = False
    saved = (my_predbat.inverters, my_predbat.args.get("num_inverters"), my_predbat.inverter_reserve_full_only_above_80)
    try:
        for flags, expected in (((False, False), False), ((False, True), True), ((True,), True)):
            inverters = []
            for inverter_id, flag in enumerate(flags):
                inverter = ActiveTestInverter(inverter_id, soc_kw=5, soc_max=10, now_utc=my_predbat.now_utc)
                inverter.inv_reserve_full_only_above_80 = flag
                inverters.append(inverter)
            my_predbat.inverters = inverters
            my_predbat.args["num_inverters"] = len(inverters)
            my_predbat.fetch_inverter_data()
            if my_predbat.inverter_reserve_full_only_above_80 != expected:
                print("ERROR: inverter flags {} should give a fleet flag of {}, got {}".format(flags, expected, my_predbat.inverter_reserve_full_only_above_80))
                failed = True
    finally:
        my_predbat.inverters, num_inverters, my_predbat.inverter_reserve_full_only_above_80 = saved
        if num_inverters is None:
            my_predbat.args.pop("num_inverters", None)
        else:
            my_predbat.args["num_inverters"] = num_inverters
    return failed


# The marginal hold scenario: a 6 hour day-rate window the battery could hold through at 93%, then a 2 hour 34p export
HOLD_HOURS = 6
EXPORT_HOURS = 2
EXPORT_RATE = 34.0
PLAN_LOSS = 0.97


def plan_marginal_hold(my_predbat, flag, export_rate=EXPORT_RATE, kernel=False):
    """Plan the marginal hold scenario through the real optimiser and return the level the day window holds at, as a percent.

    A freeze charge (the limit at the reserve) holds where the battery is, so it returns the starting 93%. A window the
    optimiser dropped returns None.

    The battery starts at 93% with the house drawing 0.5 kW and no solar. Import is 30.8p throughout; export pays
    export_rate in a window after the day window and nothing elsewhere. Holding saves the battery for the export,
    which earns about export x 0.97^2 per battery kWh against the 30.8 / 0.97^2 the house would otherwise save, so
    the hold gains roughly 3p per kWh - less than the ~3.75p per battery kWh the band hold's top-ups cost.
    Everything but the flag is built afresh each call, so the flag is the only difference between two runs.
    """
    reset_inverter(my_predbat)
    my_predbat.rate_min_forward = {}
    my_predbat.prediction_kernel_enable = kernel
    my_predbat.debug_enable = False
    my_predbat.calculate_best_charge = True
    my_predbat.calculate_best_export = True
    my_predbat.calculate_second_pass = False
    my_predbat.soc_max = 10.0
    my_predbat.soc_kw = 9.3
    my_predbat.reserve = 0.5
    my_predbat.set_reserve_enable = True
    my_predbat.set_charge_freeze = True
    my_predbat.inverter_loss = PLAN_LOSS
    my_predbat.battery_loss = PLAN_LOSS
    my_predbat.battery_loss_discharge = PLAN_LOSS
    my_predbat.metric_battery_cycle = 0.0
    my_predbat.metric_min_improvement = 0.0
    my_predbat.metric_min_improvement_export = 0.0
    my_predbat.pv_metric10_weight = 0.0
    my_predbat.pv_metric90_weight = 0.0
    my_predbat.best_soc_keep = 0.0
    my_predbat.inverter_reserve_full_only_above_80 = flag
    # A 5 kW Powerwall-sized battery and inverter, so the whole held energy can leave in the export window
    my_predbat.inverter_limit = 5 / 60.0
    my_predbat.export_limit = 5 / 60.0
    my_predbat.battery_rate_max_charge = 5 / 60.0
    my_predbat.battery_rate_max_charge_dc = 5 / 60.0
    my_predbat.battery_rate_max_discharge = 5 / 60.0
    my_predbat.battery_rate_max_export = 5 / 60.0

    hold_end = my_predbat.minutes_now + HOLD_HOURS * 60
    charge_window_best = [{"start": my_predbat.minutes_now, "end": hold_end, "average": IMPORT_RATE}]
    export_window_best = [{"start": hold_end, "end": hold_end + EXPORT_HOURS * 60, "average": export_rate}]
    reset_rates(my_predbat, IMPORT_RATE, 0.0)
    update_rates_export(my_predbat, export_window_best)

    pv_step, pv10_step, load_step, load10_step = make_step_data(my_predbat, pv_kw=0.0, load_kw=LOAD_KW)
    my_predbat.load_minutes_step = load_step
    my_predbat.load_minutes_step10 = load_step
    my_predbat.pv_forecast_minute_step = pv_step
    my_predbat.pv_forecast_minute10_step = pv_step
    my_predbat.prediction = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)

    end_record = my_predbat.forecast_minutes
    charge_limit_best = [0]
    export_limits_best = [pack_export_limit(EXPORT_MODE_IDLE)]
    result = my_predbat.run_prediction(charge_limit_best, charge_window_best, export_window_best, export_limits_best, False, end_record=end_record)
    my_predbat.charge_limit_best = charge_limit_best
    my_predbat.export_limits_best = export_limits_best
    my_predbat.charge_window_best = charge_window_best
    my_predbat.export_window_best = export_window_best
    my_predbat.optimise_all_windows(result[0], result[METRIC_KEEP])
    if not my_predbat.charge_window_best or my_predbat.charge_window_best[0]["start"] != my_predbat.minutes_now:
        return None
    limit = my_predbat.charge_limit_best[0]
    if limit == my_predbat.reserve:
        # A freeze charge: the window holds the battery where it is, 93% here
        return calc_percent_limit(my_predbat.soc_kw, my_predbat.soc_max)
    return calc_percent_limit(limit, my_predbat.soc_max)


def in_band(percent):
    """Whether a planned hold percent is one a Powerwall runs as a sawtooth."""
    return percent is not None and BAND_HOLD_MIN_PERCENT < percent < BAND_HOLD_ROUND_UP_PERCENT


def test_marginal_band_hold_planned_only_when_flag_off(my_predbat):
    """The acceptance test for #6423: the same marginal hold is planned in the band with the flag off and not with it on.

    With the flag off the optimiser freezes at 93%, a hold the Powerwall can only run as a grid-topped sawtooth. With
    it on, that hold costs more than it saves, and the optimiser tops the battery up to 97% or more instead - a level
    the device holds as a real 100% reserve, which is still worth it here. Either way the plan stops asking for
    something the device cannot do.
    """
    print("**** test_marginal_band_hold_planned_only_when_flag_off ****")
    failed = False
    engines = [False] + ([True] if kernel_available()[0] else [])
    for kernel in engines:
        engine = "C++ kernel" if kernel else "Python engine"
        off_percent = plan_marginal_hold(my_predbat, False, kernel=kernel)
        on_percent = plan_marginal_hold(my_predbat, True, kernel=kernel)
        print("Marginal hold ({}): day window holds at {}% with the band penalty off, {}% with it on".format(engine, off_percent, on_percent))
        if not in_band(off_percent):
            print("ERROR: ({}) with the band penalty off the marginal hold should be planned in 81-96%, got {}%".format(engine, off_percent))
            failed = True
        if in_band(on_percent):
            print("ERROR: ({}) with the band penalty on the marginal hold should not be planned in 81-96%, got {}%".format(engine, on_percent))
            failed = True
    return failed


def run_band_hold_penalty_tests(my_predbat):
    """Run the band hold penalty tests."""
    failed = False
    state = snapshot_scenario_state(my_predbat)
    saved_kernel = my_predbat.prediction_kernel_enable
    try:
        failed |= test_band_constants_match_teslemetry()
        failed |= test_band_hold_penalised(my_predbat)
        failed |= test_band_hold_cost_unchanged(my_predbat)
        failed |= test_hold_at_80_and_97_not_penalised(my_predbat)
        failed |= test_freeze_charge_in_band_penalised(my_predbat)
        failed |= test_pv_covering_load_no_penalty(my_predbat)
        failed |= test_fleet_flag_any(my_predbat)
        failed |= test_marginal_band_hold_planned_only_when_flag_off(my_predbat)
    finally:
        restore_scenario_state(my_predbat, state)
        my_predbat.prediction_kernel_enable = saved_kernel
    return failed
