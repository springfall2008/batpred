# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""Replay a Predbat log forwards from a debug yaml.

A debug yaml is a single snapshot. A bug report usually also carries the log from the following hours, which
records what the battery, PV and load actually did and what each re-plan produced. This module restores the
yaml, then steps through the log one Predbat run at a time: it sets the clock, SoC, history and the inverter's
export window from the log, re-plans on the runs where the real Predbat did, and compares the export windows
it gets with the ones the log shows.

The comparison is the point. Where the replay reproduces the logged windows it can be trusted for what-if
changes; where it does not, the first run that diverges says what the log carries that the yaml did not.

Inputs taken from the log rather than recomputed: SoC, the cumulative load/PV/import/export counters, the
in-day load adjustment, the load divergence, the cost so far today and the inverter's programmed export window. The PV forecast is
the one in the yaml - the log records only its total.

Newer Predbat versions also write "Replay input:" lines carrying what the human-readable lines round or leave out:
the load and PV forecasts, the plan's starting state at full precision, and the rates and car state whenever
they change. Where a
run has them they take precedence.

The replay carries on across midnight (roll_over_midnight), so a late-evening yaml replays the whole next day.
"""

import array
import ast
import json
import math
import os
import re
from datetime import date, datetime, timedelta

import pytz

from const import PREDICT_STEP, EXPORT_MODE_TARGET
from utils import MinuteArray, pack_export_limit, calc_percent_limit
from prediction import Prediction
from tests.test_single_debug import load_debug_dump, rebuild_load_pv_models, rescan_rate_windows, apply_overrides, rebuild_battery_value_rates

# The PV a closed-loop replay can feed the battery: what the log recorded, or the yaml's own forecast for one case
PV_OUTCOMES = ("actual", "pv10", "pv50", "pv90")

RUN_RE = re.compile(r"PredBat - update at (\S+ \S+) with clock skew .*minutes now (\d+)")
# Inverter 0's SoC, power and percentage. Older versions wrote "SOC: 1.9kW 20% ... Current power -1134.0W"
SOC_RE = re.compile(r"Inverter 0 S[Oo][Cc]: ([\d.]+)kWh? (\d+)%.*?(?i:current) (?:battery )?power (-?[\d.]+)W")
# Every inverter's own SoC line, to total a system with several when the log has no totals line
SOC_EACH_RE = re.compile(r"Inverter (\d+) S[Oo][Cc]: ([\d.]+)kWh? (\d+)%")
# Older versions also logged the total across all inverters, which is what the plan starts from with more than one
SOC_TOTAL_RE = re.compile(r"Found \d+ inverters totals: .*?soc_max ([\d.]+) soc ([\d.]+)")
# Older versions: "load 5.04 kWh import 14.07 kWh export 0.0 kWh pv 0.0 kWh"
TODAY_RE = re.compile(r"Current data so far today: load ([\d.]+) ?kWh,? import ([\d.]+) ?kWh,? export ([\d.]+) ?kWh,? (?:PV|pv) ([\d.]+) ?kWh")
INDAY_RE = re.compile(r"in-day adjustment ([\d.]+)%")
DIVERGENCE_RE = re.compile(r"Load divergence over .* divergence ([\d.]+)%")
# The divergence fraction exactly as get_load_divergence() returns it, which the rounded percentage above can miss
DIVERGENCE_EXACT_RE = re.compile(r"Replay input: load divergence ([\d.e+-]+|None)$")
FILTERED_RE = re.compile(r"Export windows filtered (\[.*\])")
# Logged on every re-plan in every version, including those that do not log the export windows filtered
REPLAN_RE = re.compile(r"Filtered charge windows \[")
NEXT_LIMIT_RE = re.compile(r"Next export window will be: .* at reserve \((\d+), (\w+), ([\d.]+)\)")
VERSION_RE = re.compile(r"version (\S+) currently running")
# Lines written by Predbat versions that log the inputs a replay cannot otherwise recover
LOAD_INPUT_RE = re.compile(r"Replay input: load forecast, 5-minute Wh from (\d\d):(\d\d) \[([^\]]*)\]")
# The cumulative load forecast at each 5-minute step the plan builds and the minute after, exactly as the plan reads it
LOAD_EXACT_RE = re.compile(r"Replay input: load forecast, cumulative kWh at each 5-minute step and the minute after from (\d\d):(\d\d) (\[.*\])$")
# The same forecast in whole tenths of a Wh: the cumulative value at the first step, then "Wh in the step/Wh in its first minute"
LOAD_COMPACT_RE = re.compile(r"Replay input: load from (\d\d):(\d\d) base (-?[\d.]+) Wh, Wh/5min \[(.*)\]$")
PV_INPUT_RE = re.compile(r"Replay input: PV forecast changed, 30-minute kWh from (\d\d):(\d\d) p50 \[([^\]]*)\] p10 \[([^\]]*)\] p90 \[([^\]]*)\]")
# The plan's starting state, each value written so it reads back as the same float (or None)
STATE_INPUT_RE = re.compile(r"Replay input: state (.*)$")
# The rates from now, as change points, logged only when they change
RATES_INPUT_RE = re.compile(r"Replay input: rates changed, from (\d\d):(\d\d) (.*)$")
DISPATCH_INPUT_RE = re.compile(r"Replay input: dispatch minutes changed, from (\d\d):(\d\d) (\[.*\])$")
SESSIONS_INPUT_RE = re.compile(r"Replay input: rate sessions changed, from (\d\d):(\d\d) (.*)$")
SESSIONS_SERIES_RE = re.compile(r"(import|export) (\[\]|\[\[.*?\]\]) (-?\d+)")
RATES_SERIES_RE = re.compile(r"(\w+) (\[\]|\[\[.*?\]\]) (\d+)")
# Rate series in the rates line and the instance attributes they replace
RATES_ATTRIBUTES = {"import": "rate_import", "export": "rate_export", "import_base": "rate_import_base", "export_base": "rate_export_base"}
# The PV forecast per minute from now to the end of the plan, exactly, as runs of [kWh per minute, minutes]
PV_EXACT_RE = re.compile(r"Replay input: PV forecast changed, per-minute kWh runs from (\d\d):(\d\d) p50 (\[.*?\]\]) p10 (\[.*?\]\]) p90 (\[.*?\]\])$")
# The inverter's programmed state, logged only when it changes, as a dict that reads back with ast.literal_eval
INVERTER_INPUT_RE = re.compile(r"Replay input: inverter changed (\{.*\})$")
# The car state the plan reads, logged only when it changes, as a dict that reads back with ast.literal_eval
CARS_INPUT_RE = re.compile(r"Replay input: cars changed (\{.*\})$")
# Human-readable lines older logs carry instead (since v5.1 and v7.0): each car's planned slots, and the planned and
# charging-now flags. Read only where a run has no exact cars line.
CAR_PLAN_RE = re.compile(r"Car (\d+) charging plan is: (\[.*\])$")
CAR_FLAGS_RE = re.compile(r"Cars \d+ charging from battery \w+ planned (\[[^\]]*\]), charging_now (\[[^\]]*\])")
# The Intelligent dispatch list as the API returned it, logged on a change (since v8.27.27)
OCTOPUS_SLOTS_RE = re.compile(r"Octopus slots changed from (\[.*\])$")
COST_RE = re.compile(r"Today's energy total net .*?, cost (-?[\d.]+)")
IN_FORCE_RE = re.compile(r"Best export window (\[.*\])")
# Logged just before it, as percent limits: the charge windows in force
IN_FORCE_CHARGE_RE = re.compile(r"Best charge window (\[.*\])")
# Logged for every recompute, whatever triggered it (a sensor change too), despite its wording
# A run that throws its plan away - found invalid, or the forced fresh plan at the start of each day - prints the
# re-plan's starting window list (every window at 100%, not yet planned) where the plan in force would be
RECOMPUTE_RE = re.compile(r"Will recompute the plan as it is invalid|Force recompute due to start of day")
# Logged by calculate_plan only when the plan really is invalid, so the new plan is adopted without comparing it to the old
INVALID_RE = re.compile(r"Recompute, previous plan is invalid")
FORCE_RE = re.compile(r"Inverter 0 Adjust force export to (True|False), change times from \S+ - \S+ to (\d+):(\d+):\d+ - (\d+):(\d+):\d+")
WINDOW_RE = re.compile(r"(\d\d-\d\d) (\d\d):(\d\d):\d\d - (\d\d-\d\d) (\d\d):(\d\d):\d\d @ ([\d.]+)\S+ ([\d.]+)%")
# The four day counters in the order the log prints them, and the history arrays that mirror them
COUNTER_ARRAYS = ("load_minutes", "import_today", "export_today", "pv_today")
# Other backwards cumulative histories read alongside the load history (the load filter subtracts car,
# iBoost and load_exclude_energy energy from it). The log has no per-run figure for these, so they age with
# nothing added - right while the car is not charging and iBoost and the excluded loads are idle, which is the
# case the replay supports so far.
AGED_ARRAYS = ("car_charging_energy", "iboost_energy_today", "load_exclude_energy")
# The midnight run goes on to plan every tariff in the comparison list, logging a full plan for each; none of
# that is the live plan, so a run stops collecting once it starts
COMPARE_RE = re.compile(r"Starting comparison of tariffs")
# State held as minutes from today's midnight. Fetch rebuilds it every run against the current midnight, so when
# the replay crosses midnight it moves back a day. plan_last_updated_minutes is deliberately left alone: once it
# is later than minutes_now, calculate_plan forces the start-of-day re-plan exactly as the live system does.
DAY_KEYED_DICTS = (
    "rate_import",
    "rate_export",
    "rate_gas",
    "rate_import_base",
    "rate_export_base",
    "rate_import_no_io",
    "rate_import_replicated",
    "rate_export_replicated",
    "rate_gas_replicated",
    "rate_min_forward",
    "rate_export_max_forward",
    "rate_import_pre_saving",
    "rate_export_pre_saving",
    "io_adjusted",
    "future_energy_rates_import",
    "future_energy_rates_export",
    "manual_import_rates",
    "manual_export_rates",
    "pv_forecast_minute",
    "pv_forecast_minute10",
    "pv_forecast_minute90",
    "pv_light_dark",
    "load_scaling_dynamic",
    "dynamic_load_baseline",
    "carbon_intensity",
    "alert_active_keep",
    "manual_soc_keep",
    "manual_soc_max_keep",
    "all_active_keep",
    "all_active_keep_max",
)
DAY_WINDOW_LISTS = ("charge_window", "export_window", "charge_window_best", "export_window_best", "low_rates", "high_export_rates", "iboost_plan")
DAY_MINUTE_LISTS = ("manual_charge_times", "manual_export_times", "manual_freeze_charge_times", "manual_freeze_export_times", "manual_demand_times", "manual_all_times")
WINDOW_MINUTE_KEYS = ("start", "end", "start_orig", "end_orig")


def day_offset(date_text, day):
    """Days from day to date_text, both dd-mm (the plan text carries no year)."""
    if not day:
        return 0
    delta = (date(2000, int(date_text[3:5]), int(date_text[:2])) - date(2000, int(day[3:5]), int(day[:2]))).days
    # A plan seen on 31 Dec reaches into January
    if delta < -180:
        delta += 366
    return delta


def parse_windows(text, day=None):
    """Parse a window_as_text string into (start minute, end minute, rate, percent) tuples.

    Minutes are counted from midnight of day (dd-mm, the date of the run that logged or made the plan), so a
    window tomorrow starts at 1440 or later and can never be mistaken for one today.
    """
    windows = []
    for m in WINDOW_RE.findall(text):
        start = day_offset(m[0], day) * 1440 + int(m[1]) * 60 + int(m[2])
        end = day_offset(m[3], day) * 1440 + int(m[4]) * 60 + int(m[5])
        windows.append((start, end, float(m[6]), float(m[7])))
    return windows


def minute_label(minute):
    """Format a minute from midnight as HH:MM, marking later days with +Nd."""
    days, rest = divmod(minute, 1440)
    return "{:02d}:{:02d}{}".format(rest // 60, rest % 60, "+{}d".format(days) if days else "")


def parse_log(path):
    """Split a Predbat log into runs, one per "PredBat - update" line, keeping what the replay needs.

    Several runs can share a minutes_now (a scheduled run plus one triggered by a sensor change), so a run
    is keyed by its position in the log, not by its time. A run that never logged a SoC is dropped.
    """
    runs = []
    run = None
    with open(path, "r", errors="replace") as handle:
        for line in handle:
            marker = RUN_RE.search(line)
            if marker:
                run = {"time": marker.group(1), "minutes_now": int(marker.group(2)), "filtered": None, "force": None, "in_force": None, "in_force_charge": None}
                runs.append(run)
                continue
            if run is None or run.get("comparing"):
                continue
            if COMPARE_RE.search(line):
                run["comparing"] = True
                continue
            # A recomputing run prints the re-plan's fresh window list before any plan in force, so has none to read
            if RECOMPUTE_RE.search(line):
                run["recompute"] = True
                continue
            # A run that finds the plan invalid (the previous run's adoption was overridden, as when the 8-hourly
            # config refresh is pending) adopts its re-plan without comparing it to the old plan
            if INVALID_RE.search(line):
                run["invalid"] = True
                run["recompute"] = True
                continue
            # The first "Best export window" of a run is the plan in force when it starts - the one the previous
            # run adopted. Later ones in the same run are the re-plan's working lists.
            if run["in_force"] is None and run["in_force_charge"] is None and not run.get("recompute"):
                found = IN_FORCE_CHARGE_RE.search(line)
                if found:
                    run["in_force_charge"] = found.group(1)
                    continue
            if run["in_force"] is None and not run.get("recompute"):
                found = IN_FORCE_RE.search(line)
                if found:
                    run["in_force"] = found.group(1)
                    continue
            if parse_human_car_lines(run, line):
                continue
            if REPLAN_RE.search(line):
                run["replan"] = True
                continue
            found = SOC_EACH_RE.search(line)
            if found:
                # The first line per inverter is the SoC the plan starts from; each is logged again after executing
                run.setdefault("soc_each", {}).setdefault(int(found.group(1)), float(found.group(2)))
            found = SOC_TOTAL_RE.search(line)
            if found and not run.get("soc_total"):
                run["soc_total"] = (float(found.group(1)), float(found.group(2)))
                continue
            for regex, store in (
                (SOC_RE, "soc"),
                (TODAY_RE, "today"),
                (INDAY_RE, "inday"),
                (DIVERGENCE_RE, "divergence"),
                (DIVERGENCE_EXACT_RE, "divergence_exact"),
                (COST_RE, "cost"),
                (NEXT_LIMIT_RE, "next_limit"),
                (VERSION_RE, "version"),
                (LOAD_INPUT_RE, "load_input"),
                (LOAD_EXACT_RE, "load_exact"),
                (LOAD_COMPACT_RE, "load_exact"),
                (PV_INPUT_RE, "pv_input"),
                (PV_EXACT_RE, "pv_exact"),
                (STATE_INPUT_RE, "state"),
                (RATES_INPUT_RE, "rates"),
                (SESSIONS_INPUT_RE, "sessions"),
                (DISPATCH_INPUT_RE, "dispatch"),
                (CARS_INPUT_RE, "cars"),
                (INVERTER_INPUT_RE, "inverter"),
                (FILTERED_RE, "filtered"),
                (FORCE_RE, "force"),
            ):
                # A run logs the inverter's SoC again after executing the plan; the plan started from the first
                if store == "soc" and run.get("soc"):
                    continue
                found = regex.search(line)
                if found:
                    if store == "state":
                        run[store] = parse_state(found.group(1))
                    elif store == "rates":
                        run[store] = parse_rates(found.groups())
                    elif store == "sessions":
                        run[store] = parse_sessions(found.groups())
                    elif store == "dispatch":
                        run[store] = (int(found.group(1)) * 60 + int(found.group(2)), ast.literal_eval(found.group(3)))
                    elif store in ("cars", "inverter"):
                        run[store] = ast.literal_eval(found.group(1))
                    else:
                        run[store] = found.groups() if store in ("soc", "today", "force", "next_limit", "load_input", "load_exact", "pv_input", "pv_exact") else found.group(1)
    kept = []
    pending = {}
    for run in runs:
        # Rates, cars and dispatches are logged only when they change, so a change logged by a dropped run still holds for the
        # runs after it. A logged empty value is a change too - "Octopus slots changed ... to []" is the dispatches withdrawn
        for store in ("rates", "sessions", "dispatch", "cars", "inverter", "octopus_slots"):
            if run.get(store) is not None:
                pending[store] = run[store]
        if run.get("soc"):
            for store in ("rates", "sessions", "dispatch", "cars", "inverter", "octopus_slots"):
                if pending.get(store) is not None and run.get(store) is None:
                    run[store] = pending[store]
            pending = {}
            kept.append(run)
    return kept


# The parsed "Replay input:" lines; a log with none of them comes from Predbat before they were added
REPLAY_INPUT_STORES = ("state", "rates", "sessions", "dispatch", "cars", "inverter", "load_exact", "load_input", "pv_exact", "pv_input", "divergence_exact")


def parse_human_car_lines(run, line):
    """Read the human-readable car and dispatch lines older logs carry into run, returning True if line was one.

    Formats have changed over the years, so anything that does not read back is skipped rather than raised.
    """
    found = CAR_PLAN_RE.search(line)
    if found:
        plans = run.setdefault("car_plans", {})
        # The first plan in a run is the one fetch built and the plan reads; later ones are re-logs
        if int(found.group(1)) not in plans:
            try:
                plans[int(found.group(1))] = ast.literal_eval(found.group(2))
            except (ValueError, SyntaxError):
                pass
        return True
    found = CAR_FLAGS_RE.search(line)
    if found:
        if "car_flags" not in run:
            try:
                run["car_flags"] = (ast.literal_eval(found.group(1)), ast.literal_eval(found.group(2)))
            except (ValueError, SyntaxError):
                pass
        return True
    found = OCTOPUS_SLOTS_RE.search(line)
    if found:
        # "from <list> to <list>": both read back, so split at the " to " that leaves two valid literals
        text = found.group(1)
        index = text.find("] to [")
        while index >= 0:
            try:
                ast.literal_eval(text[: index + 1])
                run["octopus_slots"] = ast.literal_eval(text[index + 5 :])
                break
            except (ValueError, SyntaxError):
                index = text.find("] to [", index + 1)
        return True
    return False


def apply_human_car_lines(my_predbat, run):
    """Set the car state from an older log's human-readable lines, where the run has no exact cars line."""
    if run.get("cars"):
        return
    for car_n, slots in (run.get("car_plans") or {}).items():
        if car_n < len(my_predbat.car_charging_slots or []):
            my_predbat.car_charging_slots[car_n] = slots
    if run.get("car_flags"):
        planned, now = run["car_flags"]
        if len(planned) == my_predbat.num_cars:
            my_predbat.car_charging_planned = planned
        if len(now) == my_predbat.num_cars:
            my_predbat.car_charging_now = now


def rebuild_io_rates(my_predbat):
    """Rebuild the import rates from the logged dispatch list, as fetch does, for a log that has no rates lines.

    Starts from the rates before any dispatch (rate_import_no_io, from the yaml) and adds each car's dispatches, then
    the saving and free sessions, with the live code. Rate overrides and manual rates are not reapplied.
    """
    my_predbat.io_adjusted = {}
    rates = dict(my_predbat.rate_import_no_io or {})
    if not rates:
        return
    for car_n in range(my_predbat.num_cars):
        if car_n < len(my_predbat.octopus_slots or []):
            rates = my_predbat.rate_add_io_slots(car_n, rates, my_predbat.octopus_slots[car_n])
    my_predbat.load_saving_slot(my_predbat.octopus_saving_slots, rates, export=False, rate_replicate=my_predbat.rate_import_replicated)
    my_predbat.load_free_slot(my_predbat.octopus_free_slots, rates, export=False, rate_replicate=my_predbat.rate_import_replicated)
    my_predbat.rate_import = rates


def parse_state(text):
    """Parse the name value pairs of a "Replay input: state" line into a dict of floats, None where the log had none."""
    tokens = text.split()
    return {name: None if value == "None" else float(value) for name, value in zip(tokens[::2], tokens[1::2])}


def parse_rates(groups):
    """Parse a "Replay input: rates changed" line into (start minute, {series: (change points, end)}).

    Each series is a list of [minutes from start, rate] at every change of rate, followed by the minute from start it
    runs to.
    """
    hours, minutes, text = groups
    series = {}
    for name, points, end in RATES_SERIES_RE.findall(text):
        series[name] = ([(int(offset), float(rate)) for offset, rate in ast.literal_eval(points)], int(end))
    return int(hours) * 60 + int(minutes), series


def parse_sessions(groups):
    """Parse a "Replay input: rate sessions changed" line into (start minute, {side: (change points, end)}).

    Each side is a list of [minutes from start, value] at every change over the span of its session minutes - None
    outside a session, the pre-session tariff rate inside one, True where the tariff has no rate - followed by the
    minute from start it runs to, which is negative for a session that has already ended.
    """
    hours, minutes, text = groups
    sides = {}
    for name, points, end in SESSIONS_SERIES_RE.findall(text):
        sides[name] = ([(int(offset), value) for offset, value in ast.literal_eval(points)], int(end))
    return int(hours) * 60 + int(minutes), sides


def today_values(run):
    """Return a run's four day counters (load, import, export, PV), exact from its state line when it has one, else None."""
    state = run.get("state")
    if state and all(state.get(name) is not None for name in ("load_today", "import_today", "export_today", "pv_today")):
        return (state["load_today"], state["import_today"], state["export_today"], state["pv_today"])
    return run.get("today")


def shift_counter(history, minutes, delta):
    """Advance a backwards cumulative history by minutes, adding delta kWh over the gap.

    The history is indexed by minutes ago, with index 0 the latest counter and larger indexes older (smaller)
    values, so advancing time moves every existing entry to a higher index and the gap fills with a ramp from
    the old latest value up to the new one. The growth is spread evenly across the gap, which is all the log's
    once-per-run counters can tell us.
    """
    if minutes <= 0 or not history:
        return history
    old_latest = history.get(0, 0.0)
    if isinstance(history, dict):
        # A plain dict history may be sparse, so shift its keys rather than assuming a dense range
        result = {key + minutes: value for key, value in history.items()}
        for key in range(minutes):
            result[key] = old_latest + delta * (minutes - key) / minutes
        return result
    shifted = array.array("d", [0.0]) * (len(history) + minutes)
    for key in range(minutes):
        shifted[key] = old_latest + delta * (minutes - key) / minutes
    for key in range(len(history)):
        shifted[key + minutes] = history.get(key, 0.0)
    result = MinuteArray({}, 0)
    result._data = shifted  # pylint: disable=protected-access
    return result


def set_export_window(my_predbat, force, now_minutes, limit=None):
    """Set the inverter's programmed export window and its limit from the log, or clear them.

    force is the log's force export line; limit is the (mode, target, power) the log gave for the next export
    window. The window and its limit must stay the same length, as the base prediction reads them together.
    """
    if force and force[0] == "True":
        start = int(force[1]) * 60 + int(force[2])
        end = int(force[3]) * 60 + int(force[4])
        # A window ending before it starts runs over midnight; seen from the small hours, it started yesterday
        if end <= start:
            end += 24 * 60
            if now_minutes < start - 12 * 60:
                start -= 24 * 60
                end -= 24 * 60
        average = my_predbat.rate_export.get(start, 0) if my_predbat.rate_export else 0
        my_predbat.export_window = [{"start": start, "end": end, "average": average}]
        if limit:
            mode, target, power = limit
            my_predbat.export_limits = [pack_export_limit(int(mode), None if target == "None" else int(target), float(power))]
        else:
            my_predbat.export_limits = [pack_export_limit(EXPORT_MODE_TARGET, 0)]
        my_predbat.isExporting = start <= now_minutes < end
    else:
        my_predbat.export_window = []
        my_predbat.export_limits = []
        my_predbat.isExporting = False


def simulate_soc(my_predbat, soc_kw, minutes, pv_kwh, load_kwh, totals=None):
    """Advance the battery by minutes from soc_kw under the plan in force, with the PV and load that actually happened.

    The battery and inverter are modelled by Predbat's own prediction engine, so charge/discharge rate curves,
    losses, reserve, the inverter AC limit (shared by PV and battery on a hybrid) and the export limit all apply
    exactly as the planner sees them. The plan's forecast for the gap is replaced by the actual PV and load,
    spread evenly over it. Must be called with the instance's clock still at the start of the gap and its
    stepped PV and load models built for that moment (rebuild_load_pv_models), which supply the rest of the horizon.

    With a totals dict, the gap's grid import and export (kWh) and their cost at the tariff (pence) are added to its
    "import", "export" and "cost" entries (see add_gap_totals).
    """
    if minutes <= 0:
        return soc_kw
    pv_step = dict(my_predbat.pv_forecast_minute_step)
    load_step = dict(my_predbat.load_minutes_step)
    steps = max(minutes // PREDICT_STEP, 1)
    for index in range(steps):
        pv_step[index * PREDICT_STEP] = pv_kwh / steps
        load_step[index * PREDICT_STEP] = load_kwh / steps
    # The step just past the gap is simulated too, so it needs a value even where the model has none
    pv_step.setdefault(steps * PREDICT_STEP, 0.0)
    load_step.setdefault(steps * PREDICT_STEP, 0.0)
    prediction = Prediction(my_predbat, pv_step, pv_step, load_step, load_step, soc_kw=soc_kw)
    # Only the gap is needed, so stop the simulation just after it rather than running the whole horizon
    prediction.forecast_minutes = (steps + 1) * PREDICT_STEP
    prediction.run_prediction(my_predbat.charge_limit_best, my_predbat.charge_window_best, my_predbat.export_window_best, my_predbat.export_limits_best, False, end_record=prediction.forecast_minutes, save="replay")
    if totals is not None:
        add_gap_totals(totals, prediction.predict_grid_power, steps, my_predbat.minutes_now, my_predbat.rate_import, my_predbat.rate_export)
    return prediction.predict_soc.get(steps * PREDICT_STEP, soc_kw)


def add_gap_totals(totals, grid_power, steps, minutes_now, rate_import, rate_export):
    """Add the grid import and export (kWh) of a gap's first steps, and what they cost at the tariff (pence), to totals.

    grid_power is a saved prediction's predict_grid_power: one kW reading per step, in step order, positive for import.
    It is used rather than the engine's running kWh totals, which are rounded to 0.01 kWh and start from the day
    counters, so a small flow each gap would round the same way every time. The cost is the bill at rate_import and
    rate_export (absolute minute -> p/kWh), without the car and dispatch-risk terms the planner's metric adds.
    """
    for index, power in enumerate(list(grid_power.values())[:steps]):
        energy = power * PREDICT_STEP / 60.0
        minute = minutes_now + index * PREDICT_STEP
        if energy > 0:
            totals["import"] = totals.get("import", 0.0) + energy
            totals["cost"] = totals.get("cost", 0.0) + energy * rate_import.get(minute, 0.0)
        else:
            totals["export"] = totals.get("export", 0.0) - energy
            totals["cost"] = totals.get("cost", 0.0) + energy * rate_export.get(minute, 0.0)


def pv_outcome_series(my_predbat, outcome):
    """The PV that a closed-loop replay feeds the battery for outcome, as kWh per minute from the yaml day's midnight.

    "actual" (or None) returns None: the replay keeps the PV the log recorded. "pv10", "pv50" and "pv90" return a copy
    of the restored yaml's own forecast for that case, taken before the log's forecasts replace it.
    """
    if outcome in (None, "actual"):
        return None
    if outcome not in PV_OUTCOMES:
        raise ValueError("Unknown PV outcome {}, expected one of {}".format(outcome, ", ".join(PV_OUTCOMES)))
    source = {"pv10": my_predbat.pv_forecast_minute10, "pv50": my_predbat.pv_forecast_minute, "pv90": my_predbat.pv_forecast_minute90}[outcome]
    if outcome == "pv90" and not source:
        # Older dumps carry no p90 at all; live falls back to a copy of p50 then (refresh_pv_forecast_minute90), and
        # pv_outcome_notes says so
        source = my_predbat.pv_forecast_minute
    return dict(source or {})


def pv_outcome_notes(my_predbat, outcome, series, until_minutes):
    """Warnings about an outcome's PV series that would otherwise make its result misleading, as lines of text.

    An empty series feeds no PV at all; a PV90 series identical to PV50 means the forecast source published no p90
    band (fetch_pv_forecast copies p50), so the two outcomes are the same; and a replay that runs past the forecast's
    last minute feeds no PV from there on.
    """
    notes = []
    if series is None:
        return notes
    if not any(series.values()):
        notes.append("Replay note: the yaml has no {} PV forecast, so this outcome feeds the battery no PV at all".format(outcome))
        # Where the forecast ends means nothing when there is none
        return notes
    if outcome == "pv90" and series == dict(my_predbat.pv_forecast_minute or {}):
        notes.append("Replay note: the yaml has no separate PV90 forecast (the forecast source has no p90, or the dump predates it), so the pv90 outcome is the pv50 one")
    last = max(series)
    if until_minutes is not None and until_minutes > last:
        notes.append("Replay note: the {} forecast ends at {}, so the replay feeds no PV after that".format(outcome, minute_label(last)))
    return notes


def outcome_pv_kwh(series, start, minutes):
    """Total the per-minute PV series over [start, start + minutes), minutes from the yaml day's midnight."""
    return sum(series.get(minute, 0.0) for minute in range(start, start + minutes))


def outcome_filename(filename, suffix):
    """filename with _suffix before its extension ("replay.json", "pv10" -> "replay_pv10.json"), or unchanged with no suffix."""
    if not suffix:
        return filename
    base, extension = os.path.splitext(filename)
    return "{}_{}{}".format(base, suffix, extension)


def format_outcome_table(results):
    """Lines of text comparing closed-loop outcomes, from (outcome, outcome_summary) pairs; lower cost is better."""
    lines = ["Replay outcomes (closed loop; costs in pence, lower is better; 'after end value' credits the battery left at the end as the planner would):"]
    lines.append("{:<8} {:>9} {:>10} {:>10} {:>8} {:>9} {:>17}".format("PV", "cost", "import", "export", "PV kWh", "end SoC", "after end value"))
    for outcome, summary in results:
        lines.append("{:<8} {:>9.1f} {:>10.2f} {:>10.2f} {:>8.2f} {:>9.2f} {:>17.1f}".format(outcome, summary["cost_p"], summary["import_kwh"], summary["export_kwh"], summary["pv_kwh"], summary["end_soc_kwh"], summary["cost_less_end_value_p"]))
    if results:
        lines.append("until {}".format(results[0][1]["until"]))
    return lines


def outcome_summary(my_predbat, rows):
    """The closed-loop result of a simulated replay: totals from its last row and the battery left at the end.

    end_value_p is what the planner's own metric would credit for that battery (compute_metric: SoC times
    metric_battery_value_scaling times battery_value_rate at the end of its horizon), and cost_less_end_value_p the
    grid cost less it, so outcomes that end with different SoCs can be compared. Returns None if the replay was not
    simulated.
    """
    last = next((row for row in reversed(rows) if row.get("soc_sim_kwh") is not None), None)
    if last is None:
        return None
    value_rate = my_predbat.battery_value_rate(my_predbat.minutes_now + my_predbat.end_record)
    end_value = last["soc_sim_kwh"] * my_predbat.metric_battery_value_scaling * value_rate
    return {
        "until": last["time"],
        "cost_p": round(last["cost_p"], 2),
        "import_kwh": round(last["import_kwh"], 3),
        "export_kwh": round(last["export_kwh"], 3),
        "pv_kwh": round(last["pv_kwh"], 3),
        "end_soc_kwh": round(last["soc_sim_kwh"], 3),
        "end_value_p": round(end_value, 2),
        "cost_less_end_value_p": round(last["cost_p"] - end_value, 2),
    }


def counter_gain(now_value, prev_value, new_day=False):
    """Return the kWh a day counter gained between two runs.

    The counters restart at midnight, so across one the reading itself is the gain since midnight; what came in
    between the last run before midnight and midnight itself is lost - at most one run's worth. Within a day a
    reading below the previous one is sensor noise, and counts as no gain.
    """
    now_value, prev_value = float(now_value), float(prev_value)
    if new_day:
        return now_value
    return max(now_value - prev_value, 0.0)


def crosses_midnight(prev, run):
    """Return True if run is on a later day than prev, the run (or the yaml's moment) before it."""
    return run["time"][:10] != prev["time"][:10]


def shift_cumulative(data, minutes):
    """Move a cumulative-from-midnight series back by minutes, so it counts from the later midnight instead."""
    base = 0.0
    for minute in sorted(data):
        if minute > minutes:
            break
        base = data[minute]
    return {minute - minutes: value - base for minute, value in data.items()}


def shift_windows(windows, minutes):
    """Move each window's minutes back by minutes, returning new windows and leaving the originals alone."""
    shifted = []
    for window in windows:
        window = dict(window)
        for key in WINDOW_MINUTE_KEYS:
            if isinstance(window.get(key), int):
                window[key] -= minutes
        shifted.append(window)
    return shifted


def roll_over_midnight(my_predbat, days=1):
    """Move the instance into a later day: everything held as minutes from midnight moves back a day per day.

    The clock (now_utc) is left where it is and minutes_now goes negative, so apply_run then advances it across
    midnight in the new day's minutes. Predbat counts wall-clock minutes from midnight, so a day is always 1440
    minutes, even when the clocks change.

    Only what the yaml carried moves; nothing new arrives. Rates the live system fetched since - the next day-ahead
    prices, say - come from the log's rates lines (apply_logged_rates); without them the plan sees the yaml's rates
    running out a day sooner.
    """
    minutes = days * 24 * 60
    for name in DAY_KEYED_DICTS:
        data = getattr(my_predbat, name, None)
        if data:
            setattr(my_predbat, name, {key - minutes: value for key, value in data.items()})
    for name in ("rate_import_saving_minutes", "rate_export_saving_minutes"):
        data = getattr(my_predbat, name, None)
        if data:
            setattr(my_predbat, name, {minute - minutes for minute in data})
    if my_predbat.load_forecast:
        my_predbat.load_forecast = shift_cumulative(my_predbat.load_forecast, minutes)
    my_predbat.load_forecast_array = [shift_cumulative(forecast, minutes) for forecast in (my_predbat.load_forecast_array or [])]
    for name in DAY_WINDOW_LISTS:
        windows = getattr(my_predbat, name, None)
        if windows:
            setattr(my_predbat, name, shift_windows(windows, minutes))
    my_predbat.car_charging_slots = [shift_windows(slots, minutes) for slots in (my_predbat.car_charging_slots or [])]
    for name in DAY_MINUTE_LISTS:
        values = getattr(my_predbat, name, None)
        if values:
            setattr(my_predbat, name, [value - minutes for value in values])
    my_predbat.midnight_utc = my_predbat.midnight_utc + timedelta(days=days)
    my_predbat.minutes_now -= minutes


def run_soc(run, soc_max=None):
    """The battery's SoC (kWh) and percentage at a run, across all inverters.

    From the totals line where an older log has one, else the sum of each inverter's own SoC line (as a percentage of
    soc_max, the system's capacity), else inverter 0's line for a single inverter.
    """
    if run.get("soc_total"):
        total_max, soc_kw = run["soc_total"]
        return soc_kw, int(round(soc_kw / total_max * 100)) if total_max else 0
    each = run.get("soc_each") or {}
    if len(each) > 1 and soc_max:
        soc_kw = sum(each.values())
        return soc_kw, int(round(soc_kw / soc_max * 100))
    return float(run["soc"][0]), int(run["soc"][1])


def run_gap(prev, run):
    """Minutes that really passed from prev's moment to run's, from their logged times and UTC offsets.

    Live Predbat's minutes_now is the local wall clock, so when the clocks go back it repeats an hour; the time that
    passed, which the battery, the counters and the histories move by, never runs backwards.
    """
    return int((datetime.fromisoformat(run["time"]) - datetime.fromisoformat(prev["time"])).total_seconds() // 60)


def apply_run(my_predbat, prev, run):
    """Move the restored instance forwards from the previous run's moment to this run's.

    The instance takes the run's own minutes_now, as live had it, but ages by the time that really passed (run_gap).
    """
    gap = run_gap(prev, run)
    if gap < 0:
        raise ValueError("Log run at {} is before the previous run at {}".format(run["time"], prev["time"]))
    now_today, prev_today = today_values(run), today_values(prev)
    if now_today and prev_today:
        for name, now_value, prev_value in zip(COUNTER_ARRAYS, now_today, prev_today):
            setattr(my_predbat, name, shift_counter(getattr(my_predbat, name), gap, counter_gain(now_value, prev_value, crosses_midnight(prev, run))))
    elif gap:
        for name in COUNTER_ARRAYS:
            setattr(my_predbat, name, shift_counter(getattr(my_predbat, name), gap, 0.0))
    for name in AGED_ARRAYS:
        history = getattr(my_predbat, name, None)
        if isinstance(history, list):
            # One history per car
            setattr(my_predbat, name, [shift_counter(car, gap, 0.0) for car in history])
        elif history:
            setattr(my_predbat, name, shift_counter(history, gap, 0.0))
    my_predbat.minutes_now = run["minutes_now"]
    my_predbat.now_utc = my_predbat.now_utc + timedelta(minutes=gap)
    my_predbat.now_utc_real = my_predbat.now_utc
    soc_kw, soc_percent = run_soc(run, my_predbat.soc_max)
    my_predbat.soc_kw = soc_kw
    my_predbat.soc_percent = soc_percent
    # One inverter takes it all; with several, each takes its own logged SoC, or a share of the total by capacity
    each = run.get("soc_each") or {}
    total_max = sum(inverter.soc_max for inverter in my_predbat.inverters) if len(my_predbat.inverters) > 1 else 0
    for index, inverter in enumerate(my_predbat.inverters):
        if total_max and index in each:
            inverter.soc_kw = each[index]
        else:
            inverter.soc_kw = soc_kw * inverter.soc_max / total_max if total_max else soc_kw
        inverter.soc_percent = int(round(inverter.soc_kw / inverter.soc_max * 100)) if total_max else soc_percent
    # Every prediction's metric starts from the cost so far today, and the prediction's day totals start from
    # these counters; the live system recomputes both each run, so take them from the log too
    if run.get("cost"):
        my_predbat.cost_today_sofar = float(run["cost"])
    if now_today:
        my_predbat.load_minutes_now, my_predbat.import_today_now, my_predbat.export_today_now, my_predbat.pv_today_now = (float(value) for value in now_today)
    if run.get("rates"):
        apply_logged_rates(my_predbat, run["rates"])
    if run.get("sessions"):
        apply_logged_sessions(my_predbat, run["sessions"])
    if run.get("dispatch"):
        apply_logged_dispatch(my_predbat, run["dispatch"])
    for name, value in (run.get("cars") or {}).items():
        setattr(my_predbat, name, value)
    apply_human_car_lines(my_predbat, run)
    if run.get("pv_exact"):
        apply_logged_pv_exact(my_predbat, run["pv_exact"])
    elif run.get("pv_input"):
        apply_logged_pv_forecast(my_predbat, run["pv_input"])
    # Fetch clears these every run, so the plan's stale-p90 guard only ever compares within one cycle. Left set,
    # a PV update that moves p50 but not p90 reads as a p90 left behind, and the plan replaces p90 with p50
    my_predbat.pv_forecast_minute90_signatures = None
    if run.get("inday"):
        my_predbat.load_inday_adjustment = float(run["inday"]) / 100.0
    # A run whose state line has no carry was planned with the factor applied flat to the rest of the day
    my_predbat.load_inday_carry = 0.0
    # calculate_plan recomputes the load divergence from the load history, which the replay can only rebuild
    # at the log's 5-minute resolution - smoother than the live 1-minute history, so it comes out different.
    # Use the logged value instead; it is rounded to 2 dp of the fraction exactly as get_load_divergence returns it.
    if run.get("divergence_exact"):
        # None when the live plan had divergence off, which the rounded percentage line does not show
        my_predbat.replay_load_divergence = None if run["divergence_exact"] == "None" else float(run["divergence_exact"])
    elif run.get("divergence"):
        my_predbat.replay_load_divergence = round(float(run["divergence"]) / 100.0, 2)
    apply_logged_state(my_predbat, run.get("state"))
    # The window the inverter is holding is the one the previous run programmed; a log that records the inverter's
    # state exactly supersedes this reconstruction from the previous run's lines
    if getattr(my_predbat, "replay_inverter_logged", False):
        # Logged only on a change, so between changes the state stays as the yaml or the last line left it
        apply_logged_inverter(my_predbat, run.get("inverter"))
    else:
        set_export_window(my_predbat, prev.get("force"), my_predbat.minutes_now, prev.get("next_limit"))


def rebuild_io_confirmed_credit(my_predbat):
    """Rebuild the Octopus Intelligent "bird in hand" credit for this run, as fetch does every live cycle.

    io_confirmed_credit_update() reads the dispatch check's decision for each car (dynamic_load_car_effective), the
    car slots and the dispatch minutes (io_adjusted), all of which the run has just restored from the log. Without
    this the replay kept the yaml's credit for every run, so a plan that depends on it could not be reproduced and a
    change to it could not be tried (#6158). A log from before the decision was logged keeps the yaml's decision, so
    its credit is only as good as that. Run every run, re-plan or not, so the state it keeps between runs (whether a
    run is in force, and the one-off tie-break when one starts) advances as it did live.

    The dispatch is judged on live's midnight, derived from the run's clock as update_time() does. The replay's own
    midnight is the yaml's moved on by whole days at the yaml's UTC offset (roll_over_midnight), so after a clocks change
    it is an hour from live's, and the car slots, which hold wall-clock minutes, would be tested an hour out.

    Returns True when a dispatch run has just become boosted: live re-plans that cycle, so a run the log shows no
    re-plan for means the replay and live disagree about the dispatch.
    """
    replay_midnight = my_predbat.midnight_utc
    my_predbat.midnight_utc = live_midnight(my_predbat)
    try:
        return my_predbat.io_confirmed_credit_update()
    finally:
        my_predbat.midnight_utc = replay_midnight


def live_midnight(my_predbat):
    """The midnight live had at this run: local midnight of the skewed clock, carrying that clock's UTC offset, as update_time() derives it.

    The zone comes from the yaml's timezone setting, as update_time() takes it; the instance's local_tz is not restored
    from the yaml and a replay never runs update_time(), so it is still create_predbat()'s default.
    """
    local_tz = pytz.timezone(my_predbat.args.get("timezone", "Europe/London"))
    now = my_predbat.now_utc_real.astimezone(local_tz) + timedelta(minutes=my_predbat.args.get("clock_skew", 0))
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def model_car_charging_now(my_predbat):
    """Model a car charging now outside its plan, as dynamic_load() does every live cycle.

    The live plan holds the battery for such a car (car_charging_now_slots, read through car_charging_slots_model),
    so without this a replay plans a battery charge the live run did not. Derived by the live code itself from the
    car state, which the log carries.
    """
    my_predbat.car_charging_now_slots = [[] for _car_n in range(my_predbat.num_cars)]
    minutes_end_slot = int((my_predbat.minutes_now + my_predbat.plan_interval_minutes) / my_predbat.plan_interval_minutes) * my_predbat.plan_interval_minutes
    my_predbat.dynamic_load_car_charging_now(minutes_end_slot)


def replay_forward(my_predbat, debug_file, log_file, until=None, quiet=False, simulate=False, overrides=None, pv_outcome=None):
    """Restore debug_file, then step through log_file re-planning where the log did; return the comparison rows.

    Each row is a dict with the run's time, whether it re-planned, the logged and replayed export windows, the
    actual SoC from the log and, when simulate is set, the replay's own SoC. until is an optional HH:MM after
    which the replay stops.

    With simulate the replay is closed-loop: the battery is stepped forward under the replayed plan using the
    actual PV and load (see simulate_soc), and that SoC - not the logged one - is what each re-plan starts from.
    Without it every re-plan starts from the SoC the log recorded.

    overrides maps instance attribute names to values set after the yaml is restored, for what-if replays such as
    a different pv_metric90_weight (--override).

    pv_outcome ("pv10", "pv50" or "pv90", needs simulate) feeds the simulated battery the yaml's forecast for that
    case instead of the PV the log recorded, while every re-plan still uses the forecasts the live system had: what
    the day would have cost had the solar come in that way. "actual" or None keeps the logged PV. When simulating,
    each row also carries the running grid cost, import, export and PV fed in since the yaml (see outcome_summary).
    """
    if pv_outcome not in (None, "actual") and not simulate:
        raise ValueError("pv_outcome {} needs simulate, since only a simulated battery can receive a different PV".format(pv_outcome))
    load_debug_dump(my_predbat, debug_file)
    pv_series = pv_outcome_series(my_predbat, pv_outcome)
    apply_overrides(my_predbat, overrides)
    my_predbat.plan_valid = True
    rebuild_load_pv_models(my_predbat)

    # Every run is placed in minutes from the yaml day's midnight, so runs on later days follow on from it
    start_date = my_predbat.now_utc.date()
    plan_day = my_predbat.now_utc.strftime("%d-%m")
    start = my_predbat.minutes_now
    runs = []
    for run in parse_log(log_file):
        run["minute"] = (date.fromisoformat(run["time"][:10]) - start_date).days * 24 * 60 + run["minutes_now"]
        if run["minute"] > start:
            runs.append(run)
    until_minutes = None
    if until:
        until_minutes = int(until.split(":")[0]) * 60 + int(until.split(":")[1])
        # A time no later than the yaml's means that time the next day
        if until_minutes <= start:
            until_minutes += 24 * 60
    # The yaml's own day counters stand in for the run before the first one
    yaml_today = (my_predbat.load_minutes_now, my_predbat.import_today_now, my_predbat.export_today_now, my_predbat.pv_today_now)
    install_logged_load_divergence(my_predbat)
    if not runs:
        raise ValueError("No runs after the yaml's time in {} that this replay can read (a run needs a 'PredBat - update at' line and an inverter SoC line)".format(log_file))
    # A log that records the inverter's state replaces the reconstruction of it from other lines
    my_predbat.replay_inverter_logged = any(run.get("inverter") for run in runs)
    # A log with rates lines has the dispatch-adjusted rates already; an older one has them rebuilt from its dispatch list
    my_predbat.replay_rates_logged = any(run.get("rates") for run in runs)
    decision_note = dispatch_decision_note(my_predbat, runs)
    if not quiet and decision_note:
        print(decision_note)
    if not quiet:
        last_minute = min(until_minutes, runs[-1]["minute"]) if until_minutes is not None else runs[-1]["minute"]
        for note in pv_outcome_notes(my_predbat, pv_outcome, pv_series, last_minute):
            print(note)
    if not quiet and not any(run.get(store) for run in runs for store in REPLAY_INPUT_STORES):
        print("Replay note: this log has no 'Replay input:' lines (Predbat before they were added), so the forecasts come from the yaml and the car, dispatches and other state from the human-readable lines. Expect approximate plans, not a match.")
    try:
        rows = replay_runs(my_predbat, runs, until_minutes, plan_day, yaml_today, simulate, quiet, pv_series=pv_series)
    finally:
        remove_logged_load_divergence(my_predbat)
        my_predbat.__dict__.pop("replay_inverter_logged", None)
        my_predbat.__dict__.pop("replay_rates_logged", None)
    return rows


def dispatch_decision_note(my_predbat, runs):
    """The note for a log written before the dispatch check's decision was logged, or None.

    Without the decision the bird-in-hand credit is rebuilt from the yaml's for every run. Only an Octopus Intelligent
    car can have the credit, so a Predbat-led car, or one on another tariff, gets no note: there is nothing to rebuild.

    The cars line is written only when the car state changes, so a log without one may still be new. The state line,
    written every run, gained the exact clock in the same change as the decision, so it tells the two apart. A log with
    no state lines at all gets the general note about missing replay inputs instead.
    """
    intelligent = my_predbat.get_arg("octopus_intelligent_slot", indirect=False) or any(my_predbat.dynamic_load_car_is_octopus(car_n) for car_n in range(my_predbat.num_cars))
    states = [run["state"] for run in runs if run.get("state")]
    if intelligent and states and not any(state.get("now_real") is not None for state in states):
        return "Replay note: this log does not record the Intelligent dispatch check's decision, so the bird-in-hand credit is rebuilt from the yaml's decision for every run"
    return None


def install_logged_load_divergence(my_predbat):
    """Make get_load_divergence return the value the log recorded for the current run, when there is one."""
    original = my_predbat.get_load_divergence

    def logged_load_divergence(minutes_now, load_minutes):
        """Return the logged divergence, falling back to computing it when the log had none."""
        value = getattr(my_predbat, "replay_load_divergence", None)
        if value is None:
            return original(minutes_now, load_minutes)
        return value if my_predbat.metric_load_divergence_enable else None

    my_predbat.get_load_divergence = logged_load_divergence
    my_predbat.replay_load_divergence = None


def remove_logged_load_divergence(my_predbat):
    """Undo install_logged_load_divergence, so the shared instance is left as it was found."""
    for name in ("get_load_divergence", "replay_load_divergence"):
        if name in my_predbat.__dict__:
            del my_predbat.__dict__[name]


def parse_override(text):
    """Parse a name=value override, reading the value as a number or boolean when it looks like one."""
    name, _, value = text.partition("=")
    if not name or not _:
        raise ValueError("Expected name=value, got {}".format(text))
    lowered = value.strip().lower()
    if lowered in ("true", "false"):
        return name.strip(), lowered == "true"
    try:
        return name.strip(), int(value)
    except ValueError:
        pass
    try:
        return name.strip(), float(value)
    except ValueError:
        return name.strip(), value


def version_change(runs):
    """Return (index, old version, new version) for the first run whose logged version differs, or None."""
    version = None
    for index, run in enumerate(runs):
        if not run.get("version"):
            continue
        if version is None:
            version = run["version"]
        elif run["version"] != version:
            return index, version, run["version"]
    return None


def yaml_stand_in(now_utc, yaml_today):
    """The run the yaml's own moment stands for, before the first logged one.

    It carries the yaml's day counters where it has all four, so the first gap's consumption reaches the histories as
    every later gap's does; with any of them missing it has none, and the first gap only ages the histories.
    """
    today = yaml_today if yaml_today and None not in yaml_today else None
    return {"today": today, "force": None, "time": now_utc.isoformat(sep=" ")}


def replay_runs(my_predbat, runs, until_minutes, plan_day, yaml_today, simulate, quiet, pv_series=None):
    """Step through the runs, re-planning where the log did, and return the comparison rows.

    With pv_series (simulate only), each gap's PV is taken from it instead of the log's PV counter.
    """
    sim_soc = my_predbat.soc_kw
    totals = {"cost": 0.0, "import": 0.0, "export": 0.0, "pv": 0.0}
    # The outcome series counts real minutes from the yaml day's midnight, so it is read by real time elapsed since
    # the yaml rather than by each run's wall-clock minute, which repeats or skips an hour when the clocks change.
    # The series is frozen at the yaml, so its keys stay on the yaml's midnight however the clock moves after
    # (test_outcome_minutes_across_clock_change, test_replay_runs_reads_outcome_by_real_time)
    elapsed = my_predbat.minutes_now
    prev = yaml_stand_in(my_predbat.now_utc, yaml_today)
    rows = []
    # A faithful replay needs the code that wrote the log, so past a version change it can only be expected to
    # match loosely. Carry on, but mark every row from the change onwards so results can be judged separately.
    change = version_change(runs)
    change_index = None
    if change is not None:
        change_index, before, after = change
        print("Replay note: the log changes from Predbat {} to {} at {}; plans after that are not expected to match as closely".format(before, after, runs[change_index]["time"][11:16]))
    # Minutes from the yaml day's midnight to the instance's own midnight
    day_start = 0
    for index, run in enumerate(runs):
        if until_minutes is not None and run["minute"] > until_minutes:
            break
        next_run = runs[index + 1] if index + 1 < len(runs) else None
        if run["minute"] - day_start >= 24 * 60:
            days = (run["minute"] - day_start) // (24 * 60)
            roll_over_midnight(my_predbat, days)
            day_start += days * 24 * 60
            if not quiet:
                print("Replay: rolled over midnight into {}".format(run["time"][:10]))
        if simulate:
            before = today_values(prev) or yaml_today
            now_today = today_values(run) or before
            new_day = crosses_midnight(prev, run)
            load_kwh = counter_gain(now_today[0], before[0], new_day)
            pv_kwh = counter_gain(now_today[3], before[3], new_day)
            gap = run_gap(prev, run)
            if pv_series is not None:
                pv_kwh = outcome_pv_kwh(pv_series, elapsed, gap)
            elapsed += gap
            totals["pv"] += pv_kwh
            rebuild_load_pv_models(my_predbat)
            sim_soc = simulate_soc(my_predbat, sim_soc, gap, pv_kwh, load_kwh, totals=totals)
        apply_run(my_predbat, prev, run)
        if run.get("octopus_slots") is not None and not my_predbat.replay_rates_logged:
            my_predbat.octopus_slots = run["octopus_slots"]
            rebuild_io_rates(my_predbat)
        if (run.get("state") or {}).get("now_real") is None:
            # apply_run's clock is the "update at" time, which already carries the skew live adds to its real clock
            my_predbat.now_utc_real = my_predbat.now_utc - timedelta(minutes=my_predbat.args.get("clock_skew", 0))
        credit_started = rebuild_io_confirmed_credit(my_predbat)
        model_car_charging_now(my_predbat)
        # Live rebuilds the load forecast every run, re-plan or not, so the instance holds what live held at each run
        refresh_load_forecast(my_predbat, run)
        if simulate:
            my_predbat.soc_kw = sim_soc
            my_predbat.soc_percent = int(round(sim_soc / my_predbat.soc_max * 100)) if my_predbat.soc_max else 0
            for inverter in my_predbat.inverters:
                inverter.soc_kw = sim_soc
                inverter.soc_percent = my_predbat.soc_percent
        row = {
            "time": run["time"][11:16],
            "timestamp": run["time"],
            # From the yaml day's midnight, like the windows below, so rows after midnight carry on from it
            "minutes_now": run["minute"],
            "soc_percent": run_soc(run, my_predbat.soc_max)[1],
            "soc_sim_percent": my_predbat.soc_percent if simulate else None,
            "soc_sim_kwh": sim_soc if simulate else None,
            # Running totals since the yaml, from the simulated battery (None when the SoC comes from the log)
            "cost_p": totals["cost"] if simulate else None,
            "import_kwh": totals["import"] if simulate else None,
            "export_kwh": totals["export"] if simulate else None,
            "pv_kwh": totals["pv"] if simulate else None,
            "replanned": run["filtered"] is not None or bool(run.get("replan")),
            "logged": None,
            "replayed": None,
            "logged_charge": None,
            "replayed_charge": None,
            # The plan's car slots and the reserve, for the plan timeline (minutes from the yaml day's midnight)
            "car_slots": car_slots_now(my_predbat, run["minute"] - run["minutes_now"]),
            "reserve_percent": my_predbat.reserve_percent,
            "logged_candidate": parse_windows(run["filtered"], plan_day) if run["filtered"] else None,
            "replayed_candidate": None,
            "after_version_change": change_index is not None and index >= change_index,
        }
        if credit_started and not row["replanned"]:
            # Live saw no run start here, so it had no tie-break to spend; one kept would go to a later re-plan
            my_predbat.io_confirmed_tiebreak = False
        if credit_started and not row["replanned"] and not quiet:
            print("Replay note: at {} the replay finds a car newly charging in its Intelligent dispatch, but live did not re-plan here as it would have; the dispatch decision differs from live's from this run".format(row["time"]))
        # Marks the replay's own log the way the live log marks each run, so the two can be read side by side
        my_predbat.log("--------------- Replay of run at {} minutes now {}".format(run["time"], my_predbat.minutes_now))
        if row["replanned"]:
            # Candidate windows start at the current slot, so they move with the clock as fetch moves them
            rescan_rate_stats(my_predbat)
            rescan_rate_windows(my_predbat, verbose=False)
            rebuild_load_pv_models(my_predbat)
            if run.get("invalid"):
                # The live run found its plan invalid, so it adopted the new plan without comparing it to the old
                my_predbat.plan_valid = False
            candidate = capture_candidate(my_predbat)
            row["replayed_candidate"] = parse_windows(candidate, plan_day) if candidate else None
            adopted = parse_windows(my_predbat.window_as_text(my_predbat.export_window_best, my_predbat.export_limits_best), plan_day)
            # The log shows the adopted plan at the start of the next run, with windows that ended by then dropped
            if next_run and next_run["in_force"] is not None:
                row["logged"] = parse_windows(next_run["in_force"], plan_day)
                row["replayed"] = [window for window in adopted if window[1] > next_run["minute"]]
                if next_run.get("in_force_charge") is not None:
                    adopted_charge = parse_windows(my_predbat.window_as_text(my_predbat.charge_window_best, calc_percent_limit(my_predbat.charge_limit_best, my_predbat.soc_max)), plan_day)
                    row["logged_charge"] = parse_windows(next_run["in_force_charge"], plan_day)
                    row["replayed_charge"] = [window for window in adopted_charge if window[1] > next_run["minute"]]
        rows.append(row)
        prev = run
        if not quiet and row["replanned"]:
            print(format_row(row))
    return rows


def rescan_rate_stats(my_predbat):
    """Recompute the rate min/max/average and the forward-looking rate curves for the current time, as fetch does every run.

    They are taken over the horizon from now, so they move as the clock does: a peak that has passed drops out
    of rate_max, which changes the charge/export thresholds and the battery value. The rates themselves are
    the final ones the yaml holds, which is what fetch's last scan reads too. The battery value's tariff terms
    (rate_min_forward, rate_export_max_forward, rate_export_min_base) leave out saving/free/Axle sessions, as
    fetch builds them, so they come from rebuild_battery_value_rates() rather than the scans.
    """
    if my_predbat.rate_import:
        my_predbat.rate_scan(my_predbat.rate_import, print=True)
    if my_predbat.rate_import_base:
        my_predbat.rate_min_base, my_predbat.rate_max_base, _, _, _ = my_predbat.rate_minmax(my_predbat.rate_import_base)
    if my_predbat.rate_export:
        my_predbat.rate_scan_export(my_predbat.rate_export, print=False)
    rebuild_battery_value_rates(my_predbat)


def refresh_load_forecast(my_predbat, run):
    """Bring the load forecast up to this run: from the log's load line where it has one, else rebuilt from history."""
    rebuild_load_forecast(my_predbat)
    if run.get("load_exact"):
        # A log that records the load forecast exactly as the plan reads it makes the rebuild unnecessary
        apply_logged_load_exact(my_predbat, run["load_exact"])
    elif run.get("load_input"):
        # Older logs give it per 5-minute slot, rounded
        apply_logged_load_forecast(my_predbat, run["load_input"])


def rebuild_load_forecast(my_predbat):
    """Rebuild the weighted-bucket historical load forecast for the current time, as fetch does every run.

    Only for installs using it (days_previous_auto) and no other load forecast source, which is the case the
    replay supports so far: the forecast is then this alone. Without it every re-plan keeps the yaml's forecast.
    """
    if not my_predbat.load_forecast_history or my_predbat.load_minutes_age < 1:
        return
    forecast = my_predbat.compute_load_forecast_history(my_predbat.now_utc)
    if forecast:
        my_predbat.load_forecast = dict(forecast)


def parse_values(text):
    """Parse a logged comma-separated list of numbers, empty when the list was."""
    return [float(value) for value in text.split(",") if value.strip()]


def apply_logged_load_forecast(my_predbat, load_input):
    """Replace the load forecast from the run's logged "Replay input: load forecast" line.

    The log gives Wh per 5 minutes from a slot start; load_forecast is cumulative kWh from midnight, so the
    logged slots are stacked onto the forecast's own value at that start, spread evenly within each slot.
    Minutes before the start keep their values, as the plan only reads them for the in-day comparison.
    """
    hours, minutes, text = load_input
    start = int(hours) * 60 + int(minutes)
    forecast = my_predbat.load_forecast or {}
    base = 0.0
    for minute in sorted(forecast):
        if minute > start:
            break
        base = forecast[minute]
    rebuilt = {minute: value for minute, value in forecast.items() if minute < start}
    total = base
    for index, wh in enumerate(parse_values(text)):
        kwh = wh / 1000.0
        for offset in range(PREDICT_STEP):
            rebuilt[start + index * PREDICT_STEP + offset] = total + kwh * offset / PREDICT_STEP
        total += kwh
    rebuilt[start + len(parse_values(text)) * PREDICT_STEP] = total
    my_predbat.load_forecast = rebuilt


def expand_compact_load(base, text):
    """Rebuild the [step start, minute after] cumulative kWh pairs from a compact "Replay input: load from" line.

    Every value is counted in whole tenths of a Wh and divided by 10000 only at the end, which gives exactly the
    dp4 float the live forecast held.
    """
    tenths = round(float(base) * 10)
    pairs = []
    for part in text.split(", "):
        step, first = (round(float(value) * 10) for value in part.split("/"))
        pairs.append([tenths / 10000, (tenths + first) / 10000])
        tenths += step
    return pairs


def apply_logged_load_exact(my_predbat, load_exact):
    """Set the load forecast from the run's logged load forecast line, compact ("load from") or full ("load forecast, cumulative kWh").

    The line gives, for each 5-minute step from the logged start, load_forecast at the step's start and the minute
    after - the two values step_data_history() reads - so those are set exactly, and removed where the log gave
    None. Other minutes keep their values; the plan does not read them.
    """
    if len(load_exact) == 4:
        hours, minutes, base, text = load_exact
        pairs = expand_compact_load(base, text)
    else:
        hours, minutes, text = load_exact
        pairs = ast.literal_eval(text)
    start = int(hours) * 60 + int(minutes)
    forecast = dict(my_predbat.load_forecast or {})
    for index, values in enumerate(pairs):
        for offset, value in enumerate(values):
            minute = start + index * PREDICT_STEP + offset
            if value is None:
                forecast.pop(minute, None)
            else:
                forecast[minute] = float(value)
    my_predbat.load_forecast = forecast


def apply_logged_pv_forecast(my_predbat, pv_input):
    """Update the PV forecasts from a logged "Replay input: PV forecast changed" line.

    Each series is logged as kWh per half hour from a half-hour start, which is spread evenly over the minutes of
    its half hour. Minutes outside the logged span keep their values; a series logged empty is left alone.
    """
    hours, minutes = pv_input[0], pv_input[1]
    start = int(hours) * 60 + int(minutes)
    for name, text in zip(("pv_forecast_minute", "pv_forecast_minute10", "pv_forecast_minute90"), pv_input[2:]):
        values = parse_values(text)
        if not values:
            continue
        series = dict(getattr(my_predbat, name) or {})
        for index, kwh in enumerate(values):
            for offset in range(30):
                series[start + index * 30 + offset] = kwh / 30.0
        setattr(my_predbat, name, series)


def apply_logged_inverter(my_predbat, inverter):
    """Set the inverter's programmed state from a run's "Replay input: inverter changed" line, when it has one."""
    for name, value in (inverter or {}).items():
        setattr(my_predbat, name, value)
    # Every window carries the inverter's current charge limit, which a fresh plan starts its charge limits from
    if inverter and inverter.get("charge_limit"):
        my_predbat.current_charge_limit_kwh = inverter["charge_limit"][0]
        my_predbat.current_charge_limit = calc_percent_limit(my_predbat.current_charge_limit_kwh, my_predbat.soc_max)


def apply_logged_state(my_predbat, state):
    """Set the plan's starting values from a run's "Replay input: state" line, which the other lines round.

    The day counters are taken through today_values; a value the log gave as None is left alone.
    """
    if not state:
        return
    if state.get("soc_kw") is not None:
        my_predbat.soc_kw = state["soc_kw"]
        for inverter in my_predbat.inverters:
            inverter.soc_kw = state["soc_kw"]
    if state.get("soc_max") is not None:
        my_predbat.soc_max = state["soc_max"]
    if state.get("inday") is not None:
        my_predbat.load_inday_adjustment = state["inday"]
    if state.get("inday_carry") is not None:
        my_predbat.load_inday_carry = state["inday_carry"]
    if state.get("cost_today") is not None:
        my_predbat.cost_today_sofar = state["cost_today"]
    # The rates the inverter is running at now, which the prediction starts from (Predbat may have throttled them)
    for name in ("charge_rate_now", "discharge_rate_now"):
        if state.get(name) is not None:
            setattr(my_predbat, name, state[name])
    # Moved here from the inverter line so a one-degree change does not re-log the whole inverter; an int live
    if state.get("battery_temperature") is not None:
        my_predbat.battery_temperature = int(state["battery_temperature"])
    # The exact clock live judged dispatches by; apply_run's now_utc_real is the "update at" time, floored and skewed
    if state.get("now_real") is not None:
        my_predbat.now_utc_real = datetime.fromtimestamp(state["now_real"], my_predbat.now_utc.tzinfo)


def apply_logged_rates(my_predbat, rates_input):
    """Replace the rates from a logged "Replay input: rates changed" line.

    Each series is rebuilt per minute from its change points over the span the log gave, and ends where the live
    rates ended. Minutes before the logged start keep their values. A line carried over from a run before midnight is
    in that day's minutes, so moves back a day.
    """
    start, series = rates_input
    if start > my_predbat.minutes_now:
        start -= 24 * 60
    for name, (points, end) in series.items():
        attribute = RATES_ATTRIBUTES.get(name)
        if attribute is None:
            continue
        rates = {minute: value for minute, value in (getattr(my_predbat, attribute, None) or {}).items() if minute < start}
        for index, (offset, rate) in enumerate(points):
            until = points[index + 1][0] if index + 1 < len(points) else end
            for minute in range(start + offset, start + until):
                rates[minute] = rate
        setattr(my_predbat, attribute, rates)


def apply_logged_dispatch(my_predbat, dispatch_input):
    """Set the minutes marked as Intelligent dispatches (io_adjusted) from a logged "dispatch minutes changed" line.

    The PV10 scenario treats a planned dispatch more than half an hour away as one that may be taken away, and finds
    those minutes here. The line gives every marked minute, so it replaces the set. A line carried over from a run
    before midnight moves back a day, as rates do.
    """
    start, runs = dispatch_input
    if start > my_predbat.minutes_now:
        start -= 24 * 60
    my_predbat.io_adjusted = {start + offset + minute: True for offset, length in runs for minute in range(length)}


def apply_logged_sessions(my_predbat, sessions_input):
    """Set which minutes a saving, free or Axle session priced, and their pre-session rates, from a logged line.

    set_rate_thresholds() maps each session minute back to its pre-session rate, so an event reward does not read as
    the tariff. The pre-session table starts as the rates in force, with each session minute replaced by its logged
    rate, or removed where the tariff had none - only the session minutes are read from it, but it must not be
    empty while there are sessions. A line carried over from a run before midnight moves back a day, as rates do.
    """
    start, sides = sessions_input
    if start > my_predbat.minutes_now:
        start -= 24 * 60
    for name, rates_attribute in (("import", "rate_import"), ("export", "rate_export")):
        if name not in sides:
            continue
        points, end = sides[name]
        saving_minutes = set()
        pre_saving = dict(getattr(my_predbat, rates_attribute, None) or {})
        for index, (offset, value) in enumerate(points):
            until = points[index + 1][0] if index + 1 < len(points) else end
            for minute in range(start + offset, start + until):
                if value is None:
                    continue
                saving_minutes.add(minute)
                if value is True:
                    pre_saving.pop(minute, None)
                else:
                    pre_saving[minute] = float(value)
        setattr(my_predbat, "rate_{}_saving_minutes".format(name), saving_minutes)
        setattr(my_predbat, "rate_{}_pre_saving".format(name), pre_saving)


def apply_logged_pv_exact(my_predbat, pv_exact):
    """Set the PV forecasts from a logged "Replay input: PV forecast changed, per-minute kWh runs" line.

    Each series is given per minute from the logged start to the end of the plan as runs of [kWh, minutes], so the
    minutes it covers are set exactly, and removed where the log gave None. Minutes outside it keep their values.
    """
    hours, minutes = pv_exact[0], pv_exact[1]
    start = int(hours) * 60 + int(minutes)
    for name, text in zip(("pv_forecast_minute", "pv_forecast_minute10", "pv_forecast_minute90"), pv_exact[2:]):
        series = dict(getattr(my_predbat, name) or {})
        minute = start
        for value, count in ast.literal_eval(text):
            for _ in range(count):
                if value is None:
                    series.pop(minute, None)
                else:
                    series[minute] = float(value)
                minute += 1
        setattr(my_predbat, name, series)


def capture_candidate(my_predbat):
    """Re-plan, returning the candidate plan's window text that calculate_plan logs before deciding whether to adopt it."""
    captured = []
    original = my_predbat.log

    def log(message, *args, **kwargs):
        """Keep the candidate plan line, then log as normal."""
        found = FILTERED_RE.search(str(message))
        if found:
            captured.append(found.group(1))
        return original(message, *args, **kwargs)

    # Put back whatever was there before, so a caller's own log override survives
    previous = my_predbat.__dict__.get("log")
    my_predbat.log = log
    try:
        my_predbat.calculate_plan(recompute=True)
    finally:
        if previous is None:
            del my_predbat.log
        else:
            my_predbat.log = previous
    return captured[-1] if captured else None


# The plan lines a trace keeps: the optimiser's passes, the candidate it reached and the adoption decision. The PV total
# is left out because the live log prints it at a different point in the run from the replay.
TRACE_RE = re.compile(
    r"Recompute is saving previous plan|Recompute, previous plan is invalid|Region optimisation pass|Plan pass optimisation finished"
    r"|Export more solar|Swap (export|charge) optimisation finished|Pruned \d+ dead|Export windows filtered|Filtered charge windows"
    r"|Previous plan best metric|significantly better|less fragmented|Rate thresholds"
)
LIVE_RUN_LABEL_RE = re.compile(r"PredBat - update at (\S+ \d\d:\d\d)")
REPLAY_RUN_LABEL_RE = re.compile(r"Replay of run at (\S+ \d\d:\d\d)")
LOG_STAMP_RE = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+: ")


# A prediction summary line for the plan (base/best and their PV10/PV90 scenarios, not the savings report's "yesterday"):
# which prediction, then its final SoC, metric, keep, minimum SoC and the load and PV totals
PREDICT_RE = re.compile(r"predict ((?:base|best)\w*) end_record .*?, final soc ([-0-9.]+)kWh, metric ([-0-9.]+)p, metric_keep ([-0-9.]+)kWh, min_soc ([-0-9.]+)kWh .*?, load ([-0-9.]+)kWh, PV ([-0-9.]+)kWh")


def labelled_runs(lines, replay=False):
    """Yield (run label, line) for each line inside a run, or (label, None) as each run starts.

    A live log's runs start at "PredBat - update", a replay's own log's at "Replay of run at". Repeated run times
    are numbered (#2, #3) so the two line up, and the midnight run stops at the tariff comparison, as none of
    that is the live plan.
    """
    marker = REPLAY_RUN_LABEL_RE if replay else LIVE_RUN_LABEL_RE
    seen = {}
    current = None
    for line in lines:
        found = marker.search(line)
        if found:
            label = found.group(1)
            seen[label] = seen.get(label, 0) + 1
            current = label if seen[label] == 1 else "{} #{}".format(label, seen[label])
            yield current, None
        elif current is not None and COMPARE_RE.search(line):
            current = None
        elif current is not None:
            yield current, line


def plan_trace(lines, replay=False):
    """Cut log lines into runs and keep each run's plan lines, without timestamps, as {run label: [lines]}."""
    trace = {}
    for label, line in labelled_runs(lines, replay):
        if line is None:
            trace[label] = []
        elif TRACE_RE.search(line):
            trace[label].append(LOG_STAMP_RE.sub("", line.rstrip("\n")))
    return trace


def plan_metrics(lines, replay=False):
    """Return each run's prediction summaries as {run label: {prediction: {soc, metric, keep, min_soc, load, pv}}}.

    The last summary of each prediction in a run is kept: a live re-plan prints the plan in force first and then
    the new plan, and the replay prints only the new plan.
    """
    metrics = {}
    for label, line in labelled_runs(lines, replay):
        if line is None:
            metrics[label] = {}
            continue
        found = PREDICT_RE.search(line)
        if found:
            metrics[label][found.group(1)] = dict(zip(("soc", "metric", "keep", "min_soc", "load", "pv"), (float(value) for value in found.groups()[1:])))
    return metrics


def capture_log(my_predbat, lines):
    """Make my_predbat.log keep each line, with a timestamp in the live log's format, as well as logging it."""
    original = type(my_predbat).log

    def log(message, *args, **kwargs):
        """Keep the line, then log as normal."""
        lines.append("{}: {}".format(datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f"), message))
        return original(my_predbat, message, *args, **kwargs)

    my_predbat.log = log


def window_records(windows):
    """Windows as dicts with clock times (HH:MM, +Nd for later days), for the JSON output; None stays None."""
    if windows is None:
        return None
    return [{"start": minute_label(start), "end": minute_label(end), "rate": rate, "percent": percent} for start, end, rate, percent in windows]


def compared(logged, replayed):
    """A live/replayed pair for the JSON output, with whether they match - None when either side has nothing to compare."""
    return {"live": logged, "replay": replayed, "same": None if logged is None or replayed is None else logged == replayed}


def replay_records(rows, live_lines, replay_lines, cluster_gap=30):
    """Turn a replay into JSON-ready records: one per run, then a summary.

    A run that matches is one short record (time, whether it re-planned, SoC); a run that differs also gives the
    logged and replayed plans (adopted, candidate, charge) that differ, the prediction summaries that differ, live
    against replay, and the first plan-trace line that differs - so the output stays small enough to read whole.
    Runs are matched to the live log by their "update at" label, numbered when repeated, as the round trip does.
    The summary counts the matches and groups the differing runs into clusters, splitting where cluster_gap
    minutes pass without one.
    """
    live_trace, live_metrics = plan_trace(live_lines), plan_metrics(live_lines)
    replay_trace, replay_metrics = plan_trace(replay_lines, replay=True), plan_metrics(replay_lines, replay=True)
    labels = [label for label, line in labelled_runs(replay_lines, replay=True) if line is None]
    records = []
    for row, label in zip(rows, labels):
        live_run, replay_run = live_metrics.get(label, {}), replay_metrics.get(label, {})
        metrics = {name: compared(live_run.get(name), replay_run.get(name)) for name in sorted(set(live_run) | set(replay_run))}
        first = None
        if row["replanned"] and replay_trace.get(label) and live_trace.get(label) != replay_trace.get(label):
            live_plan, replay_plan = live_trace.get(label) or [], replay_trace[label]
            index = next((n for n, (a, b) in enumerate(zip(live_plan, replay_plan)) if a != b), min(len(live_plan), len(replay_plan)))
            first = {"line": index, "live": live_plan[index] if index < len(live_plan) else None, "replay": replay_plan[index] if index < len(replay_plan) else None}
        plans = {
            "adopted": compared(window_records(row.get("logged")), window_records(row.get("replayed"))),
            "candidate": compared(window_records(row.get("logged_candidate")), window_records(row.get("replayed_candidate"))),
            "charge": compared(window_records(row.get("logged_charge")), window_records(row.get("replayed_charge"))),
        }
        record = {
            "label": label,
            "time": row["timestamp"],
            # Minutes from the yaml day's midnight, so they carry on past midnight
            "minute": row["minutes_now"],
            "replanned": row["replanned"],
            "soc_percent": row.get("soc_percent"),
        }
        if row.get("soc_sim_percent") is not None:
            record["soc_sim_percent"] = row["soc_sim_percent"]
        if row.get("after_version_change"):
            record["after_version_change"] = True
        differing_plans = {name: pair for name, pair in plans.items() if pair["same"] is False}
        differing_metrics = {name: pair for name, pair in metrics.items() if pair["same"] is False}
        record["differs"] = bool(first or differing_plans or differing_metrics)
        if record["differs"]:
            record.update(differing_plans)
            if differing_metrics:
                record["metrics"] = differing_metrics
            if first:
                record["first_difference"] = first
        record["_plans"] = plans
        records.append(record)

    clusters = []
    last = None
    for record in records:
        if not record["differs"]:
            continue
        when = datetime.fromisoformat(record["time"])
        if clusters and (when - last).total_seconds() <= cluster_gap * 60:
            clusters[-1].update(end=record["time"], runs=clusters[-1]["runs"] + 1)
        else:
            clusters.append({"start": record["time"], "end": record["time"], "runs": 1, "first_difference": record.get("first_difference")})
        last = when

    def counts(name):
        """How many re-plans compared that plan, and how many matched."""
        pairs = [record["_plans"][name]["same"] for record in records if record["replanned"] and record["_plans"][name]["same"] is not None and not record.get("after_version_change")]
        return {"compared": len(pairs), "identical": sum(pairs)}

    sims = [(record["soc_percent"], record["soc_sim_percent"]) for record in records if record.get("soc_sim_percent") is not None and record["soc_percent"] is not None]
    summary = {
        "runs": len(records),
        "adopted": counts("adopted"),
        "candidate": counts("candidate"),
        "metrics_differ": sum(1 for record in records if "metrics" in record),
        "clusters": clusters,
        "soc_rms_percent": round(math.sqrt(sum((a - b) ** 2 for a, b in sims) / len(sims)), 2) if sims else None,
    }
    for record in records:
        del record["_plans"]
    return records + [summary]


def write_replay_json(filename, rows, live_lines, replay_lines, meta):
    """Write a replay as one JSON document, one element per line: what was replayed and how, the summary, then the runs.

    The summary comes before the runs so a reader can stop after it when nothing differs.
    """
    records = replay_records(rows, live_lines, replay_lines)
    document = {"meta": meta, "summary": records[-1], "runs": records[:-1]}
    with open(filename, "w") as handle:
        json.dump(document, handle, indent=1)
        handle.write("\n")


def trace_differences(live, replayed):
    """Return the replayed runs whose plan lines differ from the live log's, as [(label, live lines, replayed lines)]."""
    return [(label, live.get(label), lines) for label, lines in replayed.items() if lines and live.get(label) != lines]


def first_window(windows):
    """Return the first window as a short string, or '-' if there is none."""
    if not windows:
        return "-"
    return "{}-{} @{:g}%".format(minute_label(windows[0][0]), minute_label(windows[0][1]), windows[0][3])


def format_row(row):
    """Format one replanned row: time, logged first window, replayed first window and whether the lists match."""
    adopted = "same" if row["logged"] == row["replayed"] else "DIFF"
    candidate = "same" if row.get("logged_candidate") == row.get("replayed_candidate") else "DIFF"
    return "{} adopted: logged {:<26} replay {:<26} {}   candidate {}".format(row["time"], first_window(row["logged"]), first_window(row["replayed"]), adopted, candidate)


def car_slots_now(my_predbat, offset):
    """The first car's planned charging slots as (start, end) minutes from the yaml day's midnight."""
    slots = (my_predbat.car_charging_slots or [[]])[0] if my_predbat.num_cars else []
    return [(slot["start"] + offset, slot["end"] + offset) for slot in slots or []]


# The web plan's state for a slot, and its colour there (output.py), plus the car hold
PLAN_STATES = {
    "Chrg": "#3AEE85",
    "HoldChrg": "#34DBEB",
    "FrzChrg": "#C8C8C8",
    "Exp": "#FFD000",
    "HoldExp": "#FFF09A",
    "FrzExp": "#8C8C8C",
    "Car": "#B48CE6",
}


def plan_state_now(charge_windows, export_windows, minutes_now, soc_percent, reserve_percent, car_slots):
    """The plan's state at minutes_now, by the web plan's rules: an export instruction wins, then a charge
    instruction, then a car slot (the battery is held while the car charges); None for plain demand.

    Window percents are as window_as_text logs them: an export window's target (99 = Freeze Export, 100 =
    idle), a charge window's limit (0 = off, the reserve = Freeze Charge, at or below the SoC = hold).
    """
    for start, end, _rate, percent in export_windows or []:
        if start <= minutes_now < end and percent < 100:
            if percent >= 99:
                return "FrzExp"
            return "HoldExp" if percent > soc_percent else "Exp"
    for start, end, _rate, percent in charge_windows or []:
        if start <= minutes_now < end and percent > 0:
            if percent == reserve_percent:
                return "FrzChrg"
            return "HoldChrg" if percent <= soc_percent else "Chrg"
    for start, end in car_slots or []:
        if start <= minutes_now < end:
            return "Car"
    return None


def chart_replay(rows, filename, title="Replay"):
    """Chart a replay as a PNG: actual SoC against each plan's export target, and a timeline of what each plan said.

    The live plan (from the log) and the replayed plan are each carried forward between re-plans, so every run
    shows the plan in force at that moment. The target is the SoC the first forced-export window aims for,
    on the same % scale as the SoC itself. The timeline gives each plan's state at each run in the web plan's
    terms (charge, hold, freeze, export, car), and the car's planned charging. Uses the Agg backend so it never
    opens a window.
    """
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch

    colours = {"Live (log)": "#2a78d6", "Replay": "#eb6834"}
    ink, muted, grid = "#0b0b0b", "#52514e", "#e6e5e1"
    times = [row["minutes_now"] / 60.0 for row in rows]
    # Each run's state lasts until the next run
    widths = [later - now for now, later in zip(times, times[1:])] + [(times[1] - times[0]) if len(times) > 1 else 5 / 60.0]

    # Carry each plan forward from its last re-plan
    carried = {name: (None, None) for name in colours}
    states = {name: [] for name in colours}
    targets = {name: [] for name in colours}
    for row in rows:
        if row["replanned"] and row["logged"] is not None:
            carried["Live (log)"] = (row["logged"], row.get("logged_charge"))
            carried["Replay"] = (row["replayed"], row.get("replayed_charge"))
        for name in colours:
            export_windows, charge_windows = carried[name]
            soc = row["soc_percent"]
            if name == "Replay" and row.get("soc_sim_percent") is not None:
                soc = row["soc_sim_percent"]
            states[name].append(plan_state_now(charge_windows, export_windows, row["minutes_now"], soc, row.get("reserve_percent"), row.get("car_slots")))
            forced = [window for window in export_windows or [] if window[3] < 99]
            targets[name].append(forced[0][3] if forced else None)

    fig, (ax_soc, ax_mode) = plt.subplots(2, 1, figsize=(11, 7), sharex=True, gridspec_kw={"height_ratios": [3, 1.3]})
    fig.suptitle(title, color=ink, fontsize=13, x=0.06, ha="left")

    ax_soc.plot(times, [row["soc_percent"] for row in rows], color=ink, linewidth=2, label="Actual SoC (log)")
    if any(row.get("soc_sim_percent") is not None for row in rows):
        ax_soc.plot(times, [row.get("soc_sim_percent") for row in rows], color=colours["Replay"], linewidth=2, label="Replay simulated SoC")
    for name, colour in colours.items():
        ax_soc.step(times, [float("nan") if value is None else value for value in targets[name]], where="post", color=colour, linewidth=2, linestyle="--", label="{} export target".format(name))
    ax_soc.set_ylabel("Battery SoC (%)", color=muted)
    ax_soc.set_ylim(0, 105)
    ax_soc.legend(frameon=False, loc="lower left")

    # One lane per plan, plus the car's planned charging (the same logged input for both)
    lanes = [("Car slot", ["Car" if any(start <= row["minutes_now"] < end for start, end in row.get("car_slots") or []) else None for row in rows])]
    lanes += [(name, states[name]) for name in reversed(list(colours))]
    for lane, (_name, lane_states) in enumerate(lanes):
        for hour, width, state in zip(times, widths, lane_states):
            if state:
                ax_mode.add_patch(plt.Rectangle((hour, lane + 0.15), width, 0.7, facecolor=PLAN_STATES[state], edgecolor="none"))
    ax_mode.set_yticks([lane + 0.5 for lane in range(len(lanes))], [name for name, _states in lanes])
    ax_mode.set_ylim(0, len(lanes))
    ax_mode.set_ylabel("Plan says", color=muted)
    ax_mode.set_xlabel("Time of day (hour)", color=muted)
    # Hours count on from the yaml day's midnight, so a replay that crosses midnight wraps back to 0
    ax_mode.xaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda hour, _position: "{:g}".format(hour % 24)))
    used = [state for state in PLAN_STATES if any(state in lane_states for _name, lane_states in lanes)]
    ax_mode.legend(handles=[Patch(facecolor=PLAN_STATES[state], label=state) for state in used] + [Patch(facecolor="white", edgecolor=grid, label="Demand")], frameon=False, ncol=len(used) + 1, loc="upper center", bbox_to_anchor=(0.5, -0.32), fontsize=8)

    changes = [hour for row, hour in zip(rows, times) if row.get("after_version_change")]
    if changes:
        for axis in (ax_soc, ax_mode):
            axis.axvline(changes[0], color=muted, linestyle=":", linewidth=1.5)
        ax_soc.text(changes[0], 102, " version change", color=muted, fontsize=8, va="bottom")
    for axis in (ax_soc, ax_mode):
        axis.grid(True, color=grid, linewidth=0.8)
        axis.set_axisbelow(True)
        for side in ("top", "right"):
            axis.spines[side].set_visible(False)
        axis.tick_params(colors=muted)
    fig.tight_layout()
    fig.savefig(filename, dpi=110)
    plt.close(fig)


def soc_rms_error(rows):
    """Root-mean-square difference in SoC % between the replay's simulated battery and the log, or None when not simulating."""
    errors = [row["soc_sim_percent"] - row["soc_percent"] for row in rows if row.get("soc_sim_percent") is not None]
    if not errors:
        return None
    return math.sqrt(sum(error * error for error in errors) / len(errors))


def summarise(rows, logged="logged", replayed="replayed", after_version_change=False):
    """Return (compared, identical, same_first_start) counts for a replay.

    By default this compares the adopted plans; pass logged="logged_candidate", replayed="replayed_candidate" to
    compare the candidate plans each re-plan produced before deciding whether to adopt them. identical counts
    re-plans whose whole export window list matches the log; same_first_start is the looser count where only the
    first window's start agrees, which is the part that decides whether export is on now. Rows from a logged
    version change onwards are counted only when after_version_change is set, as they are not expected to match.
    """
    replanned = [row for row in rows if row["replanned"] and row.get(logged) is not None and row.get("after_version_change", False) == after_version_change]
    identical = [row for row in replanned if row[logged] == row[replayed]]
    same_start = [row for row in replanned if first_window(row[logged]).split("-")[0] == first_window(row[replayed]).split("-")[0]]
    return len(replanned), len(identical), len(same_start)
