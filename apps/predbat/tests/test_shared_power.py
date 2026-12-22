# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long

"""Regression tests for EV-first shared EV/home-battery conversion capacity."""

from unittest.mock import patch

from car_cancel import build_car_cancel_table, cancellable_slots
from const import PV_SCENARIO_NOMINAL
from prediction import Prediction
from prediction_kernel import run_prediction_kernel
from shared_power import normalise_shared_power_groups
from tests.test_infra import TestInverter, reset_inverter, reset_rates, update_rates_import
from tests.test_kernel_parity import kernel_available


def _run_shared_case(
    my_predbat,
    kernel,
    ev_kw=0.0,
    ev_start=0,
    ev_end=60,
    ev_limit=100.0,
    car_loss=1.0,
    battery_loss=1.0,
    pv_kw=0.0,
    hybrid=False,
    groups=None,
    car_rates=None,
    inverter_rates=None,
    target=100.0,
    car_energy_reported_load=True,
    forecast_minutes=60,
    site_kw=0.0,
    inverter_loss=1.0,
    house_kw=0.0,
    now_ev_kw=0.0,
    static_cache=None,
    force_charge=True,
    dispatch=False,
    held_off=False,
    battery_rate_scaling=1.0,
    configure_groups=False,
):
    """Run a short forced-charge prediction and return its result plus engine selection."""
    reset_inverter(my_predbat)
    if configure_groups:
        with patch.dict(my_predbat.args, {"num_cars": 1, "num_inverters": len(inverter_rates), "shared_power_groups": groups}):
            my_predbat.fetch_config_options()
        assert my_predbat.num_inverters == len(inverter_rates)
        assert my_predbat.shared_power_groups == groups
    reset_rates(my_predbat, 10.0, 5.0)
    my_predbat.forecast_minutes = forecast_minutes
    my_predbat.prediction_kernel_enable = kernel
    my_predbat.debug_enable = False
    my_predbat.site_import_limit = site_kw / 60.0
    my_predbat.soc_kw = 0.0
    my_predbat.soc_max = 100.0
    my_predbat.reserve = 0.0
    my_predbat.inverter_hybrid = hybrid
    my_predbat.inverter_limit = 50.0 / 60.0
    my_predbat.export_limit = 50.0 / 60.0
    my_predbat.battery_loss = battery_loss
    my_predbat.battery_loss_discharge = 1.0
    my_predbat.inverter_loss = inverter_loss
    my_predbat.battery_rate_max_scaling = battery_rate_scaling
    my_predbat.set_charge_window = force_charge
    my_predbat.set_export_window = False
    my_predbat.car_charging_from_battery = False
    my_predbat.car_energy_reported_load = car_energy_reported_load
    my_predbat.car_charging_loss = car_loss

    inverter_rates = inverter_rates or [8.8]
    if not configure_groups:
        my_predbat.num_inverters = len(inverter_rates)
    my_predbat.inverters = []
    for inverter_n, inverter_rate in enumerate(inverter_rates):
        inverter = TestInverter()
        inverter.id = inverter_n
        inverter.battery_rate_max_charge = inverter_rate / 60.0
        my_predbat.inverters.append(inverter)
    total_battery_rate = sum(inverter_rates)
    my_predbat.battery_rate_max_charge = total_battery_rate / 60.0
    my_predbat.battery_rate_max_charge_dc = total_battery_rate / 60.0
    my_predbat.charge_rate_now = total_battery_rate / 60.0

    car_rates = list(car_rates) if car_rates is not None else ([ev_kw] if ev_kw else [])
    my_predbat.num_cars = len(car_rates)
    my_predbat.car_charging_slots = [[] for car_n in range(max(len(car_rates), 1))]
    now = my_predbat.minutes_now
    for car_n, car_rate in enumerate(car_rates):
        duration = ev_end - ev_start
        if car_rate and duration > 0:
            my_predbat.car_charging_slots[car_n] = [{"start": now + ev_start, "end": now + ev_end, "kwh": car_rate * duration / 60.0, "average": 30.0 if dispatch else 10.0, "octopus": dispatch}]
    if now_ev_kw:
        my_predbat.car_charging_slots[0].insert(0, {"start": now, "end": now + 5, "kwh": now_ev_kw / 12.0})
    my_predbat.car_charging_soc = [0.0] * max(len(car_rates), 1)
    my_predbat.car_charging_limit = [ev_limit] * max(len(car_rates), 1)
    my_predbat.car_charging_limit_model = None
    my_predbat.car_charging_battery_size = [100.0] * max(len(car_rates), 1)
    my_predbat.car_charging_soc_next = [None] * max(len(car_rates), 1)
    if not configure_groups:
        my_predbat.shared_power_groups = groups or []

    pv_step = {minute: pv_kw / 12.0 for minute in range(0, my_predbat.forecast_minutes, 5)}
    load = {minute: house_kw / 12.0 for minute in range(0, my_predbat.forecast_minutes, 5)}
    car_cancel = None
    if held_off:
        slots = cancellable_slots(my_predbat.car_charging_slots, [0], {0}, {0: now + ev_end}, now)
        car_cancel = build_car_cancel_table(my_predbat, my_predbat.car_charging_slots, slots, threshold=0)
    prediction = Prediction(my_predbat, pv_step, pv_step, load, load, kernel_static_cache=static_cache, car_cancel=car_cancel)
    used_kernel = False

    def track_kernel(*args, **kwargs):
        """Record a successful native result rather than a possible fallback."""
        nonlocal used_kernel
        result = run_prediction_kernel(*args, **kwargs)
        used_kernel = result is not None
        return result

    with patch("prediction.run_prediction_kernel", side_effect=track_kernel):
        charge_windows = [{"start": now, "end": now + 60, "average": 10.0}] if force_charge else []
        result = prediction.run_prediction([target] if force_charge else [], charge_windows, [], [], PV_SCENARIO_NOMINAL, end_record=forecast_minutes)
    assert used_kernel == kernel, "Prediction used the wrong engine"
    return result, used_kernel


def _assert_close(label, actual, expected, tolerance=0.01):
    """Print one compact assertion result and return its failure count."""
    if abs(actual - expected) > tolerance:
        print("  ERROR: {}: got {:.4f}, expected {:.4f} (+/- {:.4f})".format(label, actual, expected, tolerance))
        return 1
    print("  OK: {}: {:.4f}".format(label, actual))
    return 0


def _run_optimizer_case(my_predbat, kernel, groups, site_kw=0):
    """Optimise two charge windows where EV contention makes only the later one useful."""
    saved_debug_enable = my_predbat.debug_enable
    saved_threads = my_predbat.args.get("threads")
    reset_inverter(my_predbat)
    my_predbat.forecast_minutes = 180
    my_predbat.prediction_kernel_enable = kernel
    my_predbat.site_import_limit = site_kw / 60.0
    my_predbat.num_inverters = 1
    my_predbat.inverters[0].battery_rate_max_charge = 1.0 / 60.0
    my_predbat.battery_rate_max_charge = 1.0 / 60.0
    my_predbat.battery_rate_max_charge_dc = 1.0 / 60.0
    my_predbat.battery_rate_max_discharge = 1.0 / 60.0
    my_predbat.battery_rate_max_export = 1.0 / 60.0
    my_predbat.charge_rate_now = 1.0 / 60.0
    my_predbat.discharge_rate_now = 1.0 / 60.0
    my_predbat.soc_max = 1.0
    my_predbat.soc_kw = 0.0
    my_predbat.reserve = 0.0
    my_predbat.best_soc_keep = 0.0
    my_predbat.pv_metric10_weight = 0.0
    my_predbat.pv_metric90_weight = 0.0
    my_predbat.calculate_best_charge = True
    my_predbat.calculate_best_export = False
    my_predbat.calculate_second_pass = False
    my_predbat.shared_power_groups = groups or []
    my_predbat.num_cars = 1
    my_predbat.car_charging_soc = [0.0]
    my_predbat.car_charging_limit = [100.0]
    my_predbat.car_charging_limit_model = None
    my_predbat.car_charging_battery_size = [100.0]
    my_predbat.car_charging_soc_next = [None]
    my_predbat.car_charging_loss = 1.0
    my_predbat.car_charging_from_battery = False
    my_predbat.car_energy_reported_load = True
    now = my_predbat.minutes_now
    my_predbat.car_charging_slots = [[{"start": now, "end": now + 60, "kwh": 1.0, "average": 5.0, "octopus": False}]]

    charge_windows = [
        {"start": now, "end": now + 60, "average": 5.0},
        {"start": now + 60, "end": now + 120, "average": 10.0},
    ]
    reset_rates(my_predbat, 30.0, 5.0)
    update_rates_import(my_predbat, charge_windows)
    zero = {minute: 0.0 for minute in range(0, 180, 5)}
    load = {minute: (1.0 / 12.0 if minute >= 120 else 0.0) for minute in range(0, 180, 5)}
    my_predbat.load_minutes_step = load
    my_predbat.load_minutes_step10 = load
    my_predbat.pv_forecast_minute_step = zero
    my_predbat.pv_forecast_minute10_step = zero
    my_predbat.prediction = Prediction(my_predbat, zero, zero, load, load)
    my_predbat.debug_enable = False
    my_predbat.args["threads"] = 0
    my_predbat.charge_limit_best = [0.0, 0.0]
    my_predbat.charge_window_best = charge_windows
    my_predbat.export_limits_best = []
    my_predbat.export_window_best = []
    metric, _import_battery, _import_house, _export, _soc_min, _soc, _soc_min_minute, _cycle, metric_keep, _iboost, _carbon = my_predbat.run_prediction([0.0, 0.0], charge_windows, [], [], PV_SCENARIO_NOMINAL, end_record=180)
    try:
        my_predbat.optimise_all_windows(metric, metric_keep)
        return list(my_predbat.charge_limit_best)
    finally:
        my_predbat.debug_enable = saved_debug_enable
        if saved_threads is None:
            my_predbat.args.pop("threads", None)
        else:
            my_predbat.args["threads"] = saved_threads


def run_shared_power_tests(my_predbat, kernel_already_verified=False):
    """Exercise shared capacity, physical calibration, compatibility and Python/C++ parity."""
    print("\n**** Shared EV and home-battery conversion capacity ****")
    failed = 0

    valid_groups = normalise_shared_power_groups([{"id": "grid_to_dc", "limit_kw": 10.5, "priority": "ev_first", "cars": [0], "inverters": [0]}], 1, 1)
    assert normalise_shared_power_groups(None, 1, 1) == []
    assert normalise_shared_power_groups([{"limit_kw": 10.5, "cars": [0], "inverters": [0]}], 1, 1)[0]["priority"] == "ev_first"
    invalid_values = (
        {},
        [0],
        [{"id": " ", "limit_kw": 10.5, "cars": [0], "inverters": [0]}],
        valid_groups * 2,
        [{"limit_kw": "invalid", "cars": [0], "inverters": [0]}],
        [{"limit_kw": 0, "cars": [0], "inverters": [0]}],
        [{"limit_kw": float("nan"), "cars": [0], "inverters": [0]}],
        [{"limit_kw": 10.5, "priority": "battery_first", "cars": [0], "inverters": [0]}],
        [{"limit_kw": 10.5, "cars": [1], "inverters": [0]}],
        [{"limit_kw": 10.5, "cars": [0], "inverters": [1]}],
        [{"limit_kw": 10.5, "cars": [], "inverters": [0]}],
        [{"limit_kw": 10.5, "cars": [0], "inverters": []}],
        [{"limit_kw": 10.5, "cars": [0, 0], "inverters": [0]}],
        [{"limit_kw": 10.5, "cars": [0], "inverters": [0, 0]}],
    )
    for value in invalid_values:
        try:
            normalise_shared_power_groups(value, 1, 1)
            print("  ERROR: invalid configuration was accepted: {}".format(value))
            failed += 1
        except ValueError:
            pass

    engines = [False]
    # The binary verifier has already pinned and loaded the exact library; don't reload or build one.
    available, required_failure = (True, False) if kernel_already_verified else kernel_available()
    if required_failure:
        failed += 1
    if available:
        engines.append(True)

    engine_results = {}
    combined_results = {}
    for kernel in engines:
        engine = "kernel" if kernel else "python"
        combined_failed, combined_results[kernel] = run_combined_limits_tests(my_predbat, kernel)
        failed += combined_failed

        result, used_kernel = _run_shared_case(my_predbat, kernel, ev_kw=8.0, groups=[])
        failed += _assert_close("{} compatibility: disabled".format(engine), result[5], 8.8)
        if used_kernel != kernel:
            print("  ERROR: {} compatibility case used the wrong engine".format(engine))
            failed += 1

        separate_groups = normalise_shared_power_groups([{"limit_kw": 5, "cars": [0], "inverters": [0]}, {"limit_kw": 5, "cars": [1], "inverters": [1]}], 2, 2)
        second_inverter = normalise_shared_power_groups([{"limit_kw": 1, "cars": [0], "inverters": [1]}], 1, 2)
        scenarios = (
            ("second inverter", {"ev_kw": 1.0, "inverter_rates": [2.0, 6.0], "groups": second_inverter, "configure_groups": True}, 2.0),
            ("no modelled cars retains hardware limit", {"car_rates": [], "inverter_rates": [2.0, 6.0], "groups": second_inverter}, 3.0),
            ("fewer modelled cars retain independent limits", {"car_rates": [5.0], "inverter_rates": [6.0, 6.0], "groups": separate_groups}, 5.0),
            ("no EV connected", {"ev_kw": 0.0, "car_rates": [0.0]}, 8.8),
            ("EV at capacity", {"ev_kw": 10.5}, 0.0),
            ("EV at 8 kW", {"ev_kw": 8.0}, 2.5),
            ("EV at 5 kW", {"ev_kw": 5.0}, 5.5),
            ("multiple EVs", {"car_rates": [3.0, 4.0], "groups": normalise_shared_power_groups([{"id": "two_cars", "limit_kw": 10.5, "cars": [0, 1], "inverters": [0]}], 2, 1)}, 3.5),
            ("independent groups", {"car_rates": [6.0, 1.0], "inverter_rates": [4.0, 4.0], "groups": separate_groups}, 4.0),
            ("independent groups with charge-rate scaling", {"car_rates": [6.0, 1.0], "inverter_rates": [4.0, 4.0], "groups": separate_groups, "battery_rate_scaling": 0.5}, 2.0),
            ("partial interval", {"ev_kw": 8.0, "ev_start": 2, "ev_end": 57}, 3.1667),
            ("EV completion", {"ev_kw": 10.0, "ev_limit": 0.5}, 8.4417),
            ("battery target", {"ev_kw": 5.0, "target": 1.0}, 1.0),
            ("direct DC PV", {"ev_kw": 8.0, "pv_kw": 4.0, "hybrid": True}, 6.5),
            ("direct DC PV with AC cap", {"ev_kw": 8.0, "pv_kw": 4.0, "hybrid": True, "site_kw": 9.0}, 5.0),
            ("AC solar surplus", {"ev_kw": 10.5, "pv_kw": 12.5}, 2.0),
            ("charging losses", {"ev_kw": 10.0 / 0.95, "car_loss": 0.95, "battery_loss": 0.94}, 0.47),
        )
        for name, arguments, expected_soc in scenarios:
            arguments.setdefault("groups", valid_groups)
            result, used_kernel = _run_shared_case(my_predbat, kernel, **arguments)
            failed += _assert_close("{} {}".format(engine, name), result[5], expected_soc, 0.015)
            if used_kernel != kernel:
                print("  ERROR: {} {} used the wrong engine".format(engine, name))
                failed += 1
            engine_results[(name, kernel)] = result[:11]

        multi_groups = normalise_shared_power_groups([{"id": "limited", "limit_kw": 5.0, "cars": [0], "inverters": [0]}], 1, 2)
        result, _used_kernel = _run_shared_case(my_predbat, kernel, ev_kw=4.0, groups=multi_groups, inverter_rates=[4.0, 4.0])
        failed += _assert_close("{} multiple inverters".format(engine), result[5], 5.0)
        result, _used_kernel = _run_shared_case(my_predbat, kernel, ev_kw=5.0, groups=multi_groups, inverter_rates=[4.0, 4.0], battery_rate_scaling=0.5)
        failed += _assert_close("{} ungrouped inverter with charge-rate scaling".format(engine), result[5], 2.0)

        eco, _ = _run_shared_case(my_predbat, kernel, ev_kw=10.5, pv_kw=13.5, inverter_loss=0.9, groups=valid_groups, force_charge=False)
        failed += _assert_close("{} ECO AC solar surplus after conversion loss".format(engine), eco[5], 2.7)
        failed += _assert_close("{} ECO does not buy grid energy at the shared limit".format(engine), eco[1] + eco[2], 0)

        for overrides in ({"dispatch": True}, {"held_off": True}):
            partial = {"ev_kw": 8, "ev_start": 2, "ev_end": 5, "forecast_minutes": 5, **overrides}
            original, _ = _run_shared_case(my_predbat, kernel, **partial)
            shared, _ = _run_shared_case(my_predbat, kernel, groups=valid_groups, **partial)
            if shared[:11] != original[:11]:
                print("  ERROR: {} changed main's protected dispatch accounting: {}".format(engine, overrides))
                failed += 1

        inside, _used_kernel = _run_shared_case(my_predbat, kernel, ev_kw=8.0, groups=valid_groups, car_energy_reported_load=True)
        outside, _used_kernel = _run_shared_case(my_predbat, kernel, ev_kw=8.0, groups=valid_groups, car_energy_reported_load=False)
        failed += _assert_close("{} EV import inside CT counted once".format(engine), inside[1] + inside[2], 10.5)
        failed += _assert_close("{} EV outside CT remains outside house import".format(engine), outside[1] + outside[2], 2.5)

        measured = ((10.04, 0.45), (8.42, 2.09), (7.14, 3.38), (6.08, 4.45), (5.09, 5.35), (4.30, 6.11), (3.64, 6.76), (3.09, 7.31), (2.61, 7.75), (2.24, 8.10))
        for sample_n, (ev_output, battery_output) in enumerate(measured):
            result, _used_kernel = _run_shared_case(my_predbat, kernel, ev_kw=ev_output, ev_end=5, groups=valid_groups, forecast_minutes=5)
            predicted_power = result[5] * 12.0
            failed += _assert_close("{} October sample {}".format(engine, sample_n + 1), predicted_power, battery_output, 0.2)

        optimizer_groups = normalise_shared_power_groups([{"id": "optimizer", "limit_kw": 1.0, "cars": [0], "inverters": [0]}], 1, 1)
        optimizer_limits = _run_optimizer_case(my_predbat, kernel, optimizer_groups, site_kw=10)
        if optimizer_limits[0] != 0 or optimizer_limits[1] < 0.9:
            print("  ERROR: {} optimizer did not select the achievable post-EV window: {}".format(engine, optimizer_limits))
            failed += 1
        else:
            print("  OK: {} optimizer selected the achievable post-EV window: {}".format(engine, optimizer_limits))

    if len(engines) == 2:
        if combined_results[False] != combined_results[True]:
            print("  ERROR: Python/kernel mismatch for combined AC/DC limits")
            failed += 1
        static_cache = {}
        cache_case = {"ev_kw": 8, "ev_start": 2, "ev_end": 5, "forecast_minutes": 5}
        _run_shared_case(my_predbat, True, static_cache=static_cache, **cache_case)
        cached, _ = _run_shared_case(my_predbat, True, static_cache=static_cache, groups=valid_groups, **cache_case)
        uncached, _ = _run_shared_case(my_predbat, True, groups=valid_groups, **cache_case)
        if cached[:11] != uncached[:11]:
            print("  ERROR: static cache reused the ungrouped EV slot data")
            failed += 1
        for name, _arguments, _expected_soc in scenarios:
            if engine_results[(name, False)] != engine_results[(name, True)]:
                print("  ERROR: Python/kernel mismatch for {}\n    python={}\n    kernel={}".format(name, engine_results[(name, False)], engine_results[(name, True)]))
                failed += 1

    my_predbat.prediction_kernel_enable = False
    reset_inverter(my_predbat)
    if failed:
        print("\n**** shared_power tests: FAILED ({} failures) ****".format(failed))
    else:
        print("\n**** shared_power tests: PASSED ****")
    return failed


def run_combined_limits_tests(my_predbat, kernel):
    """Check both caps, AC/DC conversion, first-slot precedence and unchanged EV delivery."""
    group = [{"id": "grid_to_dc", "limit_kw": 10.5, "priority": "ev_first", "cars": [0], "inverters": [0]}]
    cases = (
        ("unset, AC binds", {"site_kw": 10}, (0.9, 10, 100, 9)),
        ("DC binds first", {"site_kw": 20, "groups": group}, (2.5, 9 + 2.5 / 0.9, (9 + 2.5 / 0.9) * 10, 9)),
        ("AC binds first", {"site_kw": 10, "groups": group}, (0.9, 10, 100, 9)),
        ("AC binds with EV outside CT", {"site_kw": 10, "groups": group, "car_energy_reported_load": False}, (0.9, 2, 20, 1)),
        ("charging-now slot replaces plan", {"site_kw": 20, "groups": group, "ev_kw": 8, "now_ev_kw": 6, "forecast_minutes": 5}, (4.5 / 12, 12 / 12, 10, 7 / 12)),
    )
    failed = 0
    results = []
    for name, options, expected in cases:
        case = {"ev_kw": 8, "car_loss": 1.0, "inverter_loss": 0.9, "house_kw": 1.0}
        case.update(options)
        result, _ = _run_shared_case(my_predbat, kernel, **case)
        results.append(result[:11])
        total_import = result[1] + result[2]
        # Main attributes the entire step's import to the battery while force charging.
        non_battery_import = total_import - result[5] / case["inverter_loss"]
        for metric, actual, wanted in zip(("SoC", "grid import", "cost", "house and EV import"), (result[5], total_import, result[0], non_battery_import), expected):
            failed += _assert_close("{} {} {}".format("native" if kernel else "Python", name, metric), actual, wanted, 0.03)
    return failed, results
