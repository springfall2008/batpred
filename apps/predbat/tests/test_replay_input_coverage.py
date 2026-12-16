# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=line-too-long
"""Tripwire: every input the prediction copies from Predbat says how a forward log replay gets it.

The forward replay (tests/replay_forward.py) mirrors fetch piece by piece rather than running it. An input the
prediction gains is invisible to the replay until someone logs it ("Replay input:" lines, Fetch.log_replay_*) or
rebuilds it in the replay, and nothing fails when they forget: the replay just drifts from live on the systems
that use it. This test reads every base.<name> that Prediction.__init__ copies and fails on one that is not in
REPLAY_INPUTS, so a new input has to be classified - and a known gap recorded - when it is added.

Each entry is (kind, detail):

- logged: a "Replay input:" line carries it. detail names the Fetch method whose source must read self.<name>,
  or the field tuple (REPLAY_INVERTER_FIELDS / REPLAY_CAR_FIELDS) that must hold it.
- rebuilt: the replay derives it from logged inputs. detail names the replay_forward function that does.
- config: a CONFIG_ITEMS setting, or an APPS_SCHEMA one that cannot be a sensor (a sensor is read every run, so
  it changes during a log like any other input). The replay keeps the yaml's value for the whole log, so a setting
  changed during the log is not followed (a known gap shared by every config entry).
- static: set at start-up or from the inverter's fixed capabilities; detail says why it does not change.
- callable: a method of the base, not data.
- gap: changes during a log, and the replay neither logs nor rebuilds it. detail says when that matters. The test
  passes with these but prints them, so the list of known gaps lives here and stays current.

Only Prediction.__init__ is covered. The optimiser in plan.py reads more of Predbat directly; extending this to it
is the natural next step.
"""

import ast
import inspect
import os

from config import APPS_SCHEMA, CONFIG_ITEMS
from fetch import Fetch, REPLAY_CAR_FIELDS, REPLAY_INVERTER_FIELDS
import tests.replay_forward as replay_forward

REPLAY_INPUTS = {
    # Logged on the state line every run
    "soc_kw": ("logged", "log_replay_state"),
    "soc_max": ("logged", "log_replay_state"),
    "cost_today_sofar": ("logged", "log_replay_state"),
    "load_minutes_now": ("logged", "log_replay_state"),
    "import_today_now": ("logged", "log_replay_state"),
    "export_today_now": ("logged", "log_replay_state"),
    "pv_today_now": ("logged", "log_replay_state"),
    "charge_rate_now": ("logged", "log_replay_state"),
    "discharge_rate_now": ("logged", "log_replay_state"),
    "battery_temperature": ("logged", "log_replay_state"),
    "iboost_today": ("logged", "log_replay_state"),
    # Logged when they change
    "rate_import": ("logged", "log_replay_rates"),
    "rate_export": ("logged", "log_replay_rates"),
    "reserve": ("logged", "REPLAY_INVERTER_FIELDS"),
    "battery_rate_max_charge": ("logged", "REPLAY_INVERTER_FIELDS"),
    "battery_rate_max_discharge": ("logged", "REPLAY_INVERTER_FIELDS"),
    "car_charging_soc": ("logged", "REPLAY_CAR_FIELDS"),
    "car_charging_soc_next": ("logged", "REPLAY_CAR_FIELDS"),
    "car_charging_limit": ("logged", "REPLAY_CAR_FIELDS"),
    "car_charging_limit_model": ("logged", "REPLAY_CAR_FIELDS"),
    "car_charging_battery_size": ("logged", "REPLAY_CAR_FIELDS"),
    "car_charging_slots": ("logged", "REPLAY_CAR_FIELDS"),
    "car_energy_reported_load": ("logged", "REPLAY_CAR_FIELDS"),
    # Derived by the replay from logged inputs
    "minutes_now": ("rebuilt", "apply_run"),
    "midnight_utc": ("rebuilt", "roll_over_midnight"),
    "io_adjusted": ("rebuilt", "rebuild_io_rates"),
    "rate_import_tariff_max": ("rebuilt", "rescan_rate_stats"),
    # Settings
    "battery_loss": ("config", None),
    "battery_loss_discharge": ("config", None),
    "battery_rate_max_scaling": ("config", None),
    "battery_rate_max_scaling_discharge": ("config", None),
    "best_soc_keep": ("config", None),
    "best_soc_keep_weight": ("config", None),
    "best_soc_min": ("config", None),
    "calculate_export_on_pv": ("config", None),
    "car_charging_from_battery": ("config", None),
    "car_charging_loss": ("config", None),
    "carbon_enable": ("config", None),
    "charge_low_power_margin": ("config", None),
    "charge_scaling10": ("config", None),
    "debug_enable": ("config", None),
    "iboost_charging": ("config", None),
    "iboost_enable": ("config", None),
    "iboost_gas": ("config", None),
    "iboost_gas_export": ("config", None),
    "iboost_gas_scale": ("config", None),
    "iboost_max_energy": ("config", None),
    "iboost_max_power": ("config", None),
    "iboost_min_power": ("config", None),
    "iboost_min_soc": ("config", None),
    "iboost_on_export": ("config", None),
    "iboost_prevent_discharge": ("config", None),
    "iboost_rate_threshold": ("config", None),
    "iboost_rate_threshold_export": ("config", None),
    "iboost_solar": ("config", None),
    "iboost_solar_excess": ("config", None),
    "inverter_can_charge_during_export": ("config", None),
    "inverter_freeze_export_discharge_rate": ("config", None),
    "inverter_hybrid": ("config", None),
    "inverter_loss": ("config", None),
    "low_power_pv_threshold_w": ("config", None),
    "num_cars": ("config", None),
    "prediction_kernel_enable": ("config", None),
    "pv_ac_limit": ("config", None),
    "set_charge_freeze": ("config", None),
    "set_charge_low_power": ("config", None),
    "set_charge_low_power_solar_full_rate": ("config", None),
    "set_discharge_during_charge": ("config", None),
    "set_export_freeze": ("config", None),
    "set_export_freeze_only": ("config", None),
    "set_export_low_power": ("config", None),
    "set_read_only": ("config", None),
    "set_reserve_enable": ("config", None),
    # Fixed for the life of the process
    "forecast_minutes": ("static", "forecast_hours, set once at start-up"),
    "plan_interval_minutes": ("static", "read from apps.yaml at start-up"),
    "prediction_cache_enable": ("static", "always True outside tests"),
    "set_charge_window": ("static", "the inverter type's capability"),
    "set_export_window": ("static", "the inverter type's capability"),
    "inverter_support_feedin_first": ("static", "the inverter type's capability"),
    "inverter_reserve_full_only_above_80": ("static", "the inverter type's capability"),
    "all_active_keep_max": ("static", "reset to {} by fetch and never filled"),
    "log": ("callable", None),
    "time_abs_str": ("callable", None),
    "rate_grids": ("callable", None),
    # Known gaps: change during a log, neither logged nor rebuilt
    "battery_rate_min": ("gap", "summed from the inverters each run; systems whose minimum rate moves"),
    "battery_rate_max_export": ("gap", "summed from the inverters each run; systems whose export rate moves"),
    "battery_rate_max_charge_dc": ("gap", "summed from the inverters each run; hybrid DC charging"),
    "battery_temperature_prediction": ("gap", "every run where a temperature forecast is configured (PR #6243 adds a line)"),
    "io_confirmed_credit": ("gap", "Intelligent Octopus dispatches (PR #6638 rebuilds it)"),
    "rate_gas": ("gap", "gas rates that change during the log (iBoost gas comparison)"),
    "carbon_intensity": ("gap", "carbon_enable on: the grid intensity forecast moves every run"),
    "carbon_today_sofar": ("gap", "carbon_enable on: today's carbon so far"),
    "iboost_next": ("gap", "iBoost users: the next run's starting energy"),
    "iboost_plan": ("gap", "iBoost smart plans, recomputed from rates by fetch each run"),
    "export_limit": ("gap", "apps.yaml points it at a sensor whose value moves"),
    "inverter_limit": ("gap", "apps.yaml points it at a sensor whose value moves"),
    "metric_standing_charge": ("gap", "apps.yaml points it at a standing-charge sensor that changes during the log"),
    "all_active_keep": ("gap", "a weather alert starting or ending, or a manual SoC keep changing"),
}


def prediction_base_reads():
    """Return the names Prediction.__init__ reads from its base, as base.<name> or getattr(base, "<name>", ...)."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "prediction.py")
    with open(path) as handle:
        tree = ast.parse(handle.read())
    prediction_class = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Prediction")
    init = next(node for node in prediction_class.body if isinstance(node, ast.FunctionDef) and node.name == "__init__")
    names = set()
    for node in ast.walk(init):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "base":
            names.add(node.attr)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr" and node.args and isinstance(node.args[0], ast.Name) and node.args[0].id == "base" and isinstance(node.args[1], ast.Constant):
            names.add(node.args[1].value)
    return names


def fixed_settings():
    """Return the setting names whose value cannot come from a sensor: every CONFIG_ITEMS name, and the APPS_SCHEMA
    names whose type has no sensor in it."""
    names = {item["name"] for item in CONFIG_ITEMS}
    names |= {name for name, schema in APPS_SCHEMA.items() if "sensor" not in str(schema.get("type", ""))}
    return names


def check_entry(name, kind, detail, settings):
    """Return a list of reasons the entry for name does not hold, empty when it does."""
    if kind == "logged":
        if detail == "REPLAY_INVERTER_FIELDS":
            return [] if name in REPLAY_INVERTER_FIELDS else ["{} is not in REPLAY_INVERTER_FIELDS".format(name)]
        if detail == "REPLAY_CAR_FIELDS":
            return [] if name in REPLAY_CAR_FIELDS else ["{} is not in REPLAY_CAR_FIELDS".format(name)]
        method = getattr(Fetch, detail, None)
        if method is None:
            return ["{}: Fetch has no method {}".format(name, detail)]
        if "self.{}".format(name) not in inspect.getsource(method):
            return ["{}: Fetch.{} does not read self.{}".format(name, detail, name)]
        return []
    if kind == "rebuilt":
        return [] if callable(getattr(replay_forward, detail, None)) else ["{}: replay_forward has no function {}".format(name, detail)]
    if kind == "config":
        return [] if name in settings else ["{} is not a setting, or apps.yaml can point it at a sensor".format(name)]
    if kind in ("static", "gap"):
        return [] if detail else ["{}: a {} entry must say why".format(name, kind)]
    if kind == "callable":
        return []
    return ["{}: unknown kind {}".format(name, kind)]


def coverage_problems(reads, table):
    """Return every way the table fails to describe reads: unclassified reads, stale entries and entries that do not hold."""
    settings = fixed_settings()
    problems = []
    for name in sorted(reads - set(table)):
        problems.append("{} is read by Prediction.__init__ but not classified in REPLAY_INPUTS: log it for the replay, rebuild it there, or record it as a gap".format(name))
    for name in sorted(set(table) - reads):
        problems.append("{} is in REPLAY_INPUTS but Prediction.__init__ no longer reads it: remove the entry".format(name))
    for name in sorted(reads & set(table)):
        kind, detail = table[name]
        problems.extend(check_entry(name, kind, detail, settings))
    return problems


def test_every_input_classified():
    """Every base.<name> the prediction reads has a REPLAY_INPUTS entry that holds, and no entry is stale."""
    reads = prediction_base_reads()
    if len(reads) < 50:
        print("ERROR: found only {} base reads in Prediction.__init__, the scan is broken".format(len(reads)))
        return 1
    problems = coverage_problems(reads, REPLAY_INPUTS)
    for problem in problems:
        print("ERROR: " + problem)
    gaps = sorted(name for name, (kind, _) in REPLAY_INPUTS.items() if kind == "gap")
    print("Replay input coverage: {} prediction inputs, {} known gaps: {}".format(len(reads), len(gaps), ", ".join(gaps)))
    return 1 if problems else 0


def test_tripwire_fires():
    """The checks catch what they are for: a new read, a stale entry, and entries that no longer hold."""
    failed = 0
    reads = {"soc_kw", "battery_loss", "brand_new_input"}
    table = {
        "soc_kw": ("logged", "log_replay_state"),
        "battery_loss": ("config", None),
        "old_input": ("gap", "gone"),
    }
    problems = coverage_problems(reads, table)
    if not any(problem.startswith("brand_new_input is read") for problem in problems):
        print("ERROR: an unclassified read was not reported: {}".format(problems))
        failed = 1
    if not any(problem.startswith("old_input is in REPLAY_INPUTS") for problem in problems):
        print("ERROR: a stale entry was not reported: {}".format(problems))
        failed = 1
    settings = fixed_settings()
    wrong = {
        "soc_kw": ("logged", "log_replay_rates"),
        "reserve": ("logged", "REPLAY_CAR_FIELDS"),
        "io_adjusted": ("rebuilt", "no_such_function"),
        "soc_max": ("config", None),
        "metric_standing_charge": ("config", None),
        "iboost_next": ("gap", ""),
        "rate_gas": ("guessed", None),
    }
    for name, (kind, detail) in wrong.items():
        if not check_entry(name, kind, detail, settings):
            print("ERROR: the wrong entry {} {} {} was accepted".format(name, kind, detail))
            failed = 1
    return failed


def run_replay_input_coverage_tests(my_predbat):
    """Run the replay input coverage tripwire. my_predbat is unused: the checks read source, not a live instance."""
    print("**** Running replay input coverage tests ****")
    failed = 0
    failed += test_every_input_classified()
    failed += test_tripwire_fires()
    return failed
