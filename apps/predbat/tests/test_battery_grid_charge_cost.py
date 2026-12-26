# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Tests for metric_battery_grid_charge_cost, an extra cost per kWh of grid energy that ends up in the battery.

Some installations lose money on every kWh charged from the grid on top of the import rate - for example a
generation subsidy paid on a generation meter that counts the energy going into a hybrid inverter as negative
generation. The setting adds that cost to the plan metric for the grid import that covers the battery's AC
charge demand only, so charging from solar and grid import that serves the house are unaffected.
"""

from config import CONFIG_ITEMS
from prediction import Prediction
from tests.test_infra import reset_inverter, reset_rates, reset_rates2, simple_scenario, update_rates_import
from utils import dp2
from tests.test_kernel_parity import kernel_available
from tests.test_optimise_levels import run_optimise_levels
from tests.test_export_block_cheap_import import NIGHT_RATE, _describe, _night_minutes_offered, _setup as setup_export_block

GRID_CHARGE_COST = 4.0


def run_grid_charge_scenario(my_predbat, grid_charge_cost, **kwargs):
    """Run one simple_scenario with the given grid charge cost and return the raw prediction results.

    simple_scenario sets up the battery, inverter and step data and builds the Prediction (which copies the
    grid charge cost from my_predbat), then the scenario is re-run through thread_run_prediction_single so
    the caller gets the unrounded metric and import figures rather than simple_scenario's coarse asserts.
    """
    my_predbat.metric_battery_grid_charge_cost = grid_charge_cost
    _, prediction = simple_scenario(
        "grid_charge_cost_{}".format(grid_charge_cost),
        my_predbat,
        assert_final_metric=0,
        assert_final_soc=0,
        quiet=True,
        ignore_failed=True,
        return_prediction_handle=True,
        **kwargs,
    )
    charge = kwargs.get("charge", 0)
    charge_limit = [charge] if charge > 0 else []
    charge_window = [{"start": my_predbat.minutes_now, "end": my_predbat.forecast_minutes + my_predbat.minutes_now, "average": 0}] if charge > 0 else []
    metric, import_kwh_battery, import_kwh_house, export_kwh, soc_min, final_soc, soc_min_minute, battery_cycle, metric_keep, final_iboost, final_carbon_g = prediction.thread_run_prediction_single(
        charge_limit, charge_window, [], [], kwargs.get("pv10", False), end_record=my_predbat.end_record, step=5
    )
    return metric, import_kwh_battery + import_kwh_house, final_soc


def check_grid_charge_delta(my_predbat, name, expected_grid_to_battery, **kwargs):
    """Compare a scenario with and without the grid charge cost.

    The metric must rise by exactly GRID_CHARGE_COST per kWh of grid energy into the battery, and nothing
    else about the simulation may change. expected_grid_to_battery may be a number or a callable taking
    the zero-cost run's (import_kwh, final_soc). Returns True on failure.
    """
    metric_zero, import_zero, soc_zero = run_grid_charge_scenario(my_predbat, 0.0, **kwargs)
    metric_cost, import_cost, soc_cost = run_grid_charge_scenario(my_predbat, GRID_CHARGE_COST, **kwargs)
    if callable(expected_grid_to_battery):
        expected_grid_to_battery = expected_grid_to_battery(import_zero, soc_zero)
    expected_delta = GRID_CHARGE_COST * expected_grid_to_battery
    delta = metric_cost - metric_zero
    failed = False
    # 4dp rounding of the kernel's scalar results leaves a little slack
    if abs(delta - expected_delta) > 0.002:
        print("ERROR: {}: metric rose by {} with the grid charge cost, expected {} ({} kWh grid to battery)".format(name, round(delta, 4), round(expected_delta, 4), round(expected_grid_to_battery, 4)))
        failed = True
    if abs(import_cost - import_zero) > 0.0001 or abs(soc_cost - soc_zero) > 0.0001:
        print("ERROR: {}: the grid charge cost changed the energy flows (import {} -> {}, final SoC {} -> {})".format(name, import_zero, import_cost, soc_zero, soc_cost))
        failed = True
    if not failed:
        print("  {}: metric +{} for {} kWh grid to battery - ok".format(name, round(delta, 4), round(expected_grid_to_battery, 4)))
    return failed


def check_grid_charge_partial_hybrid(my_predbat, inverter_loss, common):
    """Hybrid charging with 0 < DC PV < charge rate: only the residual AC demand is charged. Returns True on failure.

    With 0.5 kW of DC PV against a 1.0 kW charge rate, every hour of charging stores 1.0 kWh of DC (before
    battery loss) of which PV supplies 0.5 kWh, so the grid supplies the other 0.5 kWh through the inverter:
    0.5 / inverter_loss kWh of AC import per hour of charging. The expectation is derived from the final SoC
    rather than from the import, so a sign slip or the wrong loss factor on pv_dc fails here.
    """
    pv_kw = 0.5
    load_kw = 0.5
    charge_kw = common["battery_rate_max_charge"]
    battery_loss = common["battery_loss"]
    scenario_errors = []

    def expected(imp, soc):
        hours_charging = soc / battery_loss / charge_kw
        grid_to_battery = hours_charging * (charge_kw - pv_kw) / inverter_loss
        if not 0 < grid_to_battery < hours_charging * charge_kw / inverter_loss:
            scenario_errors.append("the scenario is not a partial top-up ({} kWh grid to battery)".format(round(grid_to_battery, 4)))
        if abs(imp - load_kw * hours_charging - grid_to_battery) > 0.001:
            # The DC PV goes into the battery and the house is served from the grid, so the import less the
            # house load must be the residual AC demand too
            scenario_errors.append("imported {} kWh, {} kWh more than the house load, but the residual AC demand is {} kWh".format(round(imp, 4), round(imp - load_kw * hours_charging, 4), round(grid_to_battery, 4)))
        return grid_to_battery

    # A battery that never fills, so every step charges at the full rate - in the step where a battery tops
    # out, PV covers a larger share of the smaller draw and the per-hour split above no longer holds.
    # The house load keeps the import above the battery's share, so the min() in the simulation term cannot
    # hide an overestimate of the residual demand (a sign slip on pv_dc) behind the import.
    never_full = dict(common, battery_size=100.0, charge=100.0)
    failed = check_grid_charge_delta(my_predbat, "partial_solar_hybrid", expected, load_amount=load_kw, pv_amount=pv_kw, hybrid=True, **never_full)
    for error in scenario_errors:
        print("ERROR: partial_solar_hybrid: {}".format(error))
        failed = True
    return failed


def check_grid_charge_dispatch_gone(my_predbat, common):
    """A car in a dispatch that has gone away is not charged as grid energy into the battery. Returns True on failure.

    Every minute is flagged io_adjusted and the scenario runs as PV10, so after the first half hour each
    step is dispatch_gone: the car's energy (car_gone_kwh) joins the grid balance after the battery has acted.
    On an AC-coupled system with PV, the PV surplus meets part of the battery's AC demand, so the import is
    the car plus the battery's grid top-up. Only that top-up may carry the cost: without the car_gone_kwh
    exclusion the min() would land on the battery's whole AC demand instead, charging the PV share too.

    The battery's top-up in a gone step equals the same charge without the car, since the car neither holds
    nor feeds the battery. The first half hour is not a gone dispatch (dispatch_gone needs minute > 30), so
    there the car is ordinary house load that PV serves first, and the battery's whole demand is from the grid.
    """
    saved_io_adjusted = my_predbat.io_adjusted
    saved_io_confirmed_credit = my_predbat.io_confirmed_credit
    saved_car_charging_loss = my_predbat.car_charging_loss
    car_kw = 2.0
    pv_kw = 0.5
    nominal_minutes = 35  # the 5-minute steps at minutes 0..30
    failed = False
    try:
        my_predbat.io_adjusted = {minute: True for minute in range(my_predbat.minutes_now, my_predbat.minutes_now + my_predbat.forecast_minutes)}
        my_predbat.io_confirmed_credit = {}
        my_predbat.car_charging_loss = 1.0
        gone = dict(common, battery_size=100.0, charge=100.0, load_amount=0.0, pv_amount=pv_kw, hybrid=False, pv10=True, car_charging_from_battery=False, car_energy_reported_load=True)

        _, import_battery_only, _ = run_grid_charge_scenario(my_predbat, 0.0, charge_car=0, **gone)
        _, import_with_car, _ = run_grid_charge_scenario(my_predbat, 0.0, charge_car=car_kw, **gone)
        if import_with_car - import_battery_only < car_kw:
            # Guard: the car must really be charging, or the exclusion below is not exercised
            print("ERROR: dispatch_gone_car: the car added only {} kWh of import".format(round(import_with_car - import_battery_only, 4)))
            failed = True
        expected = import_battery_only + pv_kw * nominal_minutes / 60.0
        failed |= check_grid_charge_delta(my_predbat, "dispatch_gone_car", expected, charge_car=car_kw, **gone)
    finally:
        my_predbat.io_adjusted = saved_io_adjusted
        my_predbat.io_confirmed_credit = saved_io_confirmed_credit
        my_predbat.car_charging_loss = saved_car_charging_loss
        my_predbat.num_cars = 0
    return failed


def check_grid_charge_eco_surplus(my_predbat, common):
    """ECO charging from surplus PV carries no grid charge cost, on hybrid and AC-coupled. Returns True on failure.

    1 kW of PV against a 0.5 kW house load, no charge window and a battery that never fills: the battery
    takes the whole 0.5 kW surplus all day (below its 1 kW charge rate). That is where the AC-coupled ECO
    model shows an import of the conversion loss while the battery charges (#6761). The cost only counts in
    forced-charge steps, the only ones in which the battery charges from the grid, so that import carries none.
    """
    eco = dict(common, battery_size=100.0, charge=0)
    failed = False
    for name, hybrid in (("eco_surplus_hybrid", True), ("eco_surplus_ac_coupled", False)):
        _, _, soc = run_grid_charge_scenario(my_predbat, 0.0, load_amount=0.5, pv_amount=1.0, hybrid=hybrid, **eco)
        if soc <= 1.0:
            # Guard: the battery must really charge from the surplus, or a zero cost proves nothing
            print("ERROR: {}: the battery only reached {} kWh".format(name, round(soc, 4)))
            failed = True
        failed |= check_grid_charge_delta(my_predbat, name, 0.0, load_amount=0.5, pv_amount=1.0, hybrid=hybrid, **eco)
    return failed


def run_grid_charge_simulation_tests(my_predbat, prediction_kernel):
    """The simulation charges the cost on grid energy into the battery only. Returns True on failure."""
    print("**** Running battery grid charge cost simulation tests{} ****".format(" (C++ prediction kernel)" if prediction_kernel else ""))
    my_predbat.prediction_kernel_enable = prediction_kernel
    reset_inverter(my_predbat)
    reset_rates(my_predbat, 10.0, 5.0)
    failed = False

    battery_loss = 0.95
    inverter_loss = 0.9
    common = dict(battery_size=10.0, battery_soc=0.0, charge=10.0, battery_loss=battery_loss, inverter_loss=inverter_loss, inverter_limit=3.0, export_limit=3.0, battery_rate_max_charge=1.0)
    # AC energy that has to go into the inverter to store this much in the battery
    grid_for_soc = lambda soc: soc / battery_loss / inverter_loss  # noqa: E731

    # Grid only: every kWh imported goes into the battery, including the inverter and battery losses
    failed |= check_grid_charge_delta(my_predbat, "grid_only_hybrid", lambda imp, soc: imp, load_amount=0.0, pv_amount=0.0, hybrid=True, **common)
    failed |= check_grid_charge_delta(my_predbat, "grid_only_ac_coupled", lambda imp, soc: imp, load_amount=0.0, pv_amount=0.0, hybrid=False, **common)
    failed |= check_grid_charge_delta(my_predbat, "grid_only_soc", lambda imp, soc: grid_for_soc(soc), load_amount=0.0, pv_amount=0.0, hybrid=True, **common)

    # House load during the charge: import covers the house too, but only the battery's share is charged
    failed |= check_grid_charge_delta(my_predbat, "grid_with_house_load", lambda imp, soc: grid_for_soc(soc), load_amount=0.5, pv_amount=0.0, hybrid=True, **common)

    # Solar covers the whole charge (DC on a hybrid, AC surplus on an AC-coupled system): no cost at all
    failed |= check_grid_charge_delta(my_predbat, "solar_charge_hybrid", 0.0, load_amount=0.0, pv_amount=2.0, hybrid=True, **common)
    failed |= check_grid_charge_delta(my_predbat, "solar_charge_ac_coupled", 0.0, load_amount=0.0, pv_amount=2.0, hybrid=False, **common)

    # Solar covers part of the charge on an AC-coupled system: only the grid top-up is charged
    failed |= check_grid_charge_delta(my_predbat, "part_solar_ac_coupled", lambda imp, soc: imp, load_amount=0.0, pv_amount=0.5, hybrid=False, **common)

    # Solar covers part of the charge on a hybrid: DC PV meets half the 1 kW charge rate, so -(battery_draw + pv_dc)
    # is the residual AC demand and only that top-up is charged, after the inverter loss
    failed |= check_grid_charge_partial_hybrid(my_predbat, inverter_loss, common)

    # A car in a dispatch that has gone away (worst-case PV10 run) is met by the grid, never the battery, so its
    # share of the import must not be charged as grid energy into the battery
    failed |= check_grid_charge_dispatch_gone(my_predbat, common)

    # No charge window, battery discharging to the house: no grid charging, no cost
    discharge = dict(common, battery_soc=10.0, charge=0)
    failed |= check_grid_charge_delta(my_predbat, "discharge_only", 0.0, load_amount=0.5, pv_amount=0.0, hybrid=True, **discharge)

    # No charge window, battery charging from surplus PV in ECO: the battery never charges from the grid outside
    # a forced charge, so there is no cost - even where the ECO model shows an import while it charges (#6761,
    # the AC-coupled conversion loss), which must not be read as grid energy into the battery
    failed |= check_grid_charge_eco_surplus(my_predbat, common)

    my_predbat.metric_battery_grid_charge_cost = 0.0
    my_predbat.prediction_kernel_enable = False
    reset_inverter(my_predbat)
    return failed


def run_grid_charge_battery_value_tests(my_predbat):
    """battery_value_rate counts the grid charge cost of refilling a kWh. Returns True on failure."""
    print("**** Running battery grid charge cost battery value tests ****")
    reset_inverter(my_predbat)
    # Alternating 10p / 20p so the replacement cost is not capped at the highest import rate
    reset_rates2(my_predbat, 10.0, 5.0)
    saved_scaling = my_predbat.metric_battery_value_export_scaling
    saved_inverter_loss = my_predbat.inverter_loss
    saved_battery_loss = my_predbat.battery_loss
    failed = False
    try:
        my_predbat.metric_battery_value_export_scaling = 1.0
        my_predbat.inverter_loss = 0.96
        my_predbat.battery_loss = 0.97
        minute = my_predbat.minutes_now
        my_predbat.metric_battery_grid_charge_cost = 0.0
        value_zero = my_predbat.battery_value_rate(minute)
        my_predbat.metric_battery_grid_charge_cost = GRID_CHARGE_COST
        value_cost = my_predbat.battery_value_rate(minute)
        expected = GRID_CHARGE_COST / my_predbat.inverter_loss / my_predbat.battery_loss
        if abs((value_cost - value_zero) - expected) > 1e-9:
            print("ERROR: battery_value_rate rose by {} with the grid charge cost, expected {}".format(value_cost - value_zero, expected))
            failed = True
        else:
            print("  battery value {} -> {} - ok".format(round(value_zero, 4), round(value_cost, 4)))
    finally:
        my_predbat.metric_battery_grid_charge_cost = 0.0
        my_predbat.metric_battery_value_export_scaling = saved_scaling
        my_predbat.inverter_loss = saved_inverter_loss
        my_predbat.battery_loss = saved_battery_loss
        reset_rates(my_predbat, 10.0, 5.0)
    return failed


def run_grid_charge_battery_value_cap_tests(my_predbat):
    """On a flat tariff the battery value stays at its cap, which the grid charge cost does not raise. Returns True on failure.

    The cap is what a stored kWh can realise by avoiding an import at the highest rate after losses. The
    grid charge cost is paid on the way into the battery, not on the way out, so it raises the replacement
    cost but not what discharging can save - lifting the cap with it would value stored energy above what
    it can realise, which is exactly what the cap is there to prevent.
    """
    print("**** Running battery grid charge cost battery value cap tests ****")
    reset_inverter(my_predbat)
    reset_rates(my_predbat, 10.0, 5.0)
    saved = (my_predbat.metric_battery_value_export_scaling, my_predbat.inverter_loss, my_predbat.battery_loss)
    failed = False
    try:
        my_predbat.metric_battery_value_export_scaling = 1.0
        my_predbat.inverter_loss = 0.96
        my_predbat.battery_loss = 0.97
        minute = my_predbat.minutes_now
        cap = 10.0 * my_predbat.inverter_loss * my_predbat.battery_loss - my_predbat.metric_battery_cycle
        my_predbat.metric_battery_grid_charge_cost = 0.0
        value_zero = my_predbat.battery_value_rate(minute)
        my_predbat.metric_battery_grid_charge_cost = GRID_CHARGE_COST
        value_cost = my_predbat.battery_value_rate(minute)
        if abs(value_zero - cap) > 1e-9 or abs(value_cost - cap) > 1e-9:
            print("ERROR: flat 10p tariff: battery value should stay at the {} cap with and without the grid charge cost, got {} and {}".format(round(cap, 4), value_zero, value_cost))
            failed = True
        else:
            print("  flat tariff battery value stays at the {} cap - ok".format(round(cap, 4)))
    finally:
        my_predbat.metric_battery_grid_charge_cost = 0.0
        my_predbat.metric_battery_value_export_scaling, my_predbat.inverter_loss, my_predbat.battery_loss = saved
        reset_rates(my_predbat, 10.0, 5.0)
    return failed


def run_grid_charge_output_tests(my_predbat):
    """The plan's adjusted import rate and the options log line include the grid charge cost. Returns True on failure.

    import_rate_adjusted (JSON plan, also read by the agent tools) and the plan_debug HTML figure are the
    cost of a kWh delivered from the battery after charging it from the grid at that slot's rate, so with a
    non-zero cost they must be (rate + cost) / losses + cycle cost. log_option_best names the setting only
    when it is non-zero.
    """
    print("**** Running battery grid charge cost output tests ****")
    failed = False
    my_predbat.load_user_config()
    my_predbat.fetch_config_options()
    reset_inverter(my_predbat)
    my_predbat.forecast_minutes = 24 * 60
    my_predbat.end_record = 48 * 60
    my_predbat.debug_enable = False
    my_predbat.soc_max = 10.0
    my_predbat.soc_kw = 5.0
    my_predbat.num_inverters = 1
    my_predbat.reserve = 0.5
    my_predbat.inverter_loss = 0.96
    my_predbat.battery_loss = 0.97
    my_predbat.metric_battery_cycle = 0.5

    pv_step = {}
    load_step = {}
    for minute in range(0, my_predbat.forecast_minutes, 5):
        pv_step[minute] = 0
        load_step[minute] = 0.5 / (60 / 5)
    my_predbat.load_minutes_step = load_step
    my_predbat.load_minutes_step10 = load_step
    my_predbat.pv_forecast_minute_step = pv_step
    my_predbat.pv_forecast_minute10_step = pv_step

    saved_plan_debug = my_predbat.plan_debug
    saved_log = my_predbat.log
    try:
        for grid_charge_cost in (0.0, GRID_CHARGE_COST):
            my_predbat.metric_battery_grid_charge_cost = grid_charge_cost
            my_predbat.prediction = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)
            charge_window_best = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 60, "average": 10.0}]
            reset_rates(my_predbat, 10.0, 5.0)
            update_rates_import(my_predbat, charge_window_best)
            my_predbat.run_prediction([0], charge_window_best, [], [], False, end_record=my_predbat.end_record, save="best")
            my_predbat.charge_limit_best = [0]
            my_predbat.export_limits_best = []
            my_predbat.charge_window_best = charge_window_best
            my_predbat.export_window_best = []

            my_predbat.plan_debug = True
            html_plan, raw_plan = my_predbat.publish_html_plan(pv_step, pv_step, load_step, load_step, my_predbat.end_record, publish=False)
            row = next((r for r in (raw_plan or {}).get("rows", []) if r.get("slot_minute") == my_predbat.minutes_now), None)
            adjusted = (10.0 + grid_charge_cost) / my_predbat.battery_loss / my_predbat.inverter_loss + my_predbat.metric_battery_cycle
            if row is None:
                print("ERROR: grid charge cost {}: no plan row for minute {}".format(grid_charge_cost, my_predbat.minutes_now))
                failed = True
            elif row.get("import_rate_adjusted") != dp2(adjusted):
                print("ERROR: grid charge cost {}: import_rate_adjusted {} expected {}".format(grid_charge_cost, row.get("import_rate_adjusted"), dp2(adjusted)))
                failed = True
            if "(%02.02f)" % adjusted not in html_plan:
                print("ERROR: grid charge cost {}: plan_debug HTML does not show the adjusted import rate ({:.2f})".format(grid_charge_cost, adjusted))
                failed = True

            logged = []
            my_predbat.log = lambda msg, *args, **kwargs: logged.append(msg)
            my_predbat.log_option_best()
            my_predbat.log = saved_log
            options = "".join(logged)
            named = "metric_battery_grid_charge_cost(" in options
            if grid_charge_cost and "metric_battery_grid_charge_cost({}{}/kWh)".format(grid_charge_cost, my_predbat.currency_symbols[1]) not in options:
                print("ERROR: log_option_best does not show metric_battery_grid_charge_cost({}): {}".format(grid_charge_cost, options))
                failed = True
            elif not grid_charge_cost and named:
                print("ERROR: log_option_best names metric_battery_grid_charge_cost while it is 0: {}".format(options))
                failed = True
            if not failed:
                print("  grid charge cost {}: import_rate_adjusted {} and options log - ok".format(grid_charge_cost, dp2(adjusted)))
    finally:
        my_predbat.log = saved_log
        my_predbat.plan_debug = saved_plan_debug
        my_predbat.metric_battery_grid_charge_cost = 0.0
        my_predbat.load_user_config()
        my_predbat.fetch_config_options()
        reset_inverter(my_predbat)
        reset_rates(my_predbat, 10.0, 5.0)
    return failed


def run_grid_charge_config_tests(my_predbat):
    """The setting is an expert-mode input_number defaulting to 0 that fetch_config_options reads. Returns True on failure."""
    print("**** Running battery grid charge cost config tests ****")
    failed = False
    items = [item for item in CONFIG_ITEMS if item["name"] == "metric_battery_grid_charge_cost"]
    if len(items) != 1:
        print("ERROR: expected one metric_battery_grid_charge_cost config item, found {}".format(len(items)))
        return True
    item = items[0]
    if item.get("default") != 0 or item.get("enable") != "expert_mode" or item.get("type") != "input_number" or item.get("min") != 0:
        print("ERROR: metric_battery_grid_charge_cost config item is not an expert-mode input_number with default 0 and min 0: {}".format(item))
        failed = True

    original_expert_mode = my_predbat.config_index["expert_mode"].get("value")
    original_value = my_predbat.config_index["metric_battery_grid_charge_cost"].get("value")
    try:
        my_predbat.expose_config("expert_mode", True, force_ha=True)
        my_predbat.expose_config("metric_battery_grid_charge_cost", 4.05, force_ha=True)
        my_predbat.fetch_config_options()
        if my_predbat.metric_battery_grid_charge_cost != 4.05:
            print("ERROR: metric_battery_grid_charge_cost after fetch_config_options() should be 4.05, got {}".format(my_predbat.metric_battery_grid_charge_cost))
            failed = True
    finally:
        my_predbat.expose_config("metric_battery_grid_charge_cost", original_value, force_ha=True)
        my_predbat.expose_config("expert_mode", original_expert_mode, force_ha=True)
        my_predbat.fetch_config_options()
    return failed


def run_grid_charge_window_sort_tests(my_predbat):
    """The window price sort counts the grid charge cost on charge ("c") entries only. Returns True on failure.

    Shifting every charge window by the same cost keeps the charge entries' order among themselves, but the
    sort also holds freeze charge ("cf") entries, which never import into the battery and so carry neither the
    losses, the cycle cost nor the grid charge cost. With windows at 10p and 12p the sort runs from the dearest
    level down: c12, cf12, c10, cf10 without the cost, but c16, c14, cf12, cf10 with a 4p cost - the 10p
    window's charge entry moves ahead of the 12p window's freeze entry, and the levels no longer share bands.
    """
    print("**** Running battery grid charge cost window sort tests ****")
    reset_inverter(my_predbat)
    saved = (my_predbat.calculate_best_charge, my_predbat.calculate_best_export, my_predbat.set_charge_freeze, my_predbat.carbon_enable, my_predbat.metric_self_sufficiency, my_predbat.metric_battery_cycle, my_predbat.inverter_loss, my_predbat.battery_loss)
    failed = False
    try:
        my_predbat.calculate_best_charge = True
        my_predbat.calculate_best_export = False
        my_predbat.set_charge_freeze = True
        my_predbat.carbon_enable = False
        my_predbat.metric_self_sufficiency = 0.0
        my_predbat.metric_battery_cycle = 0.0
        my_predbat.inverter_loss = 1.0
        my_predbat.battery_loss = 1.0
        windows = [
            {"start": my_predbat.minutes_now + 120, "end": my_predbat.minutes_now + 180, "average": 10.0},
            {"start": my_predbat.minutes_now + 240, "end": my_predbat.minutes_now + 300, "average": 12.0},
        ]
        cases = (
            (0.0, [("c", 1, 12.0), ("cf", 1, 12.0), ("c", 0, 10.0), ("cf", 0, 10.0)]),
            (GRID_CHARGE_COST, [("c", 1, 16.0), ("c", 0, 14.0), ("cf", 1, 12.0), ("cf", 0, 10.0)]),
        )
        for grid_charge_cost, expected in cases:
            my_predbat.metric_battery_grid_charge_cost = grid_charge_cost
            window_sort, window_links, price_set, price_links = my_predbat.sort_window_by_price_combined(windows, [])
            got = [(window_links[key]["type"], window_links[key]["id"], window_links[key]["average"]) for key in window_sort]
            if len(got) != len(expected) or any(g[0] != e[0] or g[1] != e[1] or abs(g[2] - e[2]) > 1e-9 for g, e in zip(got, expected)):
                print("ERROR: grid charge cost {}: window sort {} expected {}".format(grid_charge_cost, got, expected))
                failed = True
            else:
                print("  grid charge cost {}: window sort {} - ok".format(grid_charge_cost, got))
    finally:
        my_predbat.metric_battery_grid_charge_cost = 0.0
        my_predbat.calculate_best_charge, my_predbat.calculate_best_export, my_predbat.set_charge_freeze, my_predbat.carbon_enable, my_predbat.metric_self_sufficiency, my_predbat.metric_battery_cycle, my_predbat.inverter_loss, my_predbat.battery_loss = (
            saved
        )
    return failed


def run_grid_charge_optimiser_tests(my_predbat):
    """The optimiser drops a grid charge that only paid off without the grid charge cost. Returns True on failure.

    Mirrors the "dual" optimise levels case: house load 0.5 kW at 10p, a 6p window with a 10% inverter loss.
    Charging there costs 6 / 0.9 = 6.7p per kWh delivered, so it is taken; with a 4p grid charge cost it is
    (6 + 4) / 0.9 = 11.1p, dearer than importing for the house at 10p, so it must not be.
    """
    print("**** Running battery grid charge cost optimiser tests ****")
    failed = False
    charge_window_best = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 60, "average": 10.0}, {"start": my_predbat.minutes_now + 120, "end": my_predbat.minutes_now + 240, "average": 6}]
    this_failed, _, _, _, _ = run_optimise_levels("grid_charge_cost_zero", my_predbat, charge_window_best=charge_window_best, expect_charge_limit=[0, 100], load_amount=0.5, pv_amount=0, expect_best_price=6.0, inverter_loss=0.9, grid_charge_cost=0.0)
    failed |= this_failed
    this_failed, _, _, _, _ = run_optimise_levels(
        "grid_charge_cost_four", my_predbat, charge_window_best=charge_window_best, expect_charge_limit=[0, 0], load_amount=0.5, pv_amount=0, expect_best_price=6.0, inverter_loss=0.9, grid_charge_cost=GRID_CHARGE_COST
    )
    failed |= this_failed
    my_predbat.metric_battery_grid_charge_cost = 0.0
    return failed


def run_grid_charge_export_block_tests(my_predbat):
    """The export block (set_export_block_cheap_import, #3325) prices refilling the battery with the grid charge cost. Returns True on failure.

    loss_adjusted_import_rate() is what a kWh bought at a slot's import rate costs once stored in the battery,
    so it includes metric_battery_grid_charge_cost. A 7p night slot against 15p export pays after losses
    (8.1p adjusted vs 13.3p) and is blocked; with a 6p grid charge cost it costs 14.6p, more than the export
    earns, so the slot stays a candidate.
    """
    print("**** Running battery grid charge cost export block tests ****")
    failed = False
    cost = 6.0

    my_predbat.metric_battery_grid_charge_cost = 0.0
    setup_export_block(my_predbat, block=True)
    if _night_minutes_offered(my_predbat.high_export_rates):
        print("ERROR: export_block cost 0: the 7p night slots should be blocked - got {}".format(_describe(my_predbat.high_export_rates)))
        failed = True

    my_predbat.metric_battery_grid_charge_cost = cost
    expected = (NIGHT_RATE + cost) / my_predbat.battery_loss / my_predbat.inverter_loss + my_predbat.metric_battery_cycle
    actual = my_predbat.loss_adjusted_import_rate(NIGHT_RATE)
    if abs(actual - expected) > 1e-9:
        print("ERROR: loss_adjusted_import_rate({}) with cost {} = {}, expected {}".format(NIGHT_RATE, cost, actual, expected))
        failed = True
    setup_export_block(my_predbat, block=True)
    if not _night_minutes_offered(my_predbat.high_export_rates):
        print("ERROR: export_block cost {}: refilling at 7p + {}p does not pay, so the night slots should stay candidates - got {}".format(cost, cost, _describe(my_predbat.high_export_rates)))
        failed = True

    my_predbat.metric_battery_grid_charge_cost = 0.0
    if not failed:
        print("PASS")
    return failed


def run_battery_grid_charge_cost_tests(my_predbat):
    """Run all metric_battery_grid_charge_cost tests, with the C++ kernel too when it is available. Returns True on failure."""
    failed = False
    failed |= run_grid_charge_config_tests(my_predbat)
    failed |= run_grid_charge_simulation_tests(my_predbat, prediction_kernel=False)
    available, required_failure = kernel_available()
    if available:
        failed |= run_grid_charge_simulation_tests(my_predbat, prediction_kernel=True)
    else:
        failed |= required_failure
    failed |= run_grid_charge_battery_value_tests(my_predbat)
    failed |= run_grid_charge_battery_value_cap_tests(my_predbat)
    failed |= run_grid_charge_output_tests(my_predbat)
    failed |= run_grid_charge_window_sort_tests(my_predbat)
    failed |= run_grid_charge_optimiser_tests(my_predbat)
    failed |= run_grid_charge_export_block_tests(my_predbat)
    return failed
