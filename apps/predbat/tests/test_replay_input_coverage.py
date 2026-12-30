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
  or the field tuple (REPLAY_INVERTER_FIELDS / REPLAY_CAR_FIELDS / REPLAY_SCALAR_FIELDS) that must hold it. A
  second check logs a distinctive value for each, parses the log and applies the run as the replay does, and
  fails unless the replay ends up holding that value - logging an input is no use if the replay never reads it.
  A new single value is closed as a gap by adding it to REPLAY_SCALAR_FIELDS.
- rebuilt: the replay derives it from logged inputs. detail names the replay_forward function that does.
- config: a CONFIG_ITEMS setting. The replay keeps the yaml's value for the whole log, so a setting changed during
  the log is not followed (a known gap shared by every config entry).
- static: set at start-up or from the inverter's fixed capabilities; detail says why it does not change, or why a
  change does not move the plan. An apps.yaml value that fetch_config_options re-reads each cycle is not static:
  get_arg resolves any entity id, so one pointed at a sensor changes during a log. It goes on the scalars line,
  unless following it would also need something the replay does not redo (forecast_minutes also resizes the
  fetched forecasts), in which case it is a gap.
- callable: a method of the base, not data.
- gap: changes during a log, and the replay neither logs nor rebuilds it. detail says when that matters. The test
  passes with these but prints them, so the list of known gaps lives here and stays current.

Only Prediction.__init__ is covered. The optimiser in plan.py reads more of Predbat directly; extending this to it
is the natural next step.
"""

import ast
import inspect
import os
import re
import tempfile

from config import CONFIG_ITEMS
from fetch import Fetch, REPLAY_CAR_FIELDS, REPLAY_INVERTER_FIELDS, REPLAY_SCALAR_FIELDS
from plan import Plan
import tests.replay_forward as replay_forward
from tests.replay_forward import apply_run, parse_log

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
    "battery_rate_min": ("logged", "REPLAY_SCALAR_FIELDS"),
    "battery_rate_max_export": ("logged", "REPLAY_SCALAR_FIELDS"),
    "battery_rate_max_charge_dc": ("logged", "REPLAY_SCALAR_FIELDS"),
    "export_limit": ("logged", "REPLAY_SCALAR_FIELDS"),
    "inverter_limit": ("logged", "REPLAY_SCALAR_FIELDS"),
    "metric_standing_charge": ("logged", "REPLAY_SCALAR_FIELDS"),
    "pv_ac_limit": ("logged", "REPLAY_SCALAR_FIELDS"),
    "inverter_freeze_export_discharge_rate": ("logged", "REPLAY_SCALAR_FIELDS"),
    "inverter_can_charge_during_export": ("logged", "REPLAY_SCALAR_FIELDS"),
    "site_import_limit": ("logged", "REPLAY_SCALAR_FIELDS"),
    "iboost_next": ("logged", "log_replay_state"),
    "carbon_today_sofar": ("logged", "log_replay_state"),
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
    "inverter_hybrid": ("config", None),
    "inverter_loss": ("config", None),
    "low_power_pv_threshold_w": ("config", None),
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
    "plan_interval_minutes": ("static", "read from apps.yaml at start-up"),
    "prediction_cache_enable": ("static", "always True outside tests"),
    "inverter_support_feedin_first": ("static", "the inverter type's capability"),
    "inverter_reserve_full_only_above_80": ("static", "the inverter type's capability"),
    "num_cars": ("static", "a count of cars, re-read each cycle but fixed in practice; the per-car lists are sized from it"),
    "prediction_kernel_enable": ("static", "the kernel and the Python model give the same plan (parity tests), so switching does not move it"),
    "log": ("callable", None),
    "time_abs_str": ("callable", None),
    "rate_grids": ("callable", None),
    "export_charge_slot_minutes": ("callable", None),
    # Known gaps: change during a log, neither logged nor rebuilt
    "forecast_minutes": ("gap", "forecast_hours changed during the log (an API override, or a sensor it points at): re-read each cycle, and it also resizes the fetched forecasts through forecast_days"),
    "battery_temperature_prediction": ("gap", "every run where a temperature forecast is configured (PR #6243 adds a line)"),
    "io_confirmed_credit": ("gap", "Intelligent Octopus dispatches (PR #6638 rebuilds it)"),
    "rate_gas": ("gap", "gas rates that change during the log (iBoost gas comparison)"),
    "carbon_intensity": ("gap", "carbon_enable on: the grid intensity forecast moves every run"),
    "iboost_plan": ("gap", "iBoost smart plans, recomputed from rates by fetch each run"),
    "all_active_keep": ("gap", "a weather alert starting or ending, or a manual SoC keep changing"),
    "all_active_keep_max": ("gap", "a manual SoC max ceiling set or cleared during the log"),
    "set_charge_window": ("gap", "the Predbat mode select switched during the log"),
    "set_export_window": ("gap", "the Predbat mode select switched during the log"),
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
    """Return the setting names the replay may keep from the yaml: every CONFIG_ITEMS name. APPS_SCHEMA items are left
    out because get_arg resolves any entity id, so any of them can follow a sensor."""
    return {item["name"] for item in CONFIG_ITEMS}


def check_entry(name, kind, detail, settings):
    """Return a list of reasons the entry for name does not hold, empty when it does."""
    if kind == "logged":
        if detail == "REPLAY_INVERTER_FIELDS":
            return [] if name in REPLAY_INVERTER_FIELDS else ["{} is not in REPLAY_INVERTER_FIELDS".format(name)]
        if detail == "REPLAY_CAR_FIELDS":
            return [] if name in REPLAY_CAR_FIELDS else ["{} is not in REPLAY_CAR_FIELDS".format(name)]
        if detail == "REPLAY_SCALAR_FIELDS":
            return [] if name in REPLAY_SCALAR_FIELDS else ["{} is not in REPLAY_SCALAR_FIELDS".format(name)]
        method = getattr(Fetch, detail, None)
        if method is None:
            return ["{}: Fetch has no method {}".format(name, detail)]
        if not re.search(r"self\.{}\b".format(re.escape(name)), inspect.getsource(method)):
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
        "midnight": ("logged", "log_replay_changed"),
        "rate_gas": ("guessed", None),
    }
    for name, (kind, detail) in wrong.items():
        if not check_entry(name, kind, detail, settings):
            print("ERROR: the wrong entry {} {} {} was accepted".format(name, kind, detail))
            failed = 1
    return failed


# The logged inputs the round trip below cannot carry with a plain distinctive value, and the test that covers them
ROUND_TRIP_ELSEWHERE = {
    "rate_import": "replay_forward test_replay_state_and_rates (rates are logged as change points from now)",
    "rate_export": "replay_forward test_replay_state_and_rates (rates are logged as change points from now)",
}
# Every "Replay input:" line a logged entry can be carried by, in the order the main loop writes them
ROUND_TRIP_LOGGERS = ("log_replay_state", "log_replay_inverter", "log_replay_cars", "log_replay_scalars")
RUN_HEADER = "2026-10-04 11:55:00.000000: --------------- PredBat - update at 2026-10-04 11:55:00+01:00 with clock skew 0 minutes, minutes now 715\n"
RUN_SOC = "2026-10-04 11:55:01.000000: Inverter 0 SoC: 15.50kWh 86%, current charge rate 9200W, current discharge rate 9660W, current battery power 0W\n"


def round_trip_misses(my_predbat, names):
    """Give each name a distinctive value, log it, parse the log and apply the run as the replay does.

    Returns {name: what the replay holds} for every name whose value did not come back. The values are whole numbers so
    an input the replay rounds to an int (battery_temperature) still compares equal; a per-car input gets one per car.
    """
    # The cars line is written only when there is a car
    num_cars = max(my_predbat.num_cars, 1)
    my_predbat.num_cars = num_cars
    wanted = {}
    for index, name in enumerate(sorted(names)):
        value = 1000.0 + index
        wanted[name] = [value] * num_cars if name in REPLAY_CAR_FIELDS else value
    before = {name: getattr(my_predbat, name, None) for name in wanted}
    for name, value in wanted.items():
        setattr(my_predbat, name, value)
    for attribute in ("replay_inverter_text", "replay_cars_text", "replay_scalars_text"):
        setattr(my_predbat, attribute, None)
    lines = []
    previous_log = my_predbat.__dict__.get("log")
    my_predbat.log = lambda message, *args, **kwargs: lines.append(str(message))
    try:
        for logger in ROUND_TRIP_LOGGERS:
            getattr(my_predbat, logger)()
    finally:
        if previous_log is None:
            del my_predbat.log
        else:
            my_predbat.log = previous_log
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "predbat.log")
        with open(path, "w") as handle:
            handle.write(RUN_HEADER + RUN_SOC + "".join("2026-10-04 11:55:01.500000: {}\n".format(line) for line in lines))
        runs = parse_log(path)
    if len(runs) != 1:
        return {"(parse_log)": "expected one run, got {}: {}".format(len(runs), lines)}
    run = runs[0]
    # Start the replay from different values, so a value it never applies shows up
    for name, value in before.items():
        setattr(my_predbat, name, value)
    my_predbat.replay_inverter_logged = True
    apply_run(my_predbat, {"today": None, "force": None, "time": run["time"]}, run)
    return {name: getattr(my_predbat, name, None) for name, value in wanted.items() if getattr(my_predbat, name, None) != value}


def test_logged_inputs_reach_the_replay(my_predbat):
    """Every logged entry's value survives log, parse_log and apply_run: the replay really picks it up."""
    names = [name for name, (kind, _) in REPLAY_INPUTS.items() if kind == "logged" and name not in ROUND_TRIP_ELSEWHERE]
    misses = round_trip_misses(my_predbat, names)
    for name, held in sorted(misses.items()):
        print("ERROR: {} is logged for the replay but the replay does not apply it (holds {!r}): apply it in replay_forward.apply_run".format(name, held))
    return 1 if misses else 0


def test_scalars_held_between_lines():
    """A scalars line on a dropped run reaches the next kept run, and runs after it keep those values without a line."""
    second = RUN_HEADER.replace("11:55", "12:00").replace("715", "720")
    lines = [
        RUN_HEADER,
        "2026-10-04 11:55:00.500000: Replay input: scalars changed {'export_limit': 3.5}\n",
        RUN_HEADER.replace("11:55:00.000000", "11:55:02.000000"),
        RUN_SOC,
        second,
        RUN_SOC.replace("11:55", "12:00"),
    ]
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "predbat.log")
        with open(path, "w") as handle:
            handle.write("".join(lines))
        runs = parse_log(path)
    held = [run.get("scalars") for run in runs]
    if held != [{"export_limit": 3.5}, {"export_limit": 3.5}]:
        print("ERROR: a scalars line was not carried to the runs after it: {}".format(held))
        return 1
    return 0


# The Fetch helpers every logger goes through, not loggers the main loop calls itself
REPLAY_LOGGER_HELPERS = ("log_replay_changed", "log_replay_fields")
# The loggers plan_once calls every cycle, just before it plans
PLAN_ONCE_LOGGERS = ("log_replay_state", "log_replay_inverter", "log_replay_scalars")


# Files in apps/predbat that are test harness or offline tools, not the live system
NOT_LIVE_FILES = ("unit_test.py", "mock_base.py")


class ReplayLoggerCalls(ast.NodeVisitor):
    """Collect self.log_replay_* and self.base.log_replay_* calls, skipping the loggers' own bodies, nested defs included."""

    def __init__(self, filename):
        """Start an empty collection for filename."""
        self.filename = filename
        self.function = None
        self.calls = {}

    def visit_function(self, node):
        """Skip a logger's whole body; record calls in any other function under its own name."""
        if node.name.startswith("log_replay_"):
            return
        outer, self.function = self.function, node.name
        self.generic_visit(node)
        self.function = outer

    visit_FunctionDef = visit_function
    visit_AsyncFunctionDef = visit_function

    def visit_Call(self, node):
        """Record a call to a replay logger on self or self.base."""
        func = node.func
        if self.function and isinstance(func, ast.Attribute) and func.attr.startswith("log_replay_"):
            receiver = func.value
            if (isinstance(receiver, ast.Name) and receiver.id == "self") or (isinstance(receiver, ast.Attribute) and receiver.attr == "base"):
                self.calls.setdefault(func.attr, []).append("{}:{}".format(self.filename, self.function))
        self.generic_visit(node)


def live_replay_logger_calls():
    """Return {logger name: [file:function that calls it]} for every replay logger call in Predbat's own source.

    This finds that a call exists, not that the main loop reaches it: most sit behind a save or publish flag, and
    plan_once is the one path pinned below.
    """
    folder = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    calls = {}
    for filename in sorted(os.listdir(folder)):
        if not filename.endswith(".py") or filename in NOT_LIVE_FILES:
            continue
        with open(os.path.join(folder, filename), encoding="utf-8") as handle:
            visitor = ReplayLoggerCalls(filename)
            visitor.visit(ast.parse(handle.read()))
        for name, callers in visitor.calls.items():
            calls.setdefault(name, []).extend(callers)
    return calls


def test_loggers_are_called():
    """Every replay logger has a caller in Predbat's own code, plan_once calls the every-cycle ones, and
    calculate_plan still writes the load divergence line it logs inline.

    The other tests call the loggers directly, so without this a logger whose call was removed from the main loop
    would still pass them while the live log silently stopped carrying its line.
    """
    failed = 0
    calls = live_replay_logger_calls()
    loggers = [name for name in dir(Fetch) if name.startswith("log_replay_") and name not in REPLAY_LOGGER_HELPERS]
    for name in loggers:
        if not calls.get(name):
            print("ERROR: Fetch.{} is never called from Predbat's own code, so the live log never carries its line".format(name))
            failed = 1
    for name in PLAN_ONCE_LOGGERS:
        if "predbat.py:plan_once" not in calls.get(name, []):
            print("ERROR: PredBat.plan_once no longer calls self.{}(), so its line is not written every cycle".format(name))
            failed = 1
    if "Replay input: load divergence" not in inspect.getsource(Plan.calculate_plan):
        print("ERROR: Plan.calculate_plan no longer logs the 'Replay input: load divergence' line the replay reads")
        failed = 1
    return failed


def run_replay_input_coverage_tests(my_predbat):
    """Run the replay input coverage tripwire and the logged-inputs round trip."""
    print("**** Running replay input coverage tests ****")
    failed = 0
    failed += test_every_input_classified()
    failed += test_tripwire_fires()
    failed += test_logged_inputs_reach_the_replay(my_predbat)
    failed += test_scalars_held_between_lines()
    failed += test_loggers_are_called()
    return failed
