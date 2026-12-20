# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init


from datetime import timedelta
from tests.test_infra import reset_rates, reset_inverter
from prediction import Prediction
from marginal import MARGINAL_EXTRA_KWH_LEVELS, MARGINAL_EXTRA_KWH_LEVEL_NAMES, MARGINAL_TIME_OFFSETS, marginal_thresholds
from utils import dp2
from web import WebInterface


def test_marginal_costs(my_predbat):
    """
    Test the marginal energy cost matrix calculation.

    Verifies that calculate_marginal_costs() produces a correctly structured 4×7 matrix
    (4 load levels: low/med/high/ev × 7 time windows: now through +12 h in 2-hour steps),
    all values are numeric, and min/max bounds are sane.
    """
    failed = False

    print("*** Running test: marginal_costs basic structure")

    my_predbat.load_user_config()
    my_predbat.fetch_config_options()
    reset_inverter(my_predbat)
    my_predbat.forecast_minutes = 24 * 60

    # Build flat pv and load step dicts (relative-minute keys, 5-min steps)
    pv_step = {}
    load_step = {}
    for minute in range(0, my_predbat.forecast_minutes + my_predbat.plan_interval_minutes, 5):
        pv_step[minute] = 0.0
        load_step[minute] = 0.2  # 0.2 kWh per 5-min step ~ 2.4 kW

    my_predbat.load_minutes_step = load_step
    my_predbat.load_minutes_step10 = load_step
    my_predbat.pv_forecast_minute_step = pv_step
    my_predbat.pv_forecast_minute10_step = pv_step

    # Simple flat import rate, no export
    reset_rates(my_predbat, 20.0, 5.0)

    # Populate base rate dicts to mirror the flat import/export rates (no IOG/saving-session distortion)
    my_predbat.rate_import_base = my_predbat.rate_import.copy()
    my_predbat.rate_export_base = my_predbat.rate_export.copy()

    # Built after the rates, as Prediction copies them - built before, the baseline costs nothing
    my_predbat.prediction = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)

    # Empty charge/export plan (no windows)
    my_predbat.charge_limit_best = []
    my_predbat.charge_window_best = []
    my_predbat.export_window_best = []
    my_predbat.export_limits_best = []
    my_predbat.end_record = 24 * 60

    # Run the marginal cost calculation (internal baseline run, no external metric needed)
    my_predbat.calculate_marginal_costs()

    # --- Validate marginal_costs_matrix structure ---
    if not hasattr(my_predbat, "marginal_costs_matrix") or not my_predbat.marginal_costs_matrix:
        print("ERROR: marginal_costs_matrix not set after calculate_marginal_costs()")
        return True

    matrix = my_predbat.marginal_costs_matrix
    expected_kwh_keys = list(MARGINAL_EXTRA_KWH_LEVELS)
    expected_time_keys = getattr(my_predbat, "marginal_time_labels", [])

    for kwh_key in expected_kwh_keys:
        if kwh_key not in matrix:
            print("ERROR: missing row key '{}' in matrix".format(kwh_key))
            failed = True
            continue
        for time_key in expected_time_keys:
            if time_key not in matrix[kwh_key]:
                print("ERROR: missing time key '{}' in matrix['{}']".format(time_key, kwh_key))
                failed = True
                continue
            val = matrix[kwh_key][time_key]
            if not isinstance(val, (int, float)):
                print("ERROR: matrix['{}']['{}'] = {} is not numeric".format(kwh_key, time_key, val))
                failed = True

    # --- Validate min/max bounds ---
    if not hasattr(my_predbat, "marginal_costs_min") or not hasattr(my_predbat, "marginal_costs_max"):
        print("ERROR: marginal_costs_min / marginal_costs_max not set")
        return True

    if my_predbat.marginal_costs_min > my_predbat.marginal_costs_max:
        print("ERROR: marginal_costs_min {} > marginal_costs_max {}".format(my_predbat.marginal_costs_min, my_predbat.marginal_costs_max))
        failed = True

    # Empty battery on a flat 20p tariff: every extra kWh is imported, so every cell is 20p
    for kwh_key in expected_kwh_keys:
        for time_key in expected_time_keys:
            val = matrix.get(kwh_key, {}).get(time_key)
            if isinstance(val, (int, float)) and abs(val - 20.0) > 0.01:
                print("ERROR: matrix['{}']['{}'] = {} but an empty battery on a flat 20p tariff should cost 20p".format(kwh_key, time_key, val))
                failed = True

    print("matrix = {}".format(matrix))
    print("min={} max={}".format(my_predbat.marginal_costs_min, my_predbat.marginal_costs_max))

    # --- Validate sensor was published ---
    sensor_key = "sensor." + my_predbat.prefix + "_marginal_energy_costs"
    if sensor_key not in my_predbat.dashboard_values:
        print("ERROR: sensor '{}' not found in dashboard_values".format(sensor_key))
        failed = True
    else:
        state = my_predbat.dashboard_values[sensor_key].get("state")
        try:
            float(state)
        except (TypeError, ValueError):
            print("ERROR: sensor state '{}' is not a valid number".format(state))
            failed = True
        attrs = my_predbat.dashboard_values[sensor_key].get("attributes", {})
        if "baseline_metric" not in attrs:
            print("ERROR: sensor missing 'baseline_metric' attribute")
            failed = True
        else:
            try:
                float(attrs["baseline_metric"])
            except (TypeError, ValueError):
                print("ERROR: baseline_metric '{}' is not numeric".format(attrs["baseline_metric"]))
                failed = True

        # --- Validate new attributes ---
        for attr in ("grid_import", "grid_export"):
            if attr not in attrs:
                print("ERROR: sensor missing '{}' attribute".format(attr))
                failed = True
            elif not isinstance(attrs[attr], dict):
                print("ERROR: sensor '{}' is not a dict".format(attr))
                failed = True
        for attr in ("grid_import_now", "grid_export_now"):
            if attr not in attrs:
                print("ERROR: sensor missing '{}' attribute".format(attr))
                failed = True
            else:
                try:
                    float(attrs[attr])
                except (TypeError, ValueError):
                    print("ERROR: sensor '{}' = '{}' is not numeric".format(attr, attrs[attr]))
                    failed = True
        for attr in ("rate_min", "rate_max"):
            if attr not in attrs:
                print("ERROR: sensor missing '{}' attribute".format(attr))
                failed = True
            else:
                try:
                    float(attrs[attr])
                except (TypeError, ValueError):
                    print("ERROR: sensor '{}' = '{}' is not numeric".format(attr, attrs[attr]))
                    failed = True
        # Assert *_base anchor values match the flat rates set in reset_rates (grid_*_now)
        for attr, expected in (("import_rate_base", float(attrs.get("grid_import_now", 20.0))), ("export_rate_base", float(attrs.get("grid_export_now", 5.0)))):
            if attr not in attrs:
                print("ERROR: sensor missing '{}' attribute".format(attr))
                failed = True
            elif attrs[attr] != expected:
                print("ERROR: sensor '{}' = {} but expected {} (should match grid anchor)".format(attr, attrs[attr], expected))
                failed = True
        for state_name in MARGINAL_EXTRA_KWH_LEVEL_NAMES:
            attr = "rate_now_{}_consumption".format(state_name)
            if attr not in attrs:
                print("ERROR: sensor missing '{}' attribute".format(attr))
                failed = True
            else:
                try:
                    float(attrs[attr])
                except (TypeError, ValueError):
                    print("ERROR: '{}' = '{}' is not numeric".format(attr, attrs[attr]))
                    failed = True

    # --- Validate binary sensors ---
    for state_name in MARGINAL_EXTRA_KWH_LEVEL_NAMES:
        for kind in ("cheap", "moderate"):
            bs_key = "binary_sensor.{}_marginal_rate_now_{}_is_{}".format(my_predbat.prefix, state_name, kind)
            if bs_key not in my_predbat.dashboard_values:
                print("ERROR: binary sensor '{}' not found".format(bs_key))
                failed = True
            else:
                bs_state = my_predbat.dashboard_values[bs_key].get("state")
                if bs_state not in ("on", "off"):
                    print("ERROR: binary sensor '{}' state '{}' is not on/off".format(bs_key, bs_state))
                    failed = True
                bs_attrs = my_predbat.dashboard_values[bs_key].get("attributes", {})
                if "cost" not in bs_attrs:
                    print("ERROR: binary sensor '{}' missing 'cost' attribute".format(bs_key))
                    failed = True
                expected_icon = "mdi:cash-check" if kind == "cheap" else "mdi:cash-clock"
                if bs_attrs.get("icon") != expected_icon:
                    print("ERROR: binary sensor '{}' icon '{}' but expected '{}'".format(bs_key, bs_attrs.get("icon"), expected_icon))
                    failed = True

    failed |= marginal_costs_battery_value(my_predbat)
    failed |= marginal_costs_forecast_hours(my_predbat)
    # --- Cheap/moderate thresholds follow the base tariff, not event-distorted rate_min (#5382) ---
    # A free session sets rate_min to 0, which used to make the cheap threshold 0 so nothing read as cheap
    print("*** Running test: marginal_costs cheap threshold during a free session")
    first_time_label = my_predbat.marginal_time_labels[0]
    my_predbat.marginal_costs_matrix = {kwh: {first_time_label: 1.0} for kwh in MARGINAL_EXTRA_KWH_LEVELS}
    my_predbat.rate_min = 0
    my_predbat.rate_max = 20.0
    my_predbat.rate_min_base = 10.0
    my_predbat.rate_max_base = 30.0
    my_predbat.publish_marginal_costs()
    for state_name in MARGINAL_EXTRA_KWH_LEVEL_NAMES:
        for kind, expected in (("cheap", "on"), ("moderate", "off")):
            bs_key = "binary_sensor.{}_marginal_rate_now_{}_is_{}".format(my_predbat.prefix, state_name, kind)
            bs_state = my_predbat.dashboard_values.get(bs_key, {}).get("state")
            if bs_state != expected:
                print("ERROR: free session: '{}' = '{}' but expected '{}' (1.0p against a 10p base floor is cheap)".format(bs_key, bs_state, expected))
                failed = True

    # A saving session spikes rate_max, which used to stretch the moderate threshold to half the reward
    print("*** Running test: marginal_costs moderate threshold during a saving session")
    my_predbat.marginal_costs_matrix = {kwh: {first_time_label: 20.0} for kwh in MARGINAL_EXTRA_KWH_LEVELS}
    my_predbat.rate_min = 10.0
    my_predbat.rate_max = 300.0
    my_predbat.publish_marginal_costs()
    for state_name in MARGINAL_EXTRA_KWH_LEVEL_NAMES:
        for kind in ("cheap", "moderate"):
            bs_key = "binary_sensor.{}_marginal_rate_now_{}_is_{}".format(my_predbat.prefix, state_name, kind)
            bs_state = my_predbat.dashboard_values.get(bs_key, {}).get("state")
            if bs_state != "off":
                print("ERROR: saving session: '{}' = '{}' but expected 'off' (20p is above the 15p moderate threshold of a 30p base peak)".format(bs_key, bs_state))
                failed = True

    failed |= marginal_costs_thresholds_non_positive_min(my_predbat)

    if not failed:
        print("*** test_marginal_costs PASSED ***")
    else:
        print("*** test_marginal_costs FAILED ***")
    return failed


def marginal_costs_thresholds_non_positive_min(my_predbat):
    """
    A cost at the minimum reads cheap when the forecast window's lowest rate is negative or 0p, and positive minima keep rate_min x 1.2 (#5826).
    """
    print("*** Running test: marginal_costs thresholds with a negative or 0p minimum")
    failed = False

    # A positive minimum keeps exactly the old thresholds, however small it is next to the range
    for rate_min, rate_max, expected_cheap, expected_moderate in (
        (10.0, 35.0, 12.0, 17.5),
        (13.0, 40.0, 15.6, 20.0),
        (7.0, 30.0, 8.4, 15.0),
        (25.0, 25.0, 30.0, 37.5),
        (20.0, 80.0, 24.0, 40.0),
        (15.0, 100.0, 18.0, 50.0),
        (3.0, 35.0, 3.6, 17.5),
        (0.5, 30.0, 0.6, 15.0),
    ):
        cheap, moderate = marginal_thresholds(rate_min, rate_max)
        if abs(cheap - expected_cheap) > 1e-9 or abs(moderate - expected_moderate) > 1e-9:
            print("ERROR: thresholds for {}..{} are {}/{} but expected the unchanged {}/{}".format(rate_min, rate_max, cheap, moderate, expected_cheap, expected_moderate))
            failed = True

    # A 0p or negative minimum: cheap is 5% of the range above it, never below 0p. rate_minmax() never lets rate_max fall below 0
    for rate_min, rate_max, expected_cheap, expected_moderate in ((0.0, 30.0, 1.5, 15.0), (-1.0, 35.0, 0.8, 17.5), (-5.0, 35.0, 0.0, 17.5), (-20.0, 35.0, 0.0, 17.5), (-20.0, 0.0, 0.0, 0.0)):
        cheap, moderate = marginal_thresholds(rate_min, rate_max)
        if abs(cheap - expected_cheap) > 1e-9 or abs(moderate - expected_moderate) > 1e-9:
            print("ERROR: thresholds for {}..{} are {}/{} but expected {}/{}".format(rate_min, rate_max, cheap, moderate, expected_cheap, expected_moderate))
            failed = True

    # Published sensors: a marginal cost at the minimum of a plunge-pricing window, or near a 0p minimum, reads cheap; one above
    # the band reads moderate
    first_time_label = my_predbat.marginal_time_labels[0]
    saved = (my_predbat.marginal_costs_matrix, my_predbat.rate_min_base, my_predbat.rate_max_base)
    for rate_min, cost, expected_cheap in ((-5.0, -5.0, "on"), (0.0, 0.3, "on"), (0.0, 2.0, "off"), (-5.0, 0.5, "off"), (-1.0, 1.0, "off")):
        my_predbat.marginal_costs_matrix = {kwh: {first_time_label: cost} for kwh in MARGINAL_EXTRA_KWH_LEVELS}
        my_predbat.rate_min_base = rate_min
        my_predbat.rate_max_base = 35.0
        my_predbat.publish_marginal_costs()
        for state_name in MARGINAL_EXTRA_KWH_LEVEL_NAMES:
            for kind, expected in (("cheap", expected_cheap), ("moderate", "off" if expected_cheap == "on" else "on")):
                bs_key = "binary_sensor.{}_marginal_rate_now_{}_is_{}".format(my_predbat.prefix, state_name, kind)
                bs_state = my_predbat.dashboard_values.get(bs_key, {}).get("state")
                if bs_state != expected:
                    print("ERROR: minimum {}p, marginal cost {}p: '{}' = '{}' but expected '{}'".format(rate_min, cost, bs_key, bs_state, expected))
                    failed = True
    my_predbat.marginal_costs_matrix, my_predbat.rate_min_base, my_predbat.rate_max_base = saved
    return failed


def marginal_costs_battery_value(my_predbat):
    """
    Extra load the battery covers is priced at the value the planner gives stored energy (#5107).

    The battery starts half full and the base load is small, so it never empties over the plan and
    every extra kWh in the now window comes out of energy that would otherwise still be stored at
    end_record. Before the fix that cost next to nothing - 2.4p for the 1 kWh cell, flagged 'cheap' -
    whereas the planner values that energy at battery_value_rate.
    """
    failed = False
    print("*** Running test: marginal_costs battery value")

    reset_inverter(my_predbat)
    my_predbat.soc_kw = 50.0
    my_predbat.forecast_minutes = 24 * 60

    pv_step = {}
    load_step = {}
    for minute in range(0, my_predbat.forecast_minutes + my_predbat.plan_interval_minutes, 5):
        pv_step[minute] = 0.0
        load_step[minute] = 0.01  # ~0.12 kW, ~3 kWh over the day

    my_predbat.load_minutes_step = load_step
    my_predbat.load_minutes_step10 = load_step
    my_predbat.pv_forecast_minute_step = pv_step
    my_predbat.pv_forecast_minute10_step = pv_step

    reset_rates(my_predbat, 20.0, 5.0)
    my_predbat.rate_import_base = my_predbat.rate_import.copy()
    my_predbat.rate_export_base = my_predbat.rate_export.copy()
    my_predbat.prediction = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)

    my_predbat.charge_limit_best = []
    my_predbat.charge_window_best = []
    my_predbat.export_window_best = []
    my_predbat.export_limits_best = []
    my_predbat.end_record = 24 * 60

    my_predbat.calculate_marginal_costs()

    value_rate = my_predbat.battery_value_rate(my_predbat.minutes_now + my_predbat.end_record)
    expected_min = value_rate * my_predbat.metric_battery_value_scaling
    now_label = my_predbat.marginal_time_labels[0]
    for kwh in MARGINAL_EXTRA_KWH_LEVELS:
        cost = my_predbat.marginal_costs_matrix[kwh][now_label]
        # Losses mean a kWh of load takes at least a kWh out of the battery, so never less than the value
        if cost < expected_min - 0.01:
            print("ERROR: battery-covered marginal cost for {} kWh is {} but stored energy is worth {} per kWh".format(kwh, cost, dp2(expected_min)))
            failed = True
        # Never dearer than importing it - catches the value being counted twice
        if cost > 20.0 + 0.01:
            print("ERROR: battery-covered marginal cost for {} kWh is {}, above the 20p import rate".format(kwh, cost))
            failed = True

    my_predbat.soc_kw = 0.0
    return failed


def marginal_costs_forecast_hours(my_predbat):
    """
    marginal_forecast_hours sets how far ahead the what-if windows reach (#6484).

    Windows start every 2 hours from now up to and including the configured hours; the default
    of 12 keeps the original 7 windows, and the value is clamped to 0..23 because a window 24 hours
    ahead would share its HH:MM matrix key with the "now" window. The MarginalCosts web chart
    must plot a forward point for every window, not just the first 7.
    """
    failed = False
    print("*** Running test: marginal_costs forecast hours")

    # A fresh instance has the default 12-hour offsets before any plan runs, so the web chart can read them through ComponentBase
    # Imported here: unit_test imports this module, so a top level import would be circular
    from unit_test import create_predbat

    fresh_predbat = create_predbat()
    if fresh_predbat.marginal_time_offsets != MARGINAL_TIME_OFFSETS:
        print("ERROR: a fresh PredBat has marginal_time_offsets {} but expected the default {}".format(fresh_predbat.marginal_time_offsets, MARGINAL_TIME_OFFSETS))
        failed = True

    reset_inverter(my_predbat)
    my_predbat.forecast_minutes = 24 * 60

    pv_step = {}
    load_step = {}
    for minute in range(0, my_predbat.forecast_minutes + my_predbat.plan_interval_minutes, 5):
        pv_step[minute] = 0.0
        load_step[minute] = 0.2

    my_predbat.load_minutes_step = load_step
    my_predbat.load_minutes_step10 = load_step
    my_predbat.pv_forecast_minute_step = pv_step
    my_predbat.pv_forecast_minute10_step = pv_step

    reset_rates(my_predbat, 20.0, 5.0)
    my_predbat.rate_import_base = my_predbat.rate_import.copy()
    my_predbat.rate_export_base = my_predbat.rate_export.copy()
    my_predbat.prediction = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)

    my_predbat.charge_limit_best = []
    my_predbat.charge_window_best = []
    my_predbat.export_window_best = []
    my_predbat.export_limits_best = []
    my_predbat.end_record = 24 * 60

    had_arg = "marginal_forecast_hours" in my_predbat.args
    saved_arg = my_predbat.args.get("marginal_forecast_hours")
    try:
        # (configured value, or None when unset; the expected offset of the last window in hours)
        for configured, last_hours in ((None, 12), (12, 12), (23, 22), (13, 12), (30, 22), (0, 0), (-4, 0)):
            if configured is None:
                my_predbat.args.pop("marginal_forecast_hours", None)
            else:
                my_predbat.args["marginal_forecast_hours"] = configured
            my_predbat.calculate_marginal_costs()

            expected_offsets = [hour * 60 for hour in range(0, last_hours + 1, 2)]
            expected_labels = [(my_predbat.now_utc + timedelta(minutes=offset)).strftime("%H:%M") for offset in expected_offsets]
            if getattr(my_predbat, "marginal_time_offsets", None) != expected_offsets:
                print("ERROR: marginal_forecast_hours {} gave offsets {} but expected {}".format(configured, getattr(my_predbat, "marginal_time_offsets", None), expected_offsets))
                failed = True
            if my_predbat.marginal_time_labels != expected_labels:
                print("ERROR: marginal_forecast_hours {} gave labels {} but expected {}".format(configured, my_predbat.marginal_time_labels, expected_labels))
                failed = True
            for kwh in MARGINAL_EXTRA_KWH_LEVELS:
                row = my_predbat.marginal_costs_matrix.get(kwh, {})
                if list(row.keys()) != expected_labels:
                    print("ERROR: marginal_forecast_hours {} matrix row {} has keys {} but expected {}".format(configured, kwh, list(row.keys()), expected_labels))
                    failed = True
                # Every window is inside the forecast, so on a flat 20p tariff with an empty battery each cell is 20p
                for label, cost in row.items():
                    if abs(cost - 20.0) > 0.01:
                        print("ERROR: marginal_forecast_hours {} matrix[{}][{}] = {} but expected 20p".format(configured, kwh, label, cost))
                        failed = True
            if list(my_predbat.marginal_grid_import.keys()) != expected_labels:
                print("ERROR: marginal_forecast_hours {} grid_import keys {} but expected {}".format(configured, list(my_predbat.marginal_grid_import.keys()), expected_labels))
                failed = True

        # run_prediction stops adding up cost at end_record, so a window whose hour of load does not end inside the
        # recorded plan would read 0p (free); those windows are dropped, but "now" is always kept for the binary sensors
        my_predbat.args["marginal_forecast_hours"] = 23
        for end_record, last_hours in ((8 * 60, 6), (7 * 60 + 30, 6), (7 * 60, 6), (6 * 60 + 59, 4), (30, 0)):
            my_predbat.end_record = end_record
            my_predbat.calculate_marginal_costs()
            expected_offsets = [hour * 60 for hour in range(0, last_hours + 1, 2)]
            if my_predbat.marginal_time_offsets != expected_offsets:
                print("ERROR: end_record {} gave offsets {} but expected {}".format(end_record, my_predbat.marginal_time_offsets, expected_offsets))
                failed = True
            for kwh in MARGINAL_EXTRA_KWH_LEVELS:
                row = my_predbat.marginal_costs_matrix.get(kwh, {})
                if len(row) != len(expected_offsets):
                    print("ERROR: end_record {} matrix row {} has {} cells but expected {}".format(end_record, kwh, len(row), len(expected_offsets)))
                    failed = True
                for label, cost in row.items():
                    if label != my_predbat.marginal_time_labels[0] and abs(cost - 20.0) > 0.01:
                        print("ERROR: end_record {} matrix[{}][{}] = {} but expected 20p".format(end_record, kwh, label, cost))
                        failed = True
        my_predbat.end_record = 24 * 60

        # The MarginalCosts chart's forward series covers every window, including those past +12 h
        my_predbat.calculate_marginal_costs()
        web = WebInterface.__new__(WebInterface)
        web.base = my_predbat
        web.log = my_predbat.log
        web.prefix = my_predbat.prefix
        web.get_history_with_now_attrs = lambda *args, **kwargs: []
        # get_chart shows "Loading..." until a plan has been published
        my_predbat.dashboard_values[my_predbat.prefix + ".soc_kw_best"] = {"attributes": {"results": {my_predbat.now_utc.isoformat(): 5.0}}}
        html = web.get_chart("MarginalCosts")
        for offset in range(0, 22 * 60 + 1, 2 * 60):
            stamp = (my_predbat.now_utc + timedelta(minutes=offset)).isoformat()
            if stamp not in html:
                print("ERROR: MarginalCosts chart has no forward point at {} (+{} minutes)".format(stamp, offset))
                failed = True
    finally:
        my_predbat.dashboard_values.pop(my_predbat.prefix + ".soc_kw_best", None)
        if had_arg:
            my_predbat.args["marginal_forecast_hours"] = saved_arg
        else:
            my_predbat.args.pop("marginal_forecast_hours", None)

    return failed
