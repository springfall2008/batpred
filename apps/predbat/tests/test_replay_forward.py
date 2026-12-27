# fmt: off
# pylint: disable=line-too-long
"""Unit tests for the forward replay of a Predbat log from a debug yaml (tests/replay_forward.py)."""

import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import tests.replay_forward as replay_forward_module

import pytz

from utils import MinuteArray
from tests.test_single_debug import apply_overrides
from battery_rate_grid import combine_rate_grid, forecast_grid_temperatures, learned_grid_from_log, learned_grid_to_log, rate_grid_curve
from tests.replay_forward import apply_logged_rate_grids, parse_windows, parse_log, shift_counter, set_export_window, summarise, first_window, plan_state_now, model_car_charging_now, rebuild_io_rates, run_soc, chart_replay, simulate_soc, add_gap_totals, pv_outcome_series, pv_outcome_notes, outcome_pv_kwh, outcome_filename, format_outcome_table, install_logged_load_divergence, remove_logged_load_divergence, soc_rms_error, version_change, apply_logged_load_forecast, apply_logged_pv_forecast, parse_log, parse_override, rescan_rate_stats, counter_gain, crosses_midnight, shift_cumulative, shift_windows, roll_over_midnight, apply_run, today_values, apply_logged_rates, apply_logged_load_exact, apply_logged_pv_exact, apply_logged_sessions, apply_logged_dispatch, replay_records, plan_metrics, write_replay_json, yaml_stand_in, run_gap

SAMPLE_LOG = """2026-10-01 08:30:00.575570: --------------- PredBat - update at 2026-10-01 08:30:00+01:00 with clock skew 0 minutes, minutes now 510
2026-10-01 08:30:00.577646: Predbat /config/github.py repository springfall2008/batpred version v9.3.3 currently running, latest version is v9.3.3, latest beta is v9.3.3
2026-10-01 08:30:02.135467: Current data so far today: load 5.74kWh, import 17.74kWh, export 4.57kWh, PV 0.21kWh
2026-10-01 08:30:02.324401: Today's load divergence 100.0%, in-day adjustment 92.66%, damping 0.95x, yesterday 88.64% today 100.0% blend 64.58%
2026-10-01 08:30:02.269308: Today's energy total net 13.17kWh, import 17.74kWh, export 4.57kWh, cost 66.82c, import 151.37c, export -84.54c, carbon 0.0kg
2026-10-01 08:30:02.366949: Inverter 0 SoC: 14.27kWh 85%, current charge rate 9200W, current discharge rate 9660W, current battery power -40W, current battery voltage 52.0V, grid power 6W, load power 506W, PV Power 558W
2026-10-01 08:30:02.468111: PV Forecast 44.6kWh and 10% Forecast 30.6kWh; PV cloud factor 0.2
2026-10-01 08:30:02.469744: Load divergence over 8.0 hours mean 363.79W, min 254.4W, max 748.8W, std dev 73.34W, divergence 10.08%
2026-10-01 08:30:02.467699: Best export window [ 01-10 08:35:00 - 01-10 12:30:00 @ 18.5c 51.0% ]
2026-10-01 08:30:03.627292: Best export window [ 01-10 09:00:00 - 01-10 09:30:00 @ 18.5c 100.0% ]
2026-10-01 08:30:04.419814: Export windows filtered [ 01-10 09:00:00 - 01-10 12:00:00 @ 18.5c 55.0%, 01-10 13:00:00 - 01-10 13:30:00 @ 18.5c 84.0% ]
2026-10-01 08:30:05.663044: Next export window will be: 2026-10-01 09:00:00+01:00 - 2026-10-01 12:01:00+01:00 at reserve (0, 55, 1.0)
2026-10-01 08:30:05.663103: Inverter 0 Adjust force export to True, change times from 00:00:00 - 00:00:00 to 09:00:00 - 12:01:00
2026-10-01 08:30:05.700000: Inverter 0 SoC: 14.20kWh 84%, current charge rate 9200W, current discharge rate 9660W, current battery power -40W, current battery voltage 52.0V, grid power 6W, load power 506W, PV Power 558W
2026-10-01 08:35:00.575570: --------------- PredBat - update at 2026-10-01 08:35:00+01:00 with clock skew 0 minutes, minutes now 515
2026-10-01 08:35:02.366949: Inverter 0 SoC: 13.92kWh 83%, current charge rate 9200W, current discharge rate 9660W, current battery power 4930W, current battery voltage 52.0V, grid power 6W, load power 412W, PV Power 570W
2026-10-01 08:40:00.575570: --------------- PredBat - update at 2026-10-01 08:40:00+01:00 with clock skew 0 minutes, minutes now 520
2026-10-01 08:40:01.000000: nothing the replay needs, so this run is dropped
"""


class FakeBat:
    """The few attributes set_export_window touches."""

    def __init__(self, rate_export=None):
        """Create the stand-in."""
        self.rate_export = rate_export
        self.export_window = None
        self.isExporting = None


def test_parse_windows():
    """A window_as_text string parses back into start, end, rate and percent."""
    windows = parse_windows("[ 01-10 09:00:00 - 01-10 12:00:00 @ 18.5c 55.0%, 01-10 23:55:00 - 02-10 00:00:00 @ 8.43c 0.0%, 02-10 06:00:00 - 02-10 07:00:00 @ 16.5c 60.0% ]", "01-10")
    if windows != [(540, 720, 18.5, 55.0), (1435, 1440, 8.43, 0.0), (1800, 1860, 16.5, 60.0)]:
        print("ERROR: parse_windows gave {}".format(windows))
        return 1
    if first_window(windows[2:]) != "06:00+1d-07:00+1d @60%":
        print("ERROR: a window tomorrow should be labelled as tomorrow: {}".format(first_window(windows[2:])))
        return 1
    if parse_windows("[  ]") != [] or first_window([]) != "-":
        print("ERROR: an empty window list should parse to nothing")
        return 1
    return 0


def test_parse_log():
    """Each update line starts a run, a run keeps what it logged, and one with no SoC is dropped."""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "predbat.log")
        with open(path, "w") as handle:
            handle.write(SAMPLE_LOG)
        runs = parse_log(path)
    if [run["minutes_now"] for run in runs] != [510, 515]:
        print("ERROR: expected runs at 510 and 515, got {}".format([run["minutes_now"] for run in runs]))
        return 1
    first, second = runs
    failed = 0
    if first["soc"] != ("14.27", "85", "-40") or first["today"] != ("5.74", "17.74", "4.57", "0.21"):
        print("ERROR: SoC or day counters parsed wrongly: {} {}".format(first["soc"], first["today"]))
        failed = 1
    if first["version"] != "v9.3.3":
        print("ERROR: version parsed wrongly: {}".format(first["version"]))
        failed = 1
    if first["cost"] != "66.82":
        print("ERROR: cost so far today parsed wrongly: {}".format(first["cost"]))
        failed = 1
    if first["inday"] != "92.66" or first["divergence"] != "10.08" or first["force"] != ("True", "09", "00", "12", "01"):
        print("ERROR: in-day adjustment, load divergence or force export parsed wrongly: {} {} {}".format(first["inday"], first["divergence"], first["force"]))
        failed = 1
    if parse_windows(first["filtered"], "01-10") != [(540, 720, 18.5, 55.0), (780, 810, 18.5, 84.0)]:
        print("ERROR: filtered windows parsed wrongly: {}".format(first["filtered"]))
        failed = 1
    if parse_windows(first["in_force"], "01-10") != [(515, 750, 18.5, 51.0)]:
        print("ERROR: the plan in force should be the run's first Best export window line: {}".format(first["in_force"]))
        failed = 1
    if first["next_limit"] != ("0", "55", "1.0"):
        print("ERROR: next export limit parsed wrongly: {}".format(first["next_limit"]))
        failed = 1
    if second["filtered"] is not None or second["force"] is not None:
        print("ERROR: a run that logged no re-plan should carry no windows")
        failed = 1
    return failed


def test_shift_counter():
    """Advancing a backwards cumulative history ramps the gap up to the new counter and ages the rest."""
    history = MinuteArray({0: 10.0, 1: 9.0, 2: 8.0}, 3)
    shifted = shift_counter(history, 2, 4.0)
    expected = [14.0, 12.0, 10.0, 9.0, 8.0]
    got = [shifted.get(key) for key in range(5)]
    if got != expected or len(shifted) != 5:
        print("ERROR: shift_counter gave {} expected {}".format(got, expected))
        return 1
    sparse = shift_counter({0: 3.0, 5: 1.0}, 2, 1.0)
    if sparse != {0: 4.0, 1: 3.5, 2: 3.0, 7: 1.0}:
        print("ERROR: a sparse dict history should shift its keys: {}".format(sparse))
        return 1
    if shift_counter(history, 0, 4.0) is not history:
        print("ERROR: a zero-minute shift should leave the history alone")
        return 1
    return 0


def test_set_export_window():
    """The log's force export line becomes the inverter's window, and a False clears it."""
    bat = FakeBat(rate_export={540: 18.5})
    set_export_window(bat, ("True", "09", "00", "12", "01"), 545, ("0", "55", "1.0"))
    if bat.export_window != [{"start": 540, "end": 721, "average": 18.5}] or not bat.isExporting or bat.export_limits != [(0, 55, 1.0)]:
        print("ERROR: window not set from the force export line: {} {}".format(bat.export_window, bat.isExporting))
        return 1
    set_export_window(bat, ("True", "09", "00", "12", "01"), 500)
    if bat.isExporting:
        print("ERROR: a window that has not started should not be exporting")
        return 1
    set_export_window(bat, ("True", "23", "00", "01", "00"), 1400)
    if bat.export_window[0]["end"] != 25 * 60:
        print("ERROR: a window crossing midnight should end the next day: {}".format(bat.export_window))
        return 1
    set_export_window(bat, ("False", "00", "00", "00", "00"), 545)
    if bat.export_window != [] or bat.isExporting or bat.export_limits != []:
        print("ERROR: force export False should clear the window")
        return 1
    return 0


def test_summarise():
    """Re-plans are counted as identical or as agreeing on the first window's start."""
    same = [(540, 720, 18.5, 55.0)]
    rows = [
        {"replanned": True, "logged": same, "replayed": same},
        {"replanned": True, "logged": same, "replayed": [(540, 720, 18.5, 60.0)]},
        {"replanned": True, "logged": same, "replayed": [(600, 720, 18.5, 55.0)]},
        {"replanned": False, "logged": None, "replayed": None},
    ]
    if summarise(rows) != (3, 1, 2):
        print("ERROR: summarise gave {} expected (3, 1, 2)".format(summarise(rows)))
        return 1
    rows.append({"replanned": True, "logged": same, "replayed": same, "after_version_change": True})
    if summarise(rows) != (3, 1, 2) or summarise(rows, after_version_change=True) != (1, 1, 1):
        print("ERROR: rows after a version change should be counted separately: {} {}".format(summarise(rows), summarise(rows, after_version_change=True)))
        return 1
    return 0


def test_plan_state_now():
    """The plan's state at a minute, by the web plan's rules: export instructions first, then charge, then a car slot."""
    exports = [(540, 600, 18.5, 40.0), (600, 660, 18.5, 99.0), (660, 720, 18.5, 100.0), (720, 780, 18.5, 90.0), (1800, 1860, 18.5, 30.0)]
    charges = [(0, 60, 7.6, 100.0), (60, 120, 7.6, 4.0), (120, 180, 7.6, 50.0), (180, 240, 7.6, 0.0), (660, 690, 7.6, 100.0)]
    car = [(240, 300)]
    # SoC 60%, reserve 4%; the last export window is tomorrow at 06:00, so it must not count at 06:00 today
    cases = [
        (30, "Chrg"),
        (90, "FrzChrg"),
        (150, "HoldChrg"),
        (200, None),
        (250, "Car"),
        (9 * 60, "Exp"),
        (10 * 60 + 30, "FrzExp"),
        (11 * 60 + 10, "Chrg"),
        (12 * 60 + 30, "HoldExp"),
        (6 * 60, None),
    ]
    for minute, expected in cases:
        got = plan_state_now(charges, exports, minute, 60, 4, car)
        if got != expected:
            print("ERROR: plan_state_now at minute {} gave {} expected {}".format(minute, got, expected))
            return 1
    if plan_state_now(None, None, 600, 60, 4, None) is not None:
        print("ERROR: no plan should mean plain demand")
        return 1
    return 0


def test_chart_replay():
    """A replay chart renders to a PNG without needing a display."""
    rows = [
        {"minutes_now": 540, "soc_percent": 80, "replanned": True, "logged": [(540, 600, 18.5, 40.0)], "replayed": [(570, 600, 18.5, 50.0)], "logged_charge": [], "replayed_charge": [(540, 570, 7.6, 100.0)], "reserve_percent": 4, "car_slots": [(540, 560)]},
        {"minutes_now": 545, "soc_percent": 78, "replanned": False, "logged": None, "replayed": None, "car_slots": [(540, 560)]},
        {"minutes_now": 550, "soc_percent": 75, "replanned": True, "logged": [(600, 660, 18.5, 99.0)], "replayed": [], "after_version_change": True},
    ]
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "replay.png")
        chart_replay(rows, path, title="test")
        with open(path, "rb") as handle:
            header = handle.read(8)
    if header != b"\x89PNG\r\n\x1a\n":
        print("ERROR: chart_replay did not write a PNG")
        return 1
    return 0


def test_simulate_soc(my_predbat):
    """simulate_soc steps the battery under the plan with the actual PV and load, and totals the gap's grid flows.

    With no plan the battery covers the load until it reaches reserve, then the grid does; surplus PV over a full
    battery is exported. The day counters the engine's own running totals start from must not reach the gap's.
    """
    if simulate_soc(my_predbat, 5.0, 0, 0.0, 1.0) != 5.0:
        print("ERROR: a zero-minute simulation should not move the SoC")
        return 1
    missing = object()
    keys = (
        "charge_limit_best",
        "charge_window_best",
        "export_window_best",
        "export_limits_best",
        "soc_max",
        "reserve",
        "pv_forecast_minute_step",
        "load_minutes_step",
        "inverter_limit",
        "export_limit",
        "cost_today_sofar",
        "export_today_now",
        "import_today_now",
        "rate_import",
        "rate_export",
    )
    saved = {key: getattr(my_predbat, key, missing) for key in keys}
    results = {}
    try:
        my_predbat.charge_limit_best, my_predbat.charge_window_best, my_predbat.export_window_best, my_predbat.export_limits_best = [], [], [], []
        my_predbat.soc_max = 10.0
        my_predbat.reserve = 0.5
        # The bare fixture has zero inverter and export limits, which would stop the battery discharging or exporting at all
        my_predbat.inverter_limit = 5000 / 60000.0
        my_predbat.export_limit = 5000 / 60000.0
        my_predbat.pv_forecast_minute_step = {}
        my_predbat.load_minutes_step = {}
        # Day counters already under way, which the gap's totals must not include
        my_predbat.cost_today_sofar = 123.0
        my_predbat.export_today_now = 7.0
        my_predbat.import_today_now = 9.0
        my_predbat.rate_import = {minute: 20.0 for minute in range(0, 3 * 24 * 60)}
        my_predbat.rate_export = {minute: 15.0 for minute in range(0, 3 * 24 * 60)}
        # (start SoC, PV kWh, load kWh) over 30 minutes
        for name, start, pv, load in (("covered", 5.0, 0.0, 1.0), ("import", 0.5, 0.0, 1.0), ("export", 10.0, 2.0, 0.0)):
            totals = {}
            soc = simulate_soc(my_predbat, start, 30, pv, load, totals=totals)
            results[name] = (soc, totals, simulate_soc(my_predbat, start, 30, pv, load))
    finally:
        # Restore exactly, removing what the fixture did not have, so no later test sees this one's state
        for key, value in saved.items():
            if value is missing:
                delattr(my_predbat, key)
            else:
                setattr(my_predbat, key, value)
    failed = 0
    for name, (soc, totals, soc_plain) in results.items():
        if soc_plain != soc:
            print("ERROR: asking for totals changed the simulated SoC for the {} gap, {} against {}".format(name, soc, soc_plain))
            failed += 1
    soc, totals, _ = results["covered"]
    # 1 kWh of load drawn from the battery, divided by the discharge loss, so a little over 1 kWh
    if not (3.8 <= soc <= 4.0):
        print("ERROR: simulate_soc gave {} for 1 kWh of load from 5 kWh, expected a little under 4".format(soc))
        failed += 1
    # The battery covers the load, so the gap itself imports, exports and costs nothing, whatever the day counters say
    if set(totals) - {"cost", "import", "export"} or any(abs(value) > 0.01 for value in totals.values()):
        print("ERROR: simulate_soc totals {} for a gap the battery covers, expected zero cost, import and export".format(totals))
        failed += 1
    soc, totals, _ = results["import"]
    # The battery is at reserve, so the grid supplies the 1 kWh, at 20p
    if abs(totals.get("import", 0) - 1.0) > 0.02 or abs(totals.get("cost", 0) - 20.0) > 0.4 or totals.get("export", 0) > 0.001:
        print("ERROR: simulate_soc totals {} for 1 kWh of load with the battery at reserve, expected about 1 kWh imported for about 20p".format(totals))
        failed += 1
    soc, totals, _ = results["export"]
    # The battery is full, so the 2 kWh of PV goes out at 15p (less any inverter loss)
    if not (1.8 <= totals.get("export", 0) <= 2.0) or abs(totals.get("cost", 0) + 15.0 * totals.get("export", 0)) > 0.01 or totals.get("import", 0) > 0.001:
        print("ERROR: simulate_soc totals {} for 2 kWh of PV over a full battery, expected about 2 kWh exported at 15p".format(totals))
        failed += 1
    return failed


def test_add_gap_totals():
    """Only the gap's steps count, import and export are split by the grid power's sign, and each is priced at its own minute's rate."""
    # kW per 5-minute step: import 1.2 kW, export 0.6 kW, then a step past the gap that must not count
    grid_power = {"t0": 1.2, "t1": -0.6, "t2": 9.0}
    rate_import = {600: 20.0, 605: 30.0}
    rate_export = {600: 10.0, 605: 15.0}
    totals = {"cost": 1.0}
    add_gap_totals(totals, grid_power, 2, 600, rate_import, rate_export)
    expected = {"import": 0.1, "export": 0.05, "cost": 1.0 + 0.1 * 20.0 - 0.05 * 15.0}
    if set(totals) != set(expected) or any(abs(totals[key] - value) > 1e-9 for key, value in expected.items()):
        print("ERROR: add_gap_totals gave {}, expected {}".format(totals, expected))
        return 1
    return 0


def test_pv_outcome_helpers(my_predbat):
    """The outcome's PV series, its total over a gap, output filenames and the comparison table."""
    failed = 0
    saved = (my_predbat.pv_forecast_minute, my_predbat.pv_forecast_minute10, my_predbat.pv_forecast_minute90)
    try:
        my_predbat.pv_forecast_minute = {0: 0.05, 1: 0.05}
        my_predbat.pv_forecast_minute10 = {0: 0.01, 1: 0.02}
        my_predbat.pv_forecast_minute90 = {0: 0.1, 1: 0.1}
        if pv_outcome_series(my_predbat, "actual") is not None or pv_outcome_series(my_predbat, None) is not None:
            print("ERROR: the actual outcome should keep the logged PV (no series)")
            failed += 1
        series = pv_outcome_series(my_predbat, "pv10")
        if series != {0: 0.01, 1: 0.02} or series is my_predbat.pv_forecast_minute10:
            print("ERROR: pv_outcome_series should copy the PV10 forecast, got {}".format(series))
            failed += 1
        if pv_outcome_series(my_predbat, "pv90") != {0: 0.1, 1: 0.1} or pv_outcome_series(my_predbat, "pv50") != {0: 0.05, 1: 0.05}:
            print("ERROR: pv_outcome_series picked the wrong forecast for pv50 or pv90")
            failed += 1
        try:
            pv_outcome_series(my_predbat, "pv75")
            print("ERROR: an unknown PV outcome should be refused")
            failed += 1
        except ValueError:
            pass
        if pv_outcome_notes(my_predbat, "pv10", pv_outcome_series(my_predbat, "pv10"), 1):
            print("ERROR: a forecast that covers the replay should give no notes")
            failed += 1
        if not any("ends at 00:01" in note for note in pv_outcome_notes(my_predbat, "pv10", pv_outcome_series(my_predbat, "pv10"), 600)):
            print("ERROR: a replay past the forecast's end should say so")
            failed += 1
        # An older dump with no p90 falls back to p50, as live does, and says so
        my_predbat.pv_forecast_minute90 = {}
        series = pv_outcome_series(my_predbat, "pv90")
        notes = pv_outcome_notes(my_predbat, "pv90", series, 1)
        if series != {0: 0.05, 1: 0.05} or not any("no separate PV90" in note for note in notes):
            print("ERROR: a dump with no PV90 should fall back to PV50 with a note, got {} and {}".format(series, notes))
            failed += 1
        my_predbat.pv_forecast_minute10 = {}
        # Past the replay's end too, so only the no-forecast note should appear, not a misleading "ends at" one
        notes = pv_outcome_notes(my_predbat, "pv10", pv_outcome_series(my_predbat, "pv10"), 600)
        if len(notes) != 1 or "no pv10 PV forecast" not in notes[0]:
            print("ERROR: an outcome with no forecast should give just the note that it feeds no PV, got {}".format(notes))
            failed += 1
    finally:
        my_predbat.pv_forecast_minute, my_predbat.pv_forecast_minute10, my_predbat.pv_forecast_minute90 = saved
    if abs(outcome_pv_kwh({600: 0.5, 601: 0.25, 650: 9.0}, 600, 5) - 0.75) > 1e-9:
        print("ERROR: outcome_pv_kwh should total only the gap's minutes")
        failed += 1
    if outcome_filename("out/replay.json", "pv10") != "out/replay_pv10.json" or outcome_filename("replay.png", None) != "replay.png":
        print("ERROR: outcome_filename gave {} / {}".format(outcome_filename("out/replay.json", "pv10"), outcome_filename("replay.png", None)))
        failed += 1
    summary = {"until": "16:00", "cost_p": -69.4, "import_kwh": 0.94, "export_kwh": 4.46, "pv_kwh": 4.82, "end_soc_kwh": 5.09, "end_value_p": 68.0, "cost_less_end_value_p": -137.4}
    table = format_outcome_table([("pv10", summary)])
    if len(table) != 4 or not table[2].startswith("pv10") or "-137.4" not in table[2] or table[3] != "until 16:00":
        print("ERROR: format_outcome_table gave {}".format(table))
        failed += 1
    return failed


def test_logged_load_divergence(my_predbat):
    """While installed, the logged divergence replaces the computed one; removing it restores the instance."""
    enabled = my_predbat.metric_load_divergence_enable
    try:
        install_logged_load_divergence(my_predbat)
        my_predbat.replay_load_divergence = 0.16
        my_predbat.metric_load_divergence_enable = True
        if my_predbat.get_load_divergence(0, {}) != 0.16:
            print("ERROR: the logged load divergence was not used")
            return 1
        my_predbat.metric_load_divergence_enable = False
        if my_predbat.get_load_divergence(0, {}) is not None:
            print("ERROR: a disabled load divergence should still read as None")
            return 1
    finally:
        remove_logged_load_divergence(my_predbat)
        my_predbat.metric_load_divergence_enable = enabled
    if "get_load_divergence" in my_predbat.__dict__ or "replay_load_divergence" in my_predbat.__dict__:
        print("ERROR: removing the override left state on the instance")
        return 1
    return 0


def test_soc_rms_error():
    """The RMS SoC error compares simulated and logged SoC, and is None when nothing was simulated."""
    rows = [{"soc_percent": 50, "soc_sim_percent": 53}, {"soc_percent": 60, "soc_sim_percent": 56}, {"soc_percent": 70, "soc_sim_percent": None}]
    if abs(soc_rms_error(rows) - (12.5 ** 0.5)) > 1e-9 or soc_rms_error([{"soc_percent": 1}]) is not None:
        print("ERROR: soc_rms_error gave {}".format(soc_rms_error(rows)))
        return 1
    return 0


def test_version_change():
    """The first run logging a different version is found; runs without a version line are skipped over."""
    runs = [{"version": "v9.3.1"}, {}, {"version": "v9.3.1"}, {"version": "v9.3.3"}, {"version": "v9.3.3"}]
    if version_change(runs) != (3, "v9.3.1", "v9.3.3") or version_change(runs[:3]) is not None:
        print("ERROR: version_change gave {}".format(version_change(runs)))
        return 1
    return 0


class InputBat:
    """The forecast attributes the replay-input helpers replace."""

    def __init__(self):
        """Start with a flat 0.1 kWh per 5 minutes load forecast and a flat PV forecast."""
        self.load_forecast = {minute: minute / 50.0 for minute in range(0, 24 * 60)}
        self.pv_forecast_minute = {minute: 0.01 for minute in range(24 * 60)}
        self.pv_forecast_minute10 = dict(self.pv_forecast_minute)
        self.pv_forecast_minute90 = dict(self.pv_forecast_minute)


def test_replay_inputs():
    """Logged load and PV forecasts are parsed and replace the replay's own from the logged start onwards."""
    lines = """2026-10-01 09:05:00.000000: --------------- PredBat - update at 2026-10-01 09:05:00+01:00 with clock skew 0 minutes, minutes now 545
2026-10-01 09:05:01.000000: Inverter 0 SoC: 10.0kWh 60%, current charge rate 9200W, current discharge rate 9660W, current battery power 0W
2026-10-01 09:05:01.100000: Replay input: PV forecast changed, 30-minute kWh from 09:00 p50 [1.5, 3.0] p10 [0.6, 1.2] p90 []
2026-10-01 09:05:01.200000: Replay input: load forecast, 5-minute Wh from 09:05 [200, 50]
"""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "predbat.log")
        with open(path, "w") as handle:
            handle.write(lines)
        run = parse_log(path)[0]
    bat = InputBat()
    apply_logged_load_forecast(bat, run["load_input"])
    apply_logged_pv_forecast(bat, run["pv_input"])
    failed = 0
    # Forecast at 09:05 was 10.9 kWh cumulative; the log adds 0.2 then 0.05
    if abs(bat.load_forecast[545] - 10.9) > 1e-9 or abs(bat.load_forecast[550] - 11.1) > 1e-9 or abs(bat.load_forecast[555] - 11.15) > 1e-9 or bat.load_forecast[100] != 2.0:
        print("ERROR: logged load forecast applied wrongly: {} {} {}".format(bat.load_forecast[545], bat.load_forecast[550], bat.load_forecast[555]))
        failed = 1
    if abs(bat.pv_forecast_minute[545] - 0.05) > 1e-9 or abs(bat.pv_forecast_minute[575] - 0.1) > 1e-9 or bat.pv_forecast_minute[700] != 0.01:
        print("ERROR: logged PV forecast applied wrongly")
        failed = 1
    if bat.pv_forecast_minute90[545] != 0.01:
        print("ERROR: an empty logged series should leave that forecast alone")
        failed = 1
    return failed


def test_parse_override():
    """Overrides read numbers and booleans as such, and anything else as text."""
    cases = [("pv_metric90_weight=0.25", ("pv_metric90_weight", 0.25)), ("forecast_hours=30", ("forecast_hours", 30)), ("calculate_pv90_plan=False", ("calculate_pv90_plan", False)), ("mode=eco", ("mode", "eco"))]
    for text, expected in cases:
        if parse_override(text) != expected:
            print("ERROR: parse_override({}) gave {}".format(text, parse_override(text)))
            return 1
    try:
        parse_override("missing-equals")
    except ValueError:
        return 0
    print("ERROR: an override without = should be rejected")
    return 1


def test_apply_overrides(my_predbat):
    """An override sets a known setting; an unknown name is rejected rather than silently creating an attribute."""
    saved = my_predbat.pv_metric90_weight
    try:
        apply_overrides(my_predbat, {"pv_metric90_weight": 0.25})
        if my_predbat.pv_metric90_weight != 0.25:
            print("ERROR: the override was not applied")
            return 1
        try:
            apply_overrides(my_predbat, {"no_such_setting": 1})
        except ValueError:
            return 0
        print("ERROR: an unknown setting should be rejected")
        return 1
    finally:
        my_predbat.pv_metric90_weight = saved


RATE_STATS_KEYS = (
    "minutes_now",
    "forecast_minutes",
    "rate_import",
    "rate_import_base",
    "rate_export",
    "rate_export_base",
    "rate_min",
    "rate_max",
    "rate_average",
    "rate_min_minute",
    "rate_max_minute",
    "rate_min_forward",
    "rate_min_base",
    "rate_max_base",
    "rate_export_min",
    "rate_export_max",
    "rate_export_average",
    "rate_export_min_minute",
    "rate_export_max_minute",
    "rate_export_max_forward",
    "rate_export_min_base",
    "rate_import_saving_minutes",
    "rate_import_pre_saving",
)


def test_rescan_rate_stats(my_predbat):
    """The rate stats are taken from now, so a passed import peak and export high drop out of them as the clock moves."""
    missing = object()
    saved = {key: getattr(my_predbat, key, missing) for key in RATE_STATS_KEYS}
    try:
        my_predbat.forecast_minutes = 24 * 60
        # Import 10p with a 30p peak 04:00-05:00; export 5p with a 20p high at the same time
        import_rates = {minute: 30.0 if 240 <= minute < 300 else 10.0 for minute in range(3 * 24 * 60)}
        export_rates = {minute: 20.0 if 240 <= minute < 300 else 5.0 for minute in range(3 * 24 * 60)}
        my_predbat.rate_import, my_predbat.rate_import_base = import_rates, dict(import_rates)
        my_predbat.rate_export, my_predbat.rate_export_base = export_rates, dict(export_rates)
        # A 0p free session 10:00-11:00 on the 10p tariff: the forward minimum is what refilling costs, so it leaves it out
        session = set(range(600, 660))
        my_predbat.rate_import = {minute: 0.0 if minute in session else rate for minute, rate in import_rates.items()}
        my_predbat.rate_import_saving_minutes = session
        my_predbat.rate_import_pre_saving = {minute: 10.0 for minute in session}
        my_predbat.minutes_now = 0
        rescan_rate_stats(my_predbat)
        before = (my_predbat.rate_max, my_predbat.rate_max_base, my_predbat.rate_export_max, my_predbat.rate_export_max_forward[0])
        my_predbat.minutes_now = 360
        rescan_rate_stats(my_predbat)
        after = (my_predbat.rate_max, my_predbat.rate_max_base, my_predbat.rate_export_max, my_predbat.rate_export_max_forward[360])
        forward_min = my_predbat.rate_min_forward[360]
    finally:
        for key, value in saved.items():
            if value is missing:
                delattr(my_predbat, key)
            else:
                setattr(my_predbat, key, value)
    if before != (30.0, 30.0, 20.0, 20.0):
        print("ERROR: before the peak the stats should include it: {}".format(before))
        return 1
    if after != (10.0, 10.0, 5.0, 5.0) or forward_min != 10.0:
        print("ERROR: after the peak the stats should not include it, nor the free session the forward min: {} forward min {}".format(after, forward_min))
        return 1
    return 0


MIDNIGHT_LOG = """2026-10-03 23:55:00.000000: --------------- PredBat - update at 2026-10-03 23:55:00+01:00 with clock skew 0 minutes, minutes now 1435
2026-10-03 23:55:01.000000: Current data so far today: load 6.64kWh, import 17.07kWh, export 14.88kWh, PV 3.99kWh
2026-10-03 23:55:01.100000: Inverter 0 SoC: 4.05kWh 22%, current charge rate 5500W, current discharge rate 5500W, current battery power 5506W
2026-10-04 00:00:00.000000: --------------- PredBat - update at 2026-10-04 00:00:00+01:00 with clock skew 0 minutes, minutes now 0
2026-10-04 00:00:01.000000: Current data so far today: load 0.0kWh, import 0.0kWh, export 0.0kWh, PV 0.0kWh
2026-10-04 00:00:01.100000: Inverter 0 SoC: 3.56kWh 20%, current charge rate 5500W, current discharge rate 5500W, current battery power 5505W
2026-10-04 00:00:02.000000: Export windows filtered [ 04-10 00:25:00 - 04-10 00:30:00 @ 16.16p 24.0% ]
2026-10-04 00:00:03.000000: Inverter 0 SoC: 3.53kWh 20%, current charge rate 5500W, current discharge rate 5500W, current battery power 5505W
2026-10-04 00:00:04.000000: Starting comparison of tariffs
2026-10-04 00:01:00.000000: Current data so far today: load 9.9kWh, import 9.9kWh, export 9.9kWh, PV 9.9kWh
2026-10-04 00:01:01.000000: Export windows filtered [ 04-10 17:00:00 - 04-10 19:00:00 @ 29.0p 21.0% ]
"""


def test_parse_log_midnight():
    """A run keeps the SoC it planned from, and nothing logged by the midnight tariff comparison."""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "predbat.log")
        with open(path, "w") as handle:
            handle.write(MIDNIGHT_LOG)
        runs = parse_log(path)
    midnight = runs[1]
    failed = 0
    if midnight["soc"][0] != "3.56":
        print("ERROR: the SoC logged before the plan should be kept, got {}".format(midnight["soc"]))
        failed = 1
    if midnight["today"] != ("0.0", "0.0", "0.0", "0.0") or parse_windows(midnight["filtered"], "04-10") != [(25, 30, 16.16, 24.0)]:
        print("ERROR: the tariff comparison overwrote the run's own plan: {} {}".format(midnight["today"], midnight["filtered"]))
        failed = 1
    return failed


def test_counter_gain():
    """A day counter's gain is the difference, the reading itself across midnight, and nothing for a dip within a day."""
    if counter_gain("6.64", "6.61") != 6.64 - 6.61 or counter_gain("0.47", "6.64", new_day=True) != 0.47 or counter_gain(1.0, 1.0) != 0.0:
        print("ERROR: counter_gain gave {} {}".format(counter_gain("6.64", "6.61"), counter_gain("0.47", "6.64", new_day=True)))
        return 1
    if counter_gain("6.60", "6.64") != 0.0:
        print("ERROR: a dip within a day should count as no gain, got {}".format(counter_gain("6.60", "6.64")))
        return 1
    if not crosses_midnight({"time": "2026-10-03 23:55:00+01:00"}, {"time": "2026-10-04 00:00:00+01:00"}) or crosses_midnight({"time": "2026-10-04 00:00:00+01:00"}, {"time": "2026-10-04 00:05:00+01:00"}):
        print("ERROR: crosses_midnight should compare the runs' dates")
        return 1
    return 0


def test_shift_day_series():
    """Cumulative series restart from the new midnight; windows move back a day without touching the originals."""
    failed = 0
    shifted = shift_cumulative({0: 0.0, 1430: 9.5, 1440: 10.0, 1445: 10.25}, 1440)
    if shifted != {-1440: -10.0, -10: -0.5, 0: 0.0, 5: 0.25}:
        print("ERROR: shift_cumulative gave {}".format(shifted))
        failed = 1
    windows = [{"start": 1410, "end": 1440, "start_orig": 1380, "average": 7.62}]
    moved = shift_windows(windows, 1440)
    if moved != [{"start": -30, "end": 0, "start_orig": -60, "average": 7.62}] or windows[0]["start"] != 1410:
        print("ERROR: shift_windows gave {} and left {}".format(moved, windows))
        failed = 1
    return failed


def test_roll_over_midnight():
    """Rolling over moves the minute-keyed state back a day, advances midnight and leaves the plan's own timestamp alone."""
    bat = SimpleNamespace(
        rate_import={1435: 7.62, 1440: 7.62, 2880: 30.0},
        rate_import_saving_minutes={1500},
        rate_import_pre_saving={1500: 31.16},
        pv_forecast_minute={1500: 0.01},
        manual_charge_times=[1470],
        load_forecast={0: 0.0, 1440: 10.0, 1445: 10.25},
        load_forecast_array=[{1440: 10.0, 1450: 10.5}],
        charge_window_best=[{"start": 1470, "end": 1770, "average": 7.62}],
        car_charging_slots=[[{"start": 1500, "end": 1530, "kwh": 2.0}]],
        midnight_utc=datetime(2026, 10, 3, tzinfo=timezone.utc),
        minutes_now=1435,
        plan_last_updated_minutes=1430,
    )
    roll_over_midnight(bat)
    failed = 0
    if bat.rate_import != {-5: 7.62, 0: 7.62, 1440: 30.0} or bat.pv_forecast_minute != {60: 0.01} or bat.manual_charge_times != [30]:
        print("ERROR: minute-keyed state not moved back a day: {} {} {}".format(bat.rate_import, bat.pv_forecast_minute, bat.manual_charge_times))
        failed = 1
    if bat.rate_import_saving_minutes != {60} or bat.rate_import_pre_saving != {60: 31.16}:
        print("ERROR: session minutes and pre-session rates not moved back a day: {} {}".format(bat.rate_import_saving_minutes, bat.rate_import_pre_saving))
        failed = 1
    if bat.load_forecast[5] != 0.25 or bat.load_forecast_array != [{0: 0.0, 10: 0.5}]:
        print("ERROR: the load forecast should count from the new midnight: {} {}".format(bat.load_forecast, bat.load_forecast_array))
        failed = 1
    if bat.charge_window_best[0]["start"] != 30 or bat.car_charging_slots[0][0]["end"] != 90:
        print("ERROR: windows not moved back a day: {} {}".format(bat.charge_window_best, bat.car_charging_slots))
        failed = 1
    if bat.midnight_utc != datetime(2026, 10, 4, tzinfo=timezone.utc) or bat.minutes_now != -5 or bat.plan_last_updated_minutes != 1430:
        print("ERROR: clock state wrong after the roll over: {} {} {}".format(bat.midnight_utc, bat.minutes_now, bat.plan_last_updated_minutes))
        failed = 1
    return failed


def test_set_export_window_after_midnight():
    """A window over midnight seen just after midnight started yesterday, so it is running now."""
    bat = FakeBat(rate_export={-15: 16.68})
    set_export_window(bat, ("True", "23", "45", "00", "01"), 0)
    if bat.export_window != [{"start": -15, "end": 1, "average": 16.68}] or not bat.isExporting:
        print("ERROR: a window over midnight seen after midnight should have started yesterday: {} {}".format(bat.export_window, bat.isExporting))
        return 1
    return 0


INVALID_LOG = """2026-10-04 04:01:03.000000: --------------- PredBat - update at 2026-10-04 04:00:00+01:00 with clock skew 0 minutes, minutes now 240
2026-10-04 04:01:18.000000: Inverter 0 SoC: 18.08kWh 100%, current charge rate 5500W, current discharge rate 5500W, current battery power 159W
2026-10-04 04:01:20.198077: Will recompute the plan as it is invalid
2026-10-04 04:01:20.198100: Recompute, previous plan is invalid...
2026-10-04 04:01:20.203586: Best export window [ 04-10 04:00:00 - 04-10 04:30:00 @ 14.95p 100.0% ]
2026-10-04 04:01:21.000000: Export windows filtered [ 04-10 06:00:00 - 04-10 07:00:00 @ 15.8p 63.0% ]
2026-10-04 12:05:16.706970: --------------- PredBat - update at 2026-10-04 12:05:00+01:00 with clock skew 0 minutes, minutes now 725
2026-10-04 12:05:16.800000: Inverter 0 SoC: 16.20kWh 90%, current charge rate 5500W, current discharge rate 5500W, current battery power 159W
2026-10-04 12:05:16.900000: Sensor changes require a replan, will recompute the plan
2026-10-04 12:05:17.111032: Will recompute the plan as it is invalid
2026-10-04 12:05:17.111195: Recompute is saving previous plan...
2026-10-04 12:05:17.115425: Best export window [ 04-10 14:00:00 - 04-10 14:30:00 @ 7.45p 100.0% ]
2026-10-04 12:05:19.357686: Export windows filtered [ 04-10 16:50:00 - 04-10 19:00:00 @ 23.02p 29.0% ]
2026-10-05 00:00:00.000000: --------------- PredBat - update at 2026-10-05 00:00:00+01:00 with clock skew 0 minutes, minutes now 0
2026-10-05 00:00:10.000000: Inverter 0 SoC: 0.00kWh 0%, current charge rate 5500W, current discharge rate 5500W, current battery power 0W
2026-10-05 00:00:49.000000: Force recompute due to start of day
2026-10-05 00:00:49.100000: Recompute, previous plan is invalid...
2026-10-05 00:00:49.200000: Best export window [ 05-10 00:00:00 - 05-10 00:30:00 @ 15.84p 100.0% ]
2026-10-05 00:00:52.000000: Export windows filtered [ 05-10 00:50:00 - 05-10 01:00:00 @ 15.8p 0.0% ]
"""


def test_parse_log_invalid_plan():
    """Only a run whose plan was really invalid is marked invalid; no recomputing run's working window list is taken as the plan in force."""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "predbat.log")
        with open(path, "w") as handle:
            handle.write(INVALID_LOG)
        run, recompute, midnight = parse_log(path)
    if not run.get("invalid") or run["in_force"] is not None or run["filtered"] is None:
        print("ERROR: an invalid-plan run parsed wrongly: invalid {} in force {} filtered {}".format(run.get("invalid"), run["in_force"], run["filtered"]))
        return 1
    # A sensor-triggered recompute logs the same "Will recompute" line, but its plan is valid and is compared with the new one
    if recompute.get("invalid") or not recompute.get("recompute") or recompute["in_force"] is not None:
        print("ERROR: a valid recompute parsed wrongly: invalid {} recompute {} in force {}".format(recompute.get("invalid"), recompute.get("recompute"), recompute["in_force"]))
        return 1
    # The fresh plan forced at the start of each day prints its blank starting list (every window at 100%), not a plan in force
    if not midnight.get("invalid") or midnight["in_force"] is not None:
        print("ERROR: the start-of-day recompute's blank window list was taken as the plan in force: {}".format(midnight["in_force"]))
        return 1
    return 0


def test_apply_run_clears_p90_signatures():
    """Each replayed run clears the p90 guard's signatures, as fetch does, so a p50-only PV change keeps the real p90."""
    bat = SimpleNamespace(
        minutes_now=500,
        now_utc=datetime(2026, 10, 4, 8, 20, tzinfo=timezone.utc),
        load_minutes={},
        import_today={},
        export_today={},
        pv_today={},
        inverters=[],
        rate_export={},
        pv_forecast_minute90_signatures=((1, 1.0, 0, 0), (1, 1.0, 0, 0)),
        soc_max=18.08,
    )
    apply_run(bat, {"today": None, "force": None, "time": "2026-10-04 08:20:00+01:00"}, {"time": "2026-10-04 08:25:00+01:00", "minutes_now": 505, "soc": ("10.0", "55", "0")})
    if bat.pv_forecast_minute90_signatures is not None or bat.minutes_now != 505:
        print("ERROR: apply_run should clear the p90 signatures: {}".format(bat.pv_forecast_minute90_signatures))
        return 1
    return 0


def test_clocks_go_back():
    """When the clocks go back the run after 01:55 BST is 01:15 GMT: 20 minutes on, though minutes_now falls from 115 to 75."""
    bat = SimpleNamespace(
        minutes_now=115,
        now_utc=datetime(2026, 10, 25, 0, 55, tzinfo=timezone.utc),
        load_minutes={},
        import_today={},
        export_today={},
        pv_today={},
        inverters=[],
        rate_export={},
        pv_forecast_minute90_signatures=None,
        soc_max=18.08,
    )
    prev = {"today": None, "force": None, "time": "2026-10-25 01:55:00+01:00"}
    run = {"time": "2026-10-25 01:15:00+00:00", "minutes_now": 75, "soc": ("10.0", "55", "0")}
    failed = 0
    if run_gap(prev, run) != 20:
        print("ERROR: the gap across the clock change should be 20 minutes, got {}".format(run_gap(prev, run)))
        failed += 1
    apply_run(bat, prev, run)
    if bat.minutes_now != 75 or bat.now_utc != datetime(2026, 10, 25, 1, 15, tzinfo=timezone.utc):
        print("ERROR: apply_run should take live's minutes_now and move the clock 20 minutes: {} {}".format(bat.minutes_now, bat.now_utc))
        failed += 1
    return failed


def test_outcome_minutes_across_clock_change():
    """The outcome series is read by real time elapsed since the yaml, which a clock change does not shift.

    The series is a copy of the yaml's forecast, so its keys are the forecast source's: real minutes from the yaml's
    midnight_utc (solcast.py subtracts it from each period's UTC start). The replay reads gap PV at minutes_now at the
    yaml plus the run_gap()s since, so on the day the clocks go back noon GMT must land on the key solcast gave it,
    an hour past the run's own wall-clock minute.
    """
    zone = pytz.timezone("Europe/London")
    # update_time(): midnight is the yaml moment with the time zeroed, keeping its tzinfo
    yaml_now = zone.localize(datetime(2026, 10, 25, 0, 30))
    midnight = yaml_now.replace(hour=0, minute=0)
    minutes_now = int((yaml_now - midnight).total_seconds() / 60)
    noon_key = int((datetime(2026, 10, 25, 12, 0, tzinfo=timezone.utc) - midnight).total_seconds() / 60)
    prev = {"time": yaml_now.isoformat(sep=" ")}
    run = {"time": "2026-10-25 12:00:00+00:00"}
    elapsed = minutes_now + run_gap(prev, run)
    if elapsed != noon_key or noon_key != 13 * 60:
        print("ERROR: after the clocks go back the outcome should be read at {} (noon GMT, 13 real hours from midnight BST), got {}".format(noon_key, elapsed))
        return 1
    return 0


def test_replay_runs_reads_outcome_by_real_time():
    """replay_runs feeds each gap the outcome PV at real minutes since the yaml, not at the run's wall-clock minute.

    On the day the clocks go back, from a 00:30 BST yaml, runs at 11:00 and 12:00 GMT. The series has PV only at keys
    720-779: real 12:00-13:00 BST, which is 11:00-12:00 GMT, so the second gap. Read by wall-clock minutes (660 and
    720 for the two runs) the first gap would take that hour instead. The plan and the battery model are stubbed out,
    so only replay_runs' own stepping is under test.
    """
    zone = pytz.timezone("Europe/London")
    yaml_now = zone.localize(datetime(2026, 10, 25, 0, 30))
    today = (0.0, 0.0, 0.0, 0.0)
    runs = [
        {"time": "2026-10-25 11:00:00+00:00", "minute": 11 * 60, "minutes_now": 11 * 60, "today": today, "soc": ("5.0", "50", "0"), "filtered": None, "in_force": None},
        {"time": "2026-10-25 12:00:00+00:00", "minute": 12 * 60, "minutes_now": 12 * 60, "today": today, "soc": ("5.0", "50", "0"), "filtered": None, "in_force": None},
    ]
    series = {minute: 1.0 for minute in range(12 * 60, 13 * 60)}
    bat = SimpleNamespace(soc_kw=5.0, soc_max=10.0, soc_percent=50, minutes_now=30, now_utc=yaml_now, inverters=[], reserve_percent=4, num_cars=0, car_charging_slots=[], replay_rates_logged=True, log=lambda *args: None)
    fed = []

    def fake_simulate_soc(my_predbat, soc, gap, pv_kwh, load_kwh, totals=None):
        """Record the PV the gap is fed and leave the battery alone."""
        fed.append((gap, pv_kwh))
        return soc

    def fake_apply_run(my_predbat, prev, run):
        """Move the clock to the run's own wall-clock minute, as apply_run does."""
        my_predbat.minutes_now = run["minutes_now"]

    stubs = {"simulate_soc": fake_simulate_soc, "apply_run": fake_apply_run, "rebuild_load_pv_models": lambda my_predbat: None, "model_car_charging_now": lambda my_predbat: None, "refresh_load_forecast": lambda my_predbat, run: None}
    saved = {name: getattr(replay_forward_module, name) for name in stubs}
    try:
        for name, stub in stubs.items():
            setattr(replay_forward_module, name, stub)
        replay_forward_module.replay_runs(bat, runs, None, None, today, True, True, pv_series=series)
    finally:
        for name, original in saved.items():
            setattr(replay_forward_module, name, original)
    if fed != [(690, 0.0), (60, 60.0)]:
        print("ERROR: across the clock change replay_runs should feed the PV hour to the second gap (690 real minutes, then 60), got {}".format(fed))
        return 1
    return 0


STATE_RATES_LOG = """2026-10-04 11:50:00.000000: --------------- PredBat - update at 2026-10-04 11:50:00+01:00 with clock skew 0 minutes, minutes now 710
2026-10-04 11:50:01.000000: Replay input: rates changed, from 11:50 import [[0, 7.5], [10, 31.16]] 30 export [[0, 15.0]] 20 import_base [] 0 export_base [[0, 15.0]] 20
2026-10-04 11:55:00.000000: --------------- PredBat - update at 2026-10-04 11:55:00+01:00 with clock skew 0 minutes, minutes now 715
2026-10-04 11:55:01.000000: Current data so far today: load 3.96kWh, import 21.27kWh, export 8.57kWh, PV 3.46kWh
2026-10-04 11:55:01.100000: Replay input: state soc_kw 15.495 soc_max 18.08 inday 0.9763652840196139 cost_today 47.02738900000056 load_today 3.9639999999999986 import_today 21.27000000000001 export_today 8.570000000000007 pv_today None
2026-10-04 11:55:01.200000: Inverter 0 SoC: 15.50kWh 86%, current charge rate 9200W, current discharge rate 9660W, current battery power 0W
"""


def test_replay_state_and_rates():
    """The exact state line overrides the rounded values, and a rates change logged by a dropped run reaches the next run."""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "predbat.log")
        with open(path, "w") as handle:
            handle.write(STATE_RATES_LOG)
        runs = parse_log(path)
    failed = 0
    if len(runs) != 1 or runs[0].get("rates") is None:
        print("ERROR: the dropped run's rates should carry to the next run: {}".format(runs))
        return 1
    run = runs[0]
    if run["state"]["inday"] != 0.9763652840196139 or run["state"]["pv_today"] is not None:
        print("ERROR: state line parsed wrongly: {}".format(run["state"]))
        failed = 1
    # pv_today is None in the state, so the counters fall back to the rounded line
    if today_values(run) != ("3.96", "21.27", "8.57", "3.46"):
        print("ERROR: today_values should fall back when the state lacks a counter: {}".format(today_values(run)))
        failed = 1
    if today_values({"state": dict(run["state"], pv_today=3.46)}) != (3.9639999999999986, 21.27000000000001, 8.570000000000007, 3.46):
        print("ERROR: today_values should prefer the exact state counters")
        failed = 1
    inverter = SimpleNamespace(soc_kw=0, soc_percent=0)
    bat = SimpleNamespace(
        minutes_now=710,
        now_utc=datetime(2026, 10, 4, 10, 50, tzinfo=timezone.utc),
        load_minutes={},
        import_today={},
        export_today={},
        pv_today={},
        inverters=[inverter],
        soc_max=18.0,
        rate_import={minute: 20.0 for minute in range(0, 2000)},
        rate_export={minute: 5.0 for minute in range(0, 2000)},
        rate_import_base={minute: 20.0 for minute in range(0, 2000)},
        rate_export_base={},
    )
    apply_run(bat, {"today": None, "force": None, "time": "2026-10-04 11:50:00+01:00"}, run)
    if bat.soc_kw != 15.495 or inverter.soc_kw != 15.495 or bat.soc_max != 18.08 or bat.load_inday_adjustment != 0.9763652840196139 or bat.cost_today_sofar != 47.02738900000056:
        print("ERROR: exact state not applied: soc {} max {} inday {} cost {}".format(bat.soc_kw, bat.soc_max, bat.load_inday_adjustment, bat.cost_today_sofar))
        failed = 1
    # Rebuilt from 11:50: 7.5 for 10 minutes then 31.16 to 30 minutes, nothing after; before 11:50 untouched
    if bat.rate_import[709] != 20.0 or bat.rate_import[710] != 7.5 or bat.rate_import[719] != 7.5 or bat.rate_import[720] != 31.16 or bat.rate_import[739] != 31.16 or 740 in bat.rate_import:
        print("ERROR: import rates rebuilt wrongly")
        failed = 1
    if bat.rate_export_base.get(729) != 15.0 or 730 in bat.rate_export_base or bat.rate_export[729] != 15.0 or 730 in bat.rate_export:
        print("ERROR: export rates rebuilt wrongly")
        failed = 1
    # An empty series empties the rates from the start, as the live rates were
    if bat.rate_import_base.get(709) != 20.0 or 710 in bat.rate_import_base:
        print("ERROR: an empty series should leave no rates from its start")
        failed = 1
    return failed


def test_replay_inday_carry():
    """The part of the in-day factor carried from yesterday comes only from the log, never from the debug yaml or an earlier run.

    A log from before it was recorded was planned with the factor applied flat, which is a carry of 0.
    """
    exact = "2026-10-04 11:55:01.100000: Replay input: state soc_kw 15.495 soc_max 18.08 inday 0.95 {}cost_today 47.0 load_today 3.9 import_today 21.2 export_today 8.5 pv_today None\n"
    rounded = "2026-10-04 11:55:01.050000: Today's load divergence 100.0%, in-day adjustment 95%, damping 0.95x, yesterday 88.64% today 100.0% blend 64.58%\n"
    cases = [("state line with a carry", exact.format("inday_carry 0.25 "), 0.25), ("state line from before the carry was logged", exact.format(""), 0.0), ("rounded in-day line only", rounded, 0.0)]
    failed = 0
    for label, extra, want in cases:
        lines = STATE_RATES_LOG.splitlines(True)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "predbat.log")
            with open(path, "w") as handle:
                handle.write("".join(lines[:4] + [extra] + lines[5:]))
            run = parse_log(path)[0]
        run["rates"] = None
        bat = SimpleNamespace(
            minutes_now=710, now_utc=datetime(2026, 10, 4, 10, 50, tzinfo=timezone.utc), load_minutes={}, import_today={}, export_today={}, pv_today={}, inverters=[SimpleNamespace(soc_kw=0, soc_percent=0)], soc_max=18.0, load_inday_adjustment=1.3, load_inday_carry=0.5
        )
        apply_run(bat, {"today": None, "force": None, "time": "2026-10-04 11:50:00+01:00"}, run)
        if bat.load_inday_adjustment != 0.95 or bat.load_inday_carry != want:
            print("ERROR: {}: expected in-day 0.95 and carry {}, got {} and {}".format(label, want, bat.load_inday_adjustment, bat.load_inday_carry))
            failed = 1
    return failed


def test_apply_logged_rates_from_before_midnight():
    """A rates line from the day before (carried over midnight by a dropped run) is moved back a day."""
    bat = SimpleNamespace(minutes_now=5, rate_import={})
    apply_logged_rates(bat, (23 * 60 + 55, {"import": ([(0, 10.0), (10, 20.0)], 20)}))
    if bat.rate_import.get(-5) != 10.0 or bat.rate_import.get(5) != 20.0 or 15 in bat.rate_import:
        print("ERROR: a rates line from before midnight applied wrongly: {}".format(sorted(bat.rate_import.items())[:3]))
        return 1
    return 0


def test_load_exact():
    """The exact load forecast line sets the two values per step the plan reads, removes ones logged None, and wins over the older slot line."""
    lines = """2026-10-04 19:30:00.000000: --------------- PredBat - update at 2026-10-04 19:30:00+01:00 with clock skew 0 minutes, minutes now 1170
2026-10-04 19:30:01.000000: Inverter 0 SoC: 10.0kWh 60%, current charge rate 9200W, current discharge rate 9660W, current battery power 0W
2026-10-04 19:30:01.200000: Replay input: load forecast, cumulative kWh at each 5-minute step and the minute after from 19:30 [[12.3456, 12.3489], [12.4, None]]
"""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "predbat.log")
        with open(path, "w") as handle:
            handle.write(lines)
        run = parse_log(path)[0]
    bat = SimpleNamespace(load_forecast={minute: 1.0 for minute in range(1160, 1190)})
    apply_logged_load_exact(bat, run["load_exact"])
    forecast = bat.load_forecast
    if forecast[1170] != 12.3456 or forecast[1171] != 12.3489 or forecast[1175] != 12.4 or 1176 in forecast or forecast[1172] != 1.0 or forecast[1160] != 1.0:
        print("ERROR: exact load forecast applied wrongly: {}".format({minute: forecast.get(minute) for minute in (1170, 1171, 1172, 1175, 1176)}))
        return 1
    return 0


def test_load_compact():
    """The compact load line rebuilds each step's start and minute-after value exactly, in tenths of a Wh."""
    lines = """2026-10-06 10:00:00.000000: --------------- PredBat - update at 2026-10-06 10:00:00+01:00 with clock skew 0 minutes, minutes now 600
2026-10-06 10:00:01.000000: Inverter 0 SoC: 10.0kWh 60%, current charge rate 9200W, current discharge rate 9660W, current battery power 0W
2026-10-06 10:00:01.200000: Replay input: load from 10:00 base 12345.6 Wh, Wh/5min [48.1/9.6, 47.9/9.5, -0.2/0.0]
"""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "predbat.log")
        with open(path, "w") as handle:
            handle.write(lines)
        run = parse_log(path)[0]
    bat = SimpleNamespace(load_forecast={minute: 1.0 for minute in range(590, 620)})
    apply_logged_load_exact(bat, run["load_exact"])
    expected = {600: 12.3456, 601: 12.3552, 605: 12.3937, 606: 12.4032, 610: 12.4416, 611: 12.4416, 602: 1.0}
    got = {minute: bat.load_forecast.get(minute) for minute in expected}
    if got != expected:
        print("ERROR: compact load forecast applied wrongly: {}".format(got))
        return 1
    return 0


def test_pv_exact():
    """The exact PV line sets each minute it covers from its runs, removes minutes logged None, and leaves the rest alone."""
    lines = """2026-10-04 19:30:00.000000: --------------- PredBat - update at 2026-10-04 19:30:00+01:00 with clock skew 0 minutes, minutes now 1170
2026-10-04 19:30:01.000000: Inverter 0 SoC: 10.0kWh 60%, current charge rate 9200W, current discharge rate 9660W, current battery power 0W
2026-10-04 19:30:01.100000: Replay input: PV forecast changed, per-minute kWh runs from 19:30 p50 [[0.0094, 3], [None, 2]] p10 [[0.03333333333333333, 5]] p90 [[0.0, 5]]
"""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "predbat.log")
        with open(path, "w") as handle:
            handle.write(lines)
        run = parse_log(path)[0]
    bat = SimpleNamespace(pv_forecast_minute={minute: 1.0 for minute in range(1160, 1190)}, pv_forecast_minute10={}, pv_forecast_minute90={1200: 2.0})
    apply_logged_pv_exact(bat, run["pv_exact"])
    if bat.pv_forecast_minute[1172] != 0.0094 or 1173 in bat.pv_forecast_minute or 1174 in bat.pv_forecast_minute or bat.pv_forecast_minute[1175] != 1.0 or bat.pv_forecast_minute[1169] != 1.0:
        print("ERROR: exact p50 applied wrongly")
        return 1
    if bat.pv_forecast_minute10.get(1174) != 0.03333333333333333 or bat.pv_forecast_minute90.get(1174) != 0.0 or bat.pv_forecast_minute90.get(1200) != 2.0:
        print("ERROR: exact p10/p90 applied wrongly")
        return 1
    return 0


def test_cars_input():
    """A logged car state is parsed, carried past a dropped run, and set on the instance by apply_run."""
    lines = """2026-10-05 17:25:00.000000: --------------- PredBat - update at 2026-10-05 17:25:00+01:00 with clock skew 0 minutes, minutes now 1045
2026-10-05 17:25:01.000000: Replay input: cars changed {'car_charging_planned': [True], 'car_charging_soc': [33.11], 'car_charging_slots': [[{'start': 1290, 'end': 1350, 'kwh': 7.658, 'octopus': True}]], 'car_charging_limit_model': [9999.0]}
2026-10-05 17:25:41.000000: --------------- PredBat - update at 2026-10-05 17:25:00+01:00 with clock skew 0 minutes, minutes now 1045
2026-10-05 17:25:42.000000: Inverter 0 SoC: 18.08kWh 100%, current charge rate 9200W, current discharge rate 9660W, current battery power 0W
"""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "predbat.log")
        with open(path, "w") as handle:
            handle.write(lines)
        runs = parse_log(path)
    if len(runs) != 1 or runs[0].get("cars", {}).get("car_charging_soc") != [33.11]:
        print("ERROR: the dropped run's car state should carry to the next run: {}".format(runs))
        return 1
    bat = SimpleNamespace(minutes_now=1040, now_utc=datetime(2026, 10, 5, 16, 20, tzinfo=timezone.utc), soc_max=18.08, load_minutes={}, import_today={}, export_today={}, pv_today={}, inverters=[], rate_export={}, car_charging_planned=[False], car_charging_slots=[[]])
    apply_run(bat, {"today": None, "force": None, "time": "2026-10-05 17:20:00+01:00"}, runs[0])
    if bat.car_charging_planned != [True] or bat.car_charging_slots[0][0]["kwh"] != 7.658 or bat.car_charging_limit_model != [9999.0]:
        print("ERROR: car state not applied: {}".format(vars(bat)))
        return 1
    return 0


def test_rate_sessions_input():
    """A logged rate sessions line sets which minutes a session priced and their pre-session rates, carries past a
    dropped run, handles a session that has already ended, and a line from before midnight moves back a day."""
    lines = """2026-10-15 14:21:00.000000: --------------- PredBat - update at 2026-10-15 14:20:00+01:00 with clock skew 0 minutes, minutes now 860
2026-10-15 14:21:01.000000: Replay input: rate sessions changed, from 14:20 import [[-920, 31.16], [-860, None], [1000, 31.16], [1030, True], [1060, None]] 1060 export [] 0
2026-10-15 14:21:30.000000: --------------- PredBat - update at 2026-10-15 14:20:00+01:00 with clock skew 0 minutes, minutes now 860
2026-10-15 14:21:31.000000: Inverter 0 SoC: 9.0kWh 50%, current charge rate 5500W, current discharge rate 5500W, current battery power 0W
"""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "predbat.log")
        with open(path, "w") as handle:
            handle.write(lines)
        runs = parse_log(path)
    if len(runs) != 1 or not runs[0].get("sessions"):
        print("ERROR: the dropped run's sessions line should carry to the next run: {}".format(runs))
        return 1
    tariff = {minute: 31.16 for minute in range(-1440, 2880)}
    bat = SimpleNamespace(minutes_now=860, rate_import=dict(tariff), rate_export={1: 15.0}, rate_import_saving_minutes={5}, rate_export_saving_minutes={7}, rate_import_pre_saving={}, rate_export_pre_saving={})
    for minute in range(1860, 1890):
        bat.rate_import[minute] = 131.16
    apply_logged_sessions(bat, runs[0]["sessions"])
    expected = set(range(-60, 0)) | set(range(1860, 1920))
    if bat.rate_import_saving_minutes != expected:
        print("ERROR: import session minutes wrong: {} minutes, from {} to {}".format(len(bat.rate_import_saving_minutes), min(bat.rate_import_saving_minutes), max(bat.rate_import_saving_minutes)))
        return 1
    if bat.rate_import_pre_saving.get(1860) != 31.16 or 1890 in bat.rate_import_pre_saving or bat.rate_import_pre_saving.get(100) != 31.16 or bat.rate_import_pre_saving.get(-30) != 31.16:
        print("ERROR: pre-session rates wrong: 1860 {} 1890 {} 100 {}".format(bat.rate_import_pre_saving.get(1860), bat.rate_import_pre_saving.get(1890), bat.rate_import_pre_saving.get(100)))
        return 1
    if bat.rate_export_saving_minutes != set():
        print("ERROR: an empty export side should clear the export session minutes: {}".format(bat.rate_export_saving_minutes))
        return 1
    # A line carried from before midnight is in yesterday's minutes
    bat.minutes_now = 10
    apply_logged_sessions(bat, runs[0]["sessions"])
    if min(bat.rate_import_saving_minutes) != -1500:
        print("ERROR: a line from before midnight should move back a day, got first minute {}".format(min(bat.rate_import_saving_minutes)))
        return 1
    return 0


def test_dispatch_input():
    """A logged dispatch minutes line replaces io_adjusted, carries past a dropped run, and a line from before
    midnight moves back a day."""
    lines = """2026-10-16 19:36:00.000000: --------------- PredBat - update at 2026-10-16 19:35:00+01:00 with clock skew 0 minutes, minutes now 1175
2026-10-16 19:36:01.000000: Replay input: dispatch minutes changed, from 19:35 [[145, 60], [325, 30]]
2026-10-16 19:36:30.000000: --------------- PredBat - update at 2026-10-16 19:35:00+01:00 with clock skew 0 minutes, minutes now 1175
2026-10-16 19:36:31.000000: Inverter 0 SoC: 9.0kWh 50%, current charge rate 5500W, current discharge rate 5500W, current battery power 0W
"""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "predbat.log")
        with open(path, "w") as handle:
            handle.write(lines)
        runs = parse_log(path)
    if len(runs) != 1 or runs[0].get("dispatch") != (1175, [[145, 60], [325, 30]]):
        print("ERROR: the dropped run's dispatch line should carry to the next run: {}".format(runs))
        return 1
    bat = SimpleNamespace(minutes_now=1175, io_adjusted={600: True})
    apply_logged_dispatch(bat, runs[0]["dispatch"])
    if set(bat.io_adjusted) != set(range(1320, 1380)) | set(range(1500, 1530)) or not all(bat.io_adjusted.values()):
        print("ERROR: io_adjusted should be replaced by the logged dispatch minutes: {}".format(sorted(bat.io_adjusted)[:3]))
        return 1
    bat.minutes_now = 5
    apply_logged_dispatch(bat, runs[0]["dispatch"])
    if min(bat.io_adjusted) != 1320 - 1440:
        print("ERROR: a line from before midnight should move back a day, got first minute {}".format(min(bat.io_adjusted)))
        return 1
    apply_logged_dispatch(bat, (1175, []))
    if bat.io_adjusted != {}:
        print("ERROR: an empty line should clear io_adjusted: {}".format(bat.io_adjusted))
        return 1
    return 0


def test_replay_records():
    """The JSON records: a matching run is one short record; a differing run gives the plans and metrics that differ and
    the first differing plan line; a run that did not re-plan compares nothing; the summary counts and clusters them."""

    def predict(name, soc, metric):
        """A prediction summary line as the plan logs it."""
        return "predict {} end_record 10-19 00:00:00, final soc {}kWh, metric {}p, metric_keep 0kWh, min_soc 4.0kWh @ 10-18 01:00:00, load 8.0kWh, PV 9.0kWh".format(name, soc, metric)

    def stamped(lines):
        """Give each line a log timestamp."""
        return ["2026-10-18 00:00:01.000000: {}".format(line) for line in lines]

    live = stamped(
        [
            "--------------- PredBat - update at 2026-10-18 00:00:00+01:00 with clock skew 0 minutes, minutes now 0",
            predict("best", 3.0, -50.0),  # the plan in force, printed before the re-plan
            predict("base", 5.0, 10.0),
            ">> Region optimisation pass width 960 gives best_metric -60p",
            predict("best", 4.0, -60.0),
            predict("yesterday", 9.0, 99.0),
            "--------------- PredBat - update at 2026-10-18 00:05:00+01:00 with clock skew 0 minutes, minutes now 5",
            predict("base", 5.0, 10.0),
            ">> Region optimisation pass width 960 gives best_metric -61p",
            "--------------- PredBat - update at 2026-10-18 00:10:00+01:00 with clock skew 0 minutes, minutes now 10",
            predict("base", 5.0, 10.0),
        ]
    )
    replay = stamped(
        [
            "--------------- Replay of run at 2026-10-18 00:00:00+01:00 minutes now 0",
            predict("base", 5.0, 10.0),
            ">> Region optimisation pass width 960 gives best_metric -60p",
            predict("best", 4.0, -60.0),
            "--------------- Replay of run at 2026-10-18 00:05:00+01:00 minutes now 5",
            predict("base", 5.0, 10.0),
            ">> Region optimisation pass width 960 gives best_metric -62p",
            "--------------- Replay of run at 2026-10-18 00:10:00+01:00 minutes now 10",
        ]
    )
    window = [(1440 + 8 * 60, 1440 + 9 * 60, 15.0, 99.0)]
    other = [(1440 + 8 * 60, 1440 + 9 * 60 + 30, 15.0, 99.0)]
    rows = [
        {"timestamp": "2026-10-18 00:00:00+01:00", "minutes_now": 1440, "replanned": True, "soc_percent": 30, "logged": window, "replayed": window},
        {"timestamp": "2026-10-18 00:05:00+01:00", "minutes_now": 1445, "replanned": True, "soc_percent": 31, "logged": window, "replayed": other},
        {"timestamp": "2026-10-18 00:10:00+01:00", "minutes_now": 1450, "replanned": False, "soc_percent": 32, "logged": None, "replayed": None},
    ]
    if set(plan_metrics(live)["2026-10-18 00:00"]) != {"base", "best"} or plan_metrics(live)["2026-10-18 00:00"]["best"]["metric"] != -60.0:
        print("ERROR: the plan's last summary of each prediction should be kept, and the savings report's left out: {}".format(plan_metrics(live)))
        return 1
    records = replay_records(rows, live, replay)
    first, second, third, summary = records
    if first["differs"] or "adopted" in first or third["differs"]:
        print("ERROR: matching and non-replanned runs should be short records that do not differ: {} {}".format(first, third))
        return 1
    if not second["differs"] or second["adopted"]["live"][0]["end"] != "09:00+1d" or second["adopted"]["replay"][0]["end"] != "09:30+1d" or "metrics" in second:
        print("ERROR: the differing run should give both adopted plans and no matching metrics: {}".format(second))
        return 1
    if second["first_difference"] != {"line": 0, "live": ">> Region optimisation pass width 960 gives best_metric -61p", "replay": ">> Region optimisation pass width 960 gives best_metric -62p"}:
        print("ERROR: the first differing plan line is wrong: {}".format(second.get("first_difference")))
        return 1
    if summary["adopted"] != {"compared": 2, "identical": 1} or summary["metrics_differ"] != 0 or [cluster["start"] for cluster in summary["clusters"]] != ["2026-10-18 00:05:00+01:00"]:
        print("ERROR: summary wrong: {}".format(summary))
        return 1
    # The file is one document, one element per line, with the summary before the runs
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "replay.json")
        write_replay_json(path, rows, live, replay, {"mode": "exact"})
        with open(path) as handle:
            text = handle.read()
    document = json.loads(text)
    if list(document) != ["meta", "summary", "runs"] or len(document["runs"]) != 3 or document["summary"] != summary:
        print("ERROR: the JSON document should be meta, summary, runs: {}".format(list(document)))
        return 1
    if '"runs": 3,' not in text or text.count("\n") < 40:
        print("ERROR: the JSON should be written one element per line")
        return 1
    return 0


def test_withdrawn_slots_and_first_gap():
    """A logged withdrawal of every dispatch is a change, not "no change", even after a dropped run logged a slot; and the
    yaml's moment stands in for the run before the first with its day counters when it has all four."""
    slot = "{'start': '2026-10-18T23:30:00+00:00', 'end': '2026-10-19T00:00:00+00:00', 'charge_in_kwh': -3.5, 'source': 'smart-charge', 'location': 'AT_HOME'}"
    lines = """2026-10-18 22:00:00.000000: --------------- PredBat - update at 2026-10-18 22:00:00+01:00 with clock skew 0 minutes, minutes now 1320
2026-10-18 22:00:01.000000: Inverter 0 SoC: 9.0kWh 50%, current charge rate 5500W, current discharge rate 5500W, current battery power 0W
2026-10-18 22:05:00.000000: --------------- PredBat - update at 2026-10-18 22:05:00+01:00 with clock skew 0 minutes, minutes now 1325
2026-10-18 22:05:01.000000: Octopus slots changed from [] to [SLOT]
2026-10-18 22:10:00.000000: --------------- PredBat - update at 2026-10-18 22:10:00+01:00 with clock skew 0 minutes, minutes now 1330
2026-10-18 22:10:01.000000: Inverter 0 SoC: 9.0kWh 50%, current charge rate 5500W, current discharge rate 5500W, current battery power 0W
2026-10-18 22:10:02.000000: Octopus slots changed from [SLOT] to []
""".replace("SLOT", slot)
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "predbat.log")
        with open(path, "w") as handle:
            handle.write(lines)
        runs = parse_log(path)
    if len(runs) != 2 or runs[1].get("octopus_slots") != []:
        print("ERROR: the withdrawal should stand, not the dropped run's slot: {}".format([run.get("octopus_slots") for run in runs]))
        return 1
    now = datetime(2026, 10, 18, 21, 55, tzinfo=timezone.utc)
    if yaml_stand_in(now, (5.0, 1.0, 0.0, 2.0))["today"] != (5.0, 1.0, 0.0, 2.0) or yaml_stand_in(now, (5.0, 1.0, 0.0, None))["today"] is not None:
        print("ERROR: the stand-in should carry the yaml's counters only when all four are known")
        return 1
    return 0


def test_inverter_input():
    """A logged inverter state carries past a dropped run and replaces the reconstructed export window; the exact
    divergence and the rates in force are applied too."""
    lines = """2026-10-05 23:31:30.000000: --------------- PredBat - update at 2026-10-05 23:30:00+01:00 with clock skew 0 minutes, minutes now 1410
2026-10-05 23:31:31.000000: Replay input: inverter changed {'charge_window': [{'start': 1410, 'end': 1440, 'average': 0}], 'charge_limit': [18.08], 'isCharging': True, 'reserve': 0.723}
2026-10-05 23:32:00.000000: --------------- PredBat - update at 2026-10-05 23:30:00+01:00 with clock skew 0 minutes, minutes now 1410
2026-10-05 23:32:01.000000: Inverter 0 SoC: 4.67kWh 26%, current charge rate 5500W, current discharge rate 5500W, current battery power 0W
2026-10-05 23:32:01.100000: Replay input: state soc_kw 4.665 soc_max 18.08 inday 0.95 cost_today -744.68 load_today 7.65 import_today 18.2 export_today 22.98 pv_today None charge_rate_now 0.0625 discharge_rate_now 0.09166666666666666 battery_temperature 23.0
2026-10-05 23:32:01.200000: Load divergence over 2.0 hours mean 300W, min 100W, max 900W, std dev 95W, divergence 31.6%
2026-10-05 23:32:01.300000: Replay input: load divergence 0.31
"""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "predbat.log")
        with open(path, "w") as handle:
            handle.write(lines)
        runs = parse_log(path)
    if len(runs) != 1 or runs[0].get("inverter", {}).get("charge_window") != [{"start": 1410, "end": 1440, "average": 0}]:
        print("ERROR: the dropped run's inverter state should carry to the next run: {}".format(runs))
        return 1
    bat = SimpleNamespace(minutes_now=1400, now_utc=datetime(2026, 10, 5, 22, 20, tzinfo=timezone.utc), soc_max=18.08, load_minutes={}, import_today={}, export_today={}, pv_today={}, inverters=[], rate_export={}, charge_window=[], isCharging=False, replay_inverter_logged=True)
    apply_run(bat, {"today": None, "force": None, "time": "2026-10-05 23:20:00+01:00"}, runs[0])
    if bat.charge_window != [{"start": 1410, "end": 1440, "average": 0}] or bat.isCharging is not True or bat.reserve != 0.723:
        print("ERROR: inverter state not applied: {}".format(vars(bat)))
        return 1
    # A fresh plan seeds its charge limits from the inverter's current limit, which each logged window carries
    if getattr(bat, "current_charge_limit_kwh", None) != 18.08 or getattr(bat, "current_charge_limit", None) != 100:
        print("ERROR: the current charge limit should come from the logged windows: {} kWh {}%".format(getattr(bat, "current_charge_limit_kwh", None), getattr(bat, "current_charge_limit", None)))
        return 1
    if bat.charge_rate_now != 0.0625 or bat.discharge_rate_now != 0.09166666666666666 or bat.battery_temperature != 23 or not isinstance(bat.battery_temperature, int):
        print("ERROR: the logged rates in force should be applied: {}".format(vars(bat)))
        return 1
    if bat.replay_load_divergence != 0.31:
        print("ERROR: the exact divergence should win over the rounded percentage: {}".format(bat.replay_load_divergence))
        return 1
    # Divergence off live: the plan used None, whatever the rounded percentage line says
    off = dict(runs[0], divergence_exact="None")
    apply_run(bat, {"today": None, "force": None, "time": "2026-10-05 23:30:00+01:00"}, off)
    if bat.replay_load_divergence is not None:
        print("ERROR: a logged None divergence should be applied as None, got {}".format(bat.replay_load_divergence))
        return 1
    return 0


def test_model_car_charging_now(my_predbat):
    """A car reporting charging now with no slot covering it is modelled to the end of the slot, as dynamic_load() does live."""
    saved = {name: getattr(my_predbat, name) for name in ("num_cars", "car_charging_now", "car_charging_slots", "car_charging_rate", "car_charging_now_slots", "minutes_now")}
    try:
        my_predbat.num_cars = 1
        my_predbat.car_charging_now = [True]
        my_predbat.car_charging_slots = [[{"start": 8 * 60, "end": 9 * 60, "kwh": 7.0, "octopus": True}]]
        my_predbat.car_charging_rate = [7.4]
        my_predbat.minutes_now = 5
        model_car_charging_now(my_predbat)
        slots = my_predbat.car_charging_now_slots
        if len(slots) != 1 or len(slots[0]) != 1 or slots[0][0]["start"] != 5 or slots[0][0]["end"] != my_predbat.plan_interval_minutes:
            print("ERROR: a car charging outside its plan should be modelled to the end of the slot, got {}".format(slots))
            return 1
        # Covered by a planned slot, or not charging: nothing modelled, and last run's slot is cleared
        my_predbat.minutes_now = 8 * 60 + 5
        model_car_charging_now(my_predbat)
        if my_predbat.car_charging_now_slots != [[]]:
            print("ERROR: a car inside its planned slot should not be modelled again, got {}".format(my_predbat.car_charging_now_slots))
            return 1
    finally:
        for name, value in saved.items():
            setattr(my_predbat, name, value)
    return 0


OLD_FORMAT_LOG = """2024-12-27 06:55:00.000000: --------------- PredBat - update at 2024-12-27 06:55:00+00:00 with clock skew 0 minutes, minutes now 415
2024-12-27 06:55:01.000000: Current data so far today: load 5.04 kWh import 14.07 kWh export 0.0 kWh pv 0.0 kWh
2024-12-27 06:55:01.100000: Inverter 0 SOC: 1.9kW 20% Current charge rate 1314W Current discharge rate 2704W Current power -1134.0W Current voltage 52.64V
2024-12-27 06:55:01.200000: Inverter 1 SOC: 0.21kW 5% Current charge rate 0W Current discharge rate 2704W Current power -120.0W Current voltage 51.31V
2024-12-27 06:55:01.300000: Found 2 inverters totals: min reserve 0.55 current reserve 0.55 soc_max 13.696 soc 2.108 charge rate 1.31376 kW discharge rate 5.408 kW
2024-12-27 06:55:01.400000: Cars 1 charging from battery False planned [True], charging_now [False] smart [False], max_price [0.0]p
2024-12-27 06:55:01.500000: Car 0 charging plan is: [{'start': 1290, 'end': 1350, 'kwh': 7.658, 'average': 7.62, 'cost': 58.35, 'soc': 40.16, 'octopus': True}]
2024-12-27 06:55:01.600000: Car 0 charging plan is: [{'start': 0, 'end': 30, 'kwh': 1.0, 'average': 7.62, 'cost': 7.6, 'soc': 50.0, 'octopus': True}]
2024-12-27 06:55:01.700000: Octopus slots changed from [[]] to [[{'charge_in_kwh': -2.67, 'end': '2024-12-27T08:30:00+00:00', 'location': 'AT_HOME', 'source': 'smart-charge', 'start': '2024-12-27T08:00:00+00:00'}]]
2024-12-27 06:55:02.000000: Filtered charge windows [ 27-12 08:00:00 - 27-12 08:30:00 @ 7.62p 100% ]
2024-12-27 07:00:00.000000: --------------- PredBat - update at 2024-12-27 07:00:00+00:00 with clock skew 0 minutes, minutes now 420
2024-12-27 07:00:01.000000: Inverter 0 SoC: 6.85kW 72%, current charge rate 3600W, current discharge rate 3780W, current battery power 366W, current battery voltage 53.3V
"""


def test_old_log_formats():
    """Older logs' line formats are read: the inverter total SoC, the spaced day totals, the re-plan marker that does not
    need the filtered export line, the car plan and flags, the dispatch list, and kW-labelled SoC lines."""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "predbat.log")
        with open(path, "w") as handle:
            handle.write(OLD_FORMAT_LOG)
        runs = parse_log(path)
    if len(runs) != 2:
        print("ERROR: expected two runs from the old-format log, got {}".format(len(runs)))
        return 1
    first, second = runs
    if run_soc(first) != (2.108, 15) or first.get("today") != ("5.04", "14.07", "0.0", "0.0"):
        print("ERROR: the inverter totals and old day totals should be read, got {} {}".format(run_soc(first), first.get("today")))
        return 1
    if not first.get("replan") or first.get("filtered") is not None:
        print("ERROR: a 'Filtered charge windows' line should mark a re-plan without a filtered export line")
        return 1
    if first.get("car_plans", {}).get(0, [{}])[0].get("start") != 1290 or first.get("car_flags") != ([True], [False]):
        print("ERROR: the first car plan in a run and the car flags should be read, got {} {}".format(first.get("car_plans"), first.get("car_flags")))
        return 1
    if first.get("octopus_slots") != [[{"charge_in_kwh": -2.67, "end": "2024-12-27T08:30:00+00:00", "location": "AT_HOME", "source": "smart-charge", "start": "2024-12-27T08:00:00+00:00"}]]:
        print("ERROR: the dispatch list should be read from the 'Octopus slots changed' line, got {}".format(first.get("octopus_slots")))
        return 1
    # The dispatch list is applied once and the instance keeps it, so a later run that logged no change has none
    if run_soc(second) != (6.85, 72) or second.get("octopus_slots") is not None:
        print("ERROR: a kW-labelled SoC line should be read, and only a run logging a change carry the dispatch list, got {} {}".format(run_soc(second), second.get("octopus_slots")))
        return 1
    bat = SimpleNamespace(minutes_now=400, now_utc=datetime(2024, 12, 27, 6, 40, tzinfo=timezone.utc), load_minutes={}, import_today={}, export_today={}, pv_today={}, inverters=[], rate_export={}, num_cars=1, soc_max=13.696, car_charging_slots=[[]], car_charging_planned=[False], car_charging_now=[True])
    apply_run(bat, {"today": None, "force": None, "time": "2024-12-27 06:50:00+00:00"}, first)
    if bat.car_charging_slots[0][0]["start"] != 1290 or bat.car_charging_planned != [True] or bat.car_charging_now != [False] or bat.soc_kw != 2.108:
        print("ERROR: the old-format car state and total SoC should be applied, got {}".format(vars(bat)))
        return 1
    return 0


MULTI_INVERTER_LOG = """2026-10-06 18:45:00.000000: --------------- PredBat - update at 2026-10-06 18:45:00+01:00 with clock skew 0 minutes, minutes now 1125
2026-10-06 18:45:01.000000: Inverter 0 SoC: 6.46kWh 52%, current charge rate 2600W, current discharge rate 2675W, current battery power 2637W, current battery voltage 52.0V
2026-10-06 18:45:01.100000: Inverter 1 SoC: 6.76kWh 71%, current charge rate 2600W, current discharge rate 2730W, current battery power 2725W, current battery voltage 52.0V
2026-10-06 18:45:01.200000: Inverter 2 SoC: 5.32kWh 65%, current charge rate 3000W, current discharge rate 3150W, current battery power 3143W, current battery voltage 52.0V
2026-10-06 18:45:05.000000: Inverter 0 SoC: 6.30kWh 51%, current charge rate 2600W, current discharge rate 2675W, current battery power 2637W, current battery voltage 52.0V
"""


def test_multi_inverter_soc():
    """With several inverters and no totals line, the run's SoC is the sum of each inverter's first SoC line, and each
    inverter is set to its own."""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "predbat.log")
        with open(path, "w") as handle:
            handle.write(MULTI_INVERTER_LOG)
        run = parse_log(path)[0]
    soc_kw, percent = run_soc(run, 30.12)
    if abs(soc_kw - 18.54) > 1e-9 or percent != 62:
        print("ERROR: three inverters should total 18.54 kWh (62% of 30.12), got {} {}".format(soc_kw, percent))
        return 1
    inverters = [SimpleNamespace(soc_max=12.41), SimpleNamespace(soc_max=9.52), SimpleNamespace(soc_max=8.19)]
    bat = SimpleNamespace(minutes_now=1120, now_utc=datetime(2026, 10, 6, 17, 40, tzinfo=timezone.utc), load_minutes={}, import_today={}, export_today={}, pv_today={}, inverters=inverters, rate_export={}, soc_max=30.12)
    apply_run(bat, {"today": None, "force": None, "time": "2026-10-06 18:40:00+01:00"}, run)
    if [inverter.soc_kw for inverter in inverters] != [6.46, 6.76, 5.32] or inverters[1].soc_percent != 71:
        print("ERROR: each inverter should take its own logged SoC, got {}".format([vars(inverter) for inverter in inverters]))
        return 1
    return 0


def test_rebuild_io_rates(my_predbat):
    """Rates rebuilt from a dispatch list start from the rates before any dispatch and lower the dispatch's minutes."""
    names = ("rate_import", "rate_import_no_io", "octopus_slots", "io_adjusted", "num_cars", "octopus_saving_slots", "octopus_free_slots")
    saved = {name: getattr(my_predbat, name) for name in names}
    try:
        my_predbat.num_cars = 1
        my_predbat.rate_import_no_io = {minute: 30.0 for minute in range(-24 * 60, 48 * 60)}
        my_predbat.octopus_saving_slots = []
        my_predbat.octopus_free_slots = []
        start = my_predbat.midnight_utc + timedelta(hours=22)
        my_predbat.octopus_slots = [[{"start": start.isoformat(), "end": (start + timedelta(minutes=30)).isoformat(), "charge_in_kwh": -3.0, "source": "smart-charge", "location": "AT_HOME"}]]
        rebuild_io_rates(my_predbat)
        if my_predbat.rate_import[22 * 60] >= 30.0 or my_predbat.rate_import[21 * 60] != 30.0:
            print("ERROR: the dispatch minutes should be cheaper and others unchanged, got {} {}".format(my_predbat.rate_import[22 * 60], my_predbat.rate_import[21 * 60]))
            return 1
    finally:
        for name, value in saved.items():
            setattr(my_predbat, name, value)
    return 0


def run_marker(time_text, minutes_now):
    """A log's "PredBat - update" line for a run at time_text (local, +00:00) and minutes_now."""
    return "{}.000000: --------------- PredBat - update at {}+00:00 with clock skew 0 minutes, minutes now {}".format(time_text, time_text, minutes_now)


def soc_line(time_text):
    """An inverter SoC line, which every kept run needs."""
    return "{}.100000: Inverter 0 SoC: 10.00kWh 55%, current charge rate 9200W, current discharge rate 9660W, current battery power 0W".format(time_text)


def capture_lines(my_predbat, function):
    """Run function with my_predbat.log captured, returning what it logged, timestamped as the live log is."""
    lines = []
    missing = object()
    previous = my_predbat.__dict__.get("log", missing)
    my_predbat.log = lambda message, *args, **kwargs: lines.append(str(message))
    try:
        function()
    finally:
        if previous is missing:
            del my_predbat.log
        else:
            my_predbat.log = previous
    return lines


def test_battery_temperature_round_trip(my_predbat):
    """The forecast live plans with on each run is the one the replay rebuilds: from a line, from a line carried past a dropped
    run, from the last line moved on when nothing was logged, and across midnight."""
    missing = object()
    saved = {key: my_predbat.__dict__.get(key, missing) for key in ("minutes_now", "forecast_minutes", "midnight_utc", "battery_temperature_prediction", "replay_temperature_logged")}
    failed = 0
    try:
        my_predbat.forecast_minutes = 30
        my_predbat.midnight_utc = datetime(2026, 11, 16, tzinfo=timezone.utc)
        my_predbat.replay_temperature_logged = None
        # Live's forecast at each run: (time, minutes_now, prediction); the 23:55 run is dropped (no SoC line)
        live = [
            ("2026-11-16 23:40:00", 1420, {0: 14.2, 5: 14.6, 10: 15.1, 15: 15.4, 20: 15.9, 25: 16.3}, True),
            ("2026-11-16 23:45:00", 1425, {0: 14.9, 5: 15.2, 10: 15.6, 15: 15.8, 20: 16.1, 25: 16.7}, True),
            ("2026-11-16 23:50:00", 1430, {0: 15.2, 5: 15.6, 10: 15.6, 15: 17.0, 20: 17.2, 25: 17.3}, True),
            ("2026-11-16 23:55:00", 1435, {0: 15.5, 5: 16.2, 10: 17.1, 15: 17.4, 20: 17.9, 25: 18.0}, False),
            ("2026-11-17 00:00:00", 0, {0: 16.0, 5: 17.0, 10: 17.5, 15: 17.9, 20: 18.0, 25: 18.0}, True),
        ]
        text = []
        expected = []
        for time_text, minutes_now, prediction, kept in live:
            if minutes_now == 0:
                my_predbat.midnight_utc += timedelta(days=1)
            my_predbat.minutes_now = minutes_now
            my_predbat.battery_temperature_prediction = prediction
            text.append(run_marker(time_text, minutes_now))
            text += ["{}.050000: {}".format(time_text, line) for line in capture_lines(my_predbat, my_predbat.log_replay_battery_temperature)]
            if kept:
                text.append(soc_line(time_text))
                expected.append({minute: forecast_grid_temperatures(prediction, 5)[minute // 5] for minute in prediction})
        # 23:45 needs no line (the 23:40 one moved on gives it); the dropped 23:55 run's line must reach 00:00, which logs its own
        logged_at = [line[11:16] for line in text if "battery temperature forecast changed" in line]
        if logged_at != ["23:40", "23:50", "23:55", "00:00"]:
            print("ERROR: expected temperature lines at 23:40, 23:50, 23:55 and 00:00, got {}".format(logged_at))
            failed += 1
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "predbat.log")
            with open(path, "w") as handle:
                handle.write("\n".join(text) + "\n")
            runs = parse_log(path)
        bat = SimpleNamespace(
            minutes_now=1415, now_utc=datetime(2026, 11, 16, 23, 35, tzinfo=timezone.utc), midnight_utc=datetime(2026, 11, 16, tzinfo=timezone.utc), forecast_minutes=30, load_minutes={}, import_today={}, export_today={}, pv_today={}, inverters=[], rate_export={}, soc_max=18.0, load_forecast=None, load_forecast_array=[], car_charging_slots=[], replay_temperature_line=None
        )
        prev = {"today": None, "force": None, "time": "2026-11-16 23:35:00+00:00"}
        for index, run in enumerate(runs):
            if run["minutes_now"] == 0:
                roll_over_midnight(bat)
            apply_run(bat, prev, run)
            prev = run
            if bat.battery_temperature_prediction != expected[index]:
                print("ERROR: run at {} replayed the forecast {}, live planned with {}".format(run["time"], bat.battery_temperature_prediction, expected[index]))
                failed += 1
        # With no line in a run, the last one is moved on with the clock
        bat.minutes_now = 10
        apply_run(bat, prev, {"time": "2026-11-17 00:10:00+00:00", "minutes_now": 10, "soc": ("10.0", "55", "0")})
        if bat.battery_temperature_prediction != {0: 17, 5: 17, 10: 18, 15: 18, 20: 18, 25: 18}:
            print("ERROR: the last line should be moved on to 00:10: {}".format(bat.battery_temperature_prediction))
            failed += 1
        # A line logged by a dropped run, with the next kept run logging none, carries to that run
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "predbat.log")
            with open(path, "w") as handle:
                handle.write("\n".join([
                    run_marker("2026-11-17 00:20:00", 20),
                    "2026-11-17 00:20:00.050000: Replay input: battery temperature forecast changed, whole degrees every 5 minutes from 00:20 [[9, 2], [10, 4]]",
                    run_marker("2026-11-17 00:25:00", 25),
                    soc_line("2026-11-17 00:25:00"),
                ]) + "\n")
            carried = parse_log(path)
        bat.replay_temperature_line = None
        apply_run(bat, {"today": None, "force": None, "time": "2026-11-17 00:20:00+00:00"}, carried[0])
        if len(carried) != 1 or bat.battery_temperature_prediction != {0: 9, 5: 10, 10: 10, 15: 10, 20: 10, 25: 10}:
            print("ERROR: a dropped run's temperature line should carry to the next kept run: {}".format(bat.battery_temperature_prediction))
            failed += 1
        # A line carried over from before midnight moves back a day
        bat.replay_temperature_line = None
        apply_run(bat, {"today": None, "force": None, "time": "2026-11-17 00:10:00+00:00"}, {"time": "2026-11-17 00:15:00+00:00", "minutes_now": 15, "soc": ("10.0", "55", "0"), "temperature": (1435, 5, [15, 16, 17, 17, 17, 18])})
        if bat.replay_temperature_line[0] != -5 or bat.battery_temperature_prediction != {0: 17, 5: 18, 10: 18, 15: 18, 20: 18, 25: 18}:
            print("ERROR: a line from before midnight should move back a day: {} {}".format(bat.replay_temperature_line, bat.battery_temperature_prediction))
            failed += 1
    finally:
        for key, value in saved.items():
            if value is missing:
                my_predbat.__dict__.pop(key, None)
            else:
                setattr(my_predbat, key, value)
    return failed


def test_grid_degrees_plan_alike():
    """rate_grid_curve gives a reading and the degree the temperature line logs for it the same curve - what lets the line
    carry degrees rather than readings: exact 0, either side of freezing, past both ends of the grid, and fractional readings."""
    learned = {"temp_low": -5, "rows": [[0.2 + 0.01 * row] * 101 for row in range(30)]}
    learned["zero_row"] = [0.99] * 101
    manual = {"temp_low": -20, "rows": [[1.0] * 101 for _ in range(61)], "zero_row": [1.0] * 101, "caps": [0.1 + 0.01 * degree for degree in range(61)], "zero_cap": 0.33}
    failed = 0
    for grid in (combine_rate_grid(learned, manual), manual, combine_rate_grid(dict(learned, temp_low=None, rows=learned["rows"][:1]), manual), None):
        for reading in (0, 0.0, 0.4, -0.4, 0.99, -0.99, 1.0, 12.7, -3.5, -20.0, -27.3, 40.0, 45.6, 18):
            degree = forecast_grid_temperatures({0: reading}, 5)[0]
            if rate_grid_curve(grid, reading, rated=0.1) != rate_grid_curve(grid, degree, rated=0.1):
                print("ERROR: reading {} and its logged degree {} give different curves".format(reading, degree))
                failed += 1
    return failed


def test_rate_grids_round_trip(my_predbat):
    """
    A learned grid logged live is the one the replay plans with: the engine grid rate_grids() builds from it matches live's.

    Covers both shapes fit_rate_grid makes: a grid by temperature, and the single row (temp_low None) of an install with
    no battery temperature history, which grid_row() reads by a different branch.
    """
    by_temperature = {"temp_low": 5, "rows": [[1.0] * 80 + [0.4] * 21, [1.0] * 90 + [0.5] * 11], "cells": 40, "days": 5, "segments": 300, "temp_range": [5, 6]}
    by_temperature["zero_row"] = by_temperature["rows"][-1]
    single_row = {"temp_low": None, "rows": [[1.0] * 85 + [0.45] * 16], "cells": 20, "days": 3, "segments": 150, "temp_range": None}
    single_row["zero_row"] = single_row["rows"][0]
    failed = 0
    for name, charge in (("by temperature", by_temperature), ("single row", single_row)):
        if learned_grid_from_log(learned_grid_to_log(charge)) != charge:
            print("ERROR: the {} learned grid should come back from its log form unchanged".format(name))
            failed += 1
        failed += rate_grid_round_trip(my_predbat, name, charge)
    return failed


def rate_grid_round_trip(my_predbat, name, charge):
    """Log a learned charge grid as live does, replay the line from a yaml with nothing learned, and check the engine grids match live's."""
    missing = object()
    saved = {key: my_predbat.__dict__.get(key, missing) for key in ("battery_rate_grid_learned", "replay_rate_grids_signature", "battery_rate_grid_auto")}
    failed = 0
    try:
        my_predbat.battery_rate_grid_auto = True
        my_predbat.replay_rate_grids_signature = None
        my_predbat.battery_rate_grid_learned = {"charge": charge, "discharge": None}
        live_grids = my_predbat.rate_grids()
        lines = capture_lines(my_predbat, my_predbat.log_replay_rate_grids)
        text = [run_marker("2026-11-16 10:00:00", 600), soc_line("2026-11-16 10:00:00")] + ["2026-11-16 10:00:00.050000: " + line for line in lines]
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "predbat.log")
            with open(path, "w") as handle:
                handle.write("\n".join(text) + "\n")
            run = parse_log(path)[0]
        # The replay starts from a yaml with nothing learned
        my_predbat.battery_rate_grid_learned = {}
        if my_predbat.rate_grids() == live_grids:
            print("ERROR: the test needs the {} learned grid to change the engine grid".format(name))
            failed += 1
        apply_logged_rate_grids(my_predbat, run["rate_grids"])
        if my_predbat.rate_grids() != live_grids:
            print("ERROR: the replayed engine grids should be live's for the {} learned grid".format(name))
            failed += 1
    finally:
        for key, value in saved.items():
            if value is missing:
                my_predbat.__dict__.pop(key, None)
            else:
                setattr(my_predbat, key, value)
        my_predbat.rate_grids()
    return failed


def run_replay_forward_tests(my_predbat):
    """Run every forward replay test, returning a non-zero count on failure."""
    failed = 0
    failed += test_parse_windows()
    failed += test_parse_log()
    failed += test_shift_counter()
    failed += test_set_export_window()
    failed += test_summarise()
    failed += test_plan_state_now()
    failed += test_chart_replay()
    failed += test_simulate_soc(my_predbat)
    failed += test_add_gap_totals()
    failed += test_pv_outcome_helpers(my_predbat)
    failed += test_logged_load_divergence(my_predbat)
    failed += test_soc_rms_error()
    failed += test_version_change()
    failed += test_replay_inputs()
    failed += test_parse_override()
    failed += test_apply_overrides(my_predbat)
    failed += test_rescan_rate_stats(my_predbat)
    failed += test_parse_log_midnight()
    failed += test_counter_gain()
    failed += test_shift_day_series()
    failed += test_roll_over_midnight()
    failed += test_set_export_window_after_midnight()
    failed += test_parse_log_invalid_plan()
    failed += test_apply_run_clears_p90_signatures()
    failed += test_clocks_go_back()
    failed += test_outcome_minutes_across_clock_change()
    failed += test_replay_runs_reads_outcome_by_real_time()
    failed += test_replay_state_and_rates()
    failed += test_replay_inday_carry()
    failed += test_apply_logged_rates_from_before_midnight()
    failed += test_load_exact()
    failed += test_load_compact()
    failed += test_pv_exact()
    failed += test_cars_input()
    failed += test_inverter_input()
    failed += test_rate_sessions_input()
    failed += test_dispatch_input()
    failed += test_withdrawn_slots_and_first_gap()
    failed += test_replay_records()
    failed += test_model_car_charging_now(my_predbat)
    failed += test_old_log_formats()
    failed += test_rebuild_io_rates(my_predbat)
    failed += test_multi_inverter_soc()
    failed += test_battery_temperature_round_trip(my_predbat)
    failed += test_rate_grids_round_trip(my_predbat)
    failed += test_grid_degrees_plan_alike()
    return failed
