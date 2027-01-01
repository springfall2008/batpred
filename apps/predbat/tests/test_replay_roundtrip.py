# fmt: off
# pylint: disable=line-too-long
"""Round trip: run Predbat's main loop against the dummy inverter, then replay the log it wrote and expect the same plans.

Every cycle Predbat logs the inputs a replay needs ("Replay input:" lines) alongside its plan. Replaying that log from a
debug yaml taken during the run must reproduce each re-plan line for line; a plan input that is not logged, or one the
replay does not apply, shows up as the first run whose plan lines differ. Both halves come from the code under test, so
nothing here goes stale when the planning algorithm changes.

The run uses its own PredBat instance and a temporary directory, so it leaves the shared fixture and the working
directory as it found them.

To debug a failure, set REPLAY_ROUNDTRIP_KEEP to a directory to keep the run's log, the replay's log and the debug yaml
there, REPLAY_ROUNDTRIP_YAML_AT to an HH:MM to start the replay from a yaml taken at that run rather than the first,
and REPLAY_ROUNDTRIP_DUMP_AT to an HH:MM to also write a debug yaml from the run and from the replay at that run
(dump_live_*.yaml, dump_replay_*.yaml), for comparing key by key.
"""

import json
import math
import os
import tempfile
from datetime import datetime, timedelta
from unittest.mock import patch

import pytz

from dummy_inverter import DummyInverter
from inverter import Inverter
from predbat import PredBat
from tests.replay_forward import capture_log, plan_trace, replay_forward, trace_differences, rescan_rate_stats, outcome_summary
from tests.test_single_debug import rescan_rate_windows, rebuild_load_pv_models
from tests.test_infra import FIXTURE_MINUTES_NOW, TestHAInterface

TIMEZONE = "Europe/London"
# Days of synthetic history behind the dummy's cumulative sensors, enough for the weighted-bucket load forecast
HISTORY_DAYS = 8
# Totals the dummy's cumulative sensors start the run at, so the history behind them stays positive
START_TOTALS = {"load": 1000.0, "pv": 2000.0, "import": 600.0, "export": 400.0}


def new_predbat(config_root):
    """A PredBat on a test HA interface, built as the shared fixture is, writing its files under config_root."""
    my_predbat = PredBat()
    my_predbat.states = {}
    my_predbat.reset()
    my_predbat.update_time()
    my_predbat.minutes_now = FIXTURE_MINUTES_NOW
    my_predbat.now_utc = my_predbat.midnight_utc + timedelta(minutes=FIXTURE_MINUTES_NOW)
    my_predbat.ha_interface = TestHAInterface()
    my_predbat.ha_interface.base = my_predbat
    my_predbat.ha_interface.history_enable = False
    my_predbat.auto_config()
    # inverter_type no longer defaults to GE, so name it for the tests that never set one
    my_predbat.args["inverter_type"] = ["GE"]
    my_predbat.load_user_config()
    my_predbat.fetch_config_options()
    my_predbat.config_root = config_root
    my_predbat.config_root_p = config_root
    my_predbat.save_restore_dir = config_root
    # Never reach out to GitHub from a test
    my_predbat.download_predbat_releases = lambda *args, **kwargs: None
    # ...or to the Octopus free electricity page, which the fixture's octopus_free_url would fetch
    my_predbat.download_octopus_free = lambda url: []
    return my_predbat


def set_clock(my_predbat, when):
    """Point update_time() at when (local time) through the clock skew, and return it as an aware datetime.

    The skew is rounded up so update_time()'s floor to the 5-minute step lands on when, not the step before. The
    harness never calls update_time() itself, as that logs a run marker.
    """
    tz = pytz.timezone(TIMEZONE)
    target = tz.localize(when)
    my_predbat.args["clock_skew"] = int(math.ceil((target - datetime.now(tz)).total_seconds() / 60.0))
    my_predbat.now_utc = target
    return target


def sync_controls(my_predbat, dummy):
    """Copy what Predbat wrote to the dummy's control entities into the dummy's model."""
    for direction, field in dummy.control_fields():
        entity_id = dummy.control_info(direction, field)[0]
        value = my_predbat.ha_interface.get_state(entity_id)
        if value is not None:
            dummy.update_control(entity_id, value)


def kw_at(profile, minute):
    """kW from a profile of values spread evenly across the day, at an absolute minute."""
    return float(profile[(minute % (24 * 60)) * len(profile) // (24 * 60)])


def make_history(my_predbat, dummy, load_profile, pv_profile):
    """A get_history replacement: the dummy's cumulative sensors as if the profiles had run for HISTORY_DAYS, the current state otherwise.

    Import and export are a flat share of load and PV, which only the history (not the plan) reads.
    """
    tz = pytz.timezone(TIMEZONE)
    sensors = {"load_lifetime": (load_profile, 1.0), "pv_lifetime": (pv_profile, 1.0), "grid_import_lifetime": (load_profile, 0.6), "grid_export_lifetime": (pv_profile, 0.2)}

    def get_history(entity_id, now=None, days=30):
        """Synthetic history ending now, oldest first, five minutes apart."""
        now = my_predbat.now_utc
        current = my_predbat.ha_interface.get_state(entity_id)
        profile = None
        for name, series in sensors.items():
            if entity_id == dummy.entity("sensor", name):
                profile = series
        span = min(days, HISTORY_DAYS) * 24 * 60
        now_minute = now.hour * 60 + now.minute
        totals = {}
        if profile:
            # Walk back from now, taking off what the profile drew in each 5-minute step
            total = float(current or 0)
            for back in range(0, span + 1, 5):
                totals[back] = total
                total -= kw_at(profile[0], now_minute - back - 5) * profile[1] * 5 / 60.0
        # Each entity keeps its own unit: a power sensor read as kWh turns 500 W into 500 kW
        unit = my_predbat.ha_interface.get_state(entity_id, attribute="unit_of_measurement") or None
        points = []
        for back in range(span, -1, -5):
            stamp = (now - timedelta(minutes=back)).astimezone(tz).isoformat()
            if profile:
                state = round(totals[back], 4)
            else:
                # Status-like entities are read as text, and an unset one as unknown
                state = "unknown" if current is None else current
            points.append({"state": state, "last_updated": stamp, "last_changed": stamp, "attributes": {"unit_of_measurement": unit} if unit else {}})
        return [points]

    return get_history


def publish_pv_forecast(my_predbat, start, pv_profile):
    """Publish a PV forecast of pv_profile (kW across the day) repeated over three days, as the forecast sensor holds it.

    p50 is the profile itself, which the dummy inverter also generates, so the forecast is perfect; p10 and p90 are
    fixed fractions of it, so the plan's uncertainty models have a spread to work with.
    """
    midnight = pytz.timezone(TIMEZONE).localize(datetime(start.year, start.month, start.day))
    forecast, forecast10, forecast90 = {}, {}, {}
    for minute in range(0, 3 * 24 * 60, 5):
        per_minute = kw_at(pv_profile, minute) / 60.0
        forecast[str(minute)] = round(per_minute, 6)
        forecast10[str(minute)] = round(per_minute * 0.6, 6)
        forecast90[str(minute)] = round(per_minute * 1.2, 6)
    attributes = {"forecast": forecast, "forecast10": forecast10, "forecast90": forecast90, "relative_time": midnight.strftime("%Y-%m-%dT%H:%M:%S%z")}
    my_predbat.ha_interface.set_state("sensor.{}_pv_forecast_raw".format(my_predbat.prefix), "on", attributes=attributes)


def roundtrip(start, cycles, load_profile, pv_profile, battery, folder):
    """Run cycles of update_pred() from start against the dummy inverter, then replay the log; return (live trace, replayed trace).

    load_profile and pv_profile are kW spread evenly across the day; with no pv_profile there is no PV forecast and the
    dummy generates no PV. battery is the dummy inverter's settings over a 50% starting SoC.
    """
    my_predbat, yaml_path, log_path, live_lines = record_live(start, cycles, load_profile, pv_profile, battery, folder)
    dump_at = os.environ.get("REPLAY_ROUNDTRIP_DUMP_AT")
    replay_lines = []
    capture_log(my_predbat, replay_lines)
    if dump_at:
        replay_forward(my_predbat, yaml_path, log_path, until=dump_at, quiet=True)
        # The replay's derived state is rebuilt as a live run's is before its yaml is written
        rescan_rate_stats(my_predbat)
        rescan_rate_windows(my_predbat)
        rebuild_load_pv_models(my_predbat)
        dump_yaml(my_predbat, folder, "dump_replay")
        replay_lines.clear()
    replay_forward(my_predbat, yaml_path, log_path, quiet=True)
    with open(os.path.join(folder, "replay.log"), "w") as handle:
        handle.write("\n".join(replay_lines) + "\n")
    return plan_trace(live_lines), plan_trace(replay_lines, replay=True)


def record_live(start, cycles, load_profile, pv_profile, battery, folder):
    """Run cycles of update_pred() from start against the dummy inverter, writing a debug yaml and the log into folder.

    Returns (the instance, the yaml's path, the log's path, the log's lines). The arguments are roundtrip()'s.
    """
    my_predbat = new_predbat(folder)
    config = {"soc_initial": 50, "load": load_profile, "pv_peak": 0.0}
    config.update(battery)
    dummy = DummyInverter(my_predbat, config=config)
    dummy.totals.update(START_TOTALS)
    my_predbat.ha_interface.get_history = make_history(my_predbat, dummy, load_profile, pv_profile or [0.0])
    if pv_profile:
        publish_pv_forecast(my_predbat, start, pv_profile)
    my_predbat.args["rates_import"] = [{"start": "00:30:00", "end": "05:30:00", "rate": 7.5}, {"start": "05:30:00", "end": "00:30:00", "rate": 30.0}]
    my_predbat.args["rates_export"] = [{"start": "00:00:00", "end": "00:00:00", "rate": 15.0}]
    # The weighted-bucket load forecast, as a live install without Load ML uses; the fixture's apps.yaml names a
    # GivTCP load forecast sensor that does not exist here
    my_predbat.args["days_previous_auto"] = True
    my_predbat.args["load_forecast_only"] = False
    my_predbat.args.pop("load_forecast", None)
    live_lines = []
    capture_log(my_predbat, live_lines)
    yaml_path = None
    dump_at = os.environ.get("REPLAY_ROUNDTRIP_DUMP_AT")
    set_clock(my_predbat, start)
    dummy.publish_controls()
    dummy.automatic_config()
    for cycle in range(cycles):
        set_clock(my_predbat, start + timedelta(minutes=5 * cycle))
        sync_controls(my_predbat, dummy)
        dummy.step(dummy.minutes_absolute())
        dummy.publish()
        # The inverter's clock is checked against the real one, not the simulated one
        my_predbat.ha_interface.set_state(dummy.entity("sensor", "time"), datetime.now(pytz.timezone(TIMEZONE)).strftime("%Y-%m-%d %H:%M:%S"))
        # The harness steps the clock itself, so the inverter's settle and poll waits must not pass in real time: the 30s
        # settle after each export window change alone left the day's run idle for many minutes
        with patch.object(Inverter, "sleep", lambda self, seconds: None):
            my_predbat.update_pred(scheduled=True)
        yaml_at = os.environ.get("REPLAY_ROUNDTRIP_YAML_AT")
        if (cycle == 0 and not yaml_at) or (yaml_at and my_predbat.now_utc.strftime("%H:%M") == yaml_at and yaml_path is None):
            my_predbat.create_debug_yaml()
            yaml_path = os.path.join(folder, "debug", "predbat_debug_{}.yaml".format(my_predbat.now_utc.strftime("%H_%M_%S")))
        if dump_at and cycle and my_predbat.now_utc.strftime("%H:%M") == dump_at:
            dump_yaml(my_predbat, folder, "dump_live")
    log_path = os.path.join(folder, "predbat.log")
    with open(log_path, "w") as handle:
        handle.write("\n".join(live_lines) + "\n")
    return my_predbat, yaml_path, log_path, live_lines


def dump_yaml(my_predbat, folder, prefix):
    """Write a debug yaml of my_predbat's state into folder, named prefix_HH_MM_SS.yaml."""
    # Restoring a yaml for the replay points config_root back at the working directory
    my_predbat.config_root = folder
    my_predbat.config_root_p = folder
    my_predbat.create_debug_yaml()
    stamp = my_predbat.now_utc.strftime("%H_%M_%S")
    os.replace(os.path.join(folder, "debug", "predbat_debug_{}.yaml".format(stamp)), os.path.join(folder, "{}_{}.yaml".format(prefix, stamp)))


def check_roundtrip(name, start, cycles, load_profile, pv_profile=None, battery=None):
    """Run a round trip and report any re-plan whose plan lines differ; returns the number of failures."""
    keep = os.environ.get("REPLAY_ROUNDTRIP_KEEP")
    if keep:
        os.makedirs(keep, exist_ok=True)
        live, replayed = roundtrip(start, cycles, load_profile, pv_profile, battery or {"battery_size": 10}, os.path.abspath(keep))
    else:
        with tempfile.TemporaryDirectory() as folder:
            live, replayed = roundtrip(start, cycles, load_profile, pv_profile, battery or {"battery_size": 10}, folder)
    compared = [label for label, lines in replayed.items() if lines]
    differences = trace_differences(live, replayed)
    if not compared:
        print("ERROR: {}: the replay re-planned on no runs, so nothing was compared".format(name))
        return 1
    if differences:
        label, live_lines, replayed_lines = differences[0]
        print("ERROR: {}: {} of {} replayed re-plans differ from the log, first at {}".format(name, len(differences), len(compared), label))
        for live_line, replayed_line in zip(live_lines or [], replayed_lines):
            if live_line != replayed_line:
                print("  log:    {}\n  replay: {}".format(live_line, replayed_line))
                break
        return 1
    print("{}: {} replayed re-plans match the log line for line".format(name, len(compared)))
    return 0


def day_profiles():
    """The recorded day's load and PV as kW profiles from midnight (288 five-minute values each), and its start time."""
    with open(os.path.join(os.path.dirname(__file__), "replay_roundtrip_day.json")) as handle:
        day = json.load(handle)
    step = day["step_minutes"]
    start_minute = int(day["start"][:2]) * 60 + int(day["start"][3:5])
    steps = len(day["load_kwh"])

    def profile(series):
        """kW from midnight, rotated from the recording's start."""
        return [series[((index * step - start_minute) // step) % steps] * 60.0 / step for index in range(steps)]

    return profile(day["load_kwh"]), profile(day["pv_kwh"]), start_minute


def run_replay_roundtrip_tests(my_predbat):
    """An hour of the main loop against the dummy inverter with flat load, replayed from a yaml taken after the first cycle."""
    return check_roundtrip("Round trip, one hour", datetime(2026, 6, 21, 6, 0), 13, [0.5])


def run_replay_roundtrip_day_tests(my_predbat):
    """A recorded day of real load and PV, midday to midday so the replay crosses midnight, on an 18 kWh battery."""
    load_profile, pv_profile, start_minute = day_profiles()
    start = datetime(2026, 10, 4) + timedelta(minutes=start_minute)
    cycles = int(os.environ.get("REPLAY_ROUNDTRIP_CYCLES", 24 * 12 + 1))
    return check_roundtrip("Round trip, 24 hours", start, cycles, load_profile, pv_profile, {"battery_size": 18.08, "battery_rate_max": 5500, "inverter_limit": 6000, "export_limit": 6000})


def test_replay_pv_outcome_all_wiring():
    """--replay_pv_outcome all replays every outcome in order, each after the first on a fresh instance, with its suffix.

    The replay itself is stubbed, so this pins run_log_replays' wiring only; run_replay_pv_outcome_tests covers the
    replays. Also checks the flag is refused without both --debug_file and --replay_log.
    """
    # Imported here: unit_test imports this module, so a top level import would be circular
    from types import SimpleNamespace

    from unit_test import run_log_replays

    failed = 0
    first = object()
    made = []
    calls = []

    def new_instance():
        """A distinct stand-in instance per outcome."""
        made.append(object())
        return made[-1]

    def replay(instance, args, overrides, outcome, suffix):
        """Record the call and return a summary naming the outcome."""
        calls.append((instance, outcome, suffix))
        return {"outcome": outcome}

    args = SimpleNamespace(replay_pv_outcome="all", debug_file="d.yaml", replay_log="p.log")
    results = run_log_replays(first, args, {}, new_instance=new_instance, replay=replay)
    if [call[1] for call in calls] != ["actual", "pv10", "pv50", "pv90"] or [call[2] for call in calls] != ["actual", "pv10", "pv50", "pv90"]:
        print("ERROR: all should replay actual, pv10, pv50, pv90 in order, each with its own suffix, got {}".format([(call[1], call[2]) for call in calls]))
        failed += 1
    if calls[0][0] is not first or [call[0] for call in calls[1:]] != made or len(made) != 3:
        print("ERROR: the first outcome should use the instance given and each later one a fresh instance")
        failed += 1
    if [name for name, _ in results] != ["actual", "pv10", "pv50", "pv90"]:
        print("ERROR: all should return a summary per outcome, got {}".format(results))
        failed += 1
    calls.clear()
    run_log_replays(first, SimpleNamespace(replay_pv_outcome="pv50", debug_file="d.yaml", replay_log="p.log"), {}, new_instance=new_instance, replay=replay)
    if calls != [(first, "pv50", None)]:
        print("ERROR: a single outcome should replay once on the instance given, with no suffix, got {}".format(calls))
        failed += 1
    for missing in ({"debug_file": None, "replay_log": "p.log"}, {"debug_file": "d.yaml", "replay_log": None}):
        try:
            run_log_replays(first, SimpleNamespace(replay_pv_outcome="all", **missing), {}, new_instance=new_instance, replay=replay)
            print("ERROR: --replay_pv_outcome without {} should be refused".format(" and ".join(name for name, value in missing.items() if not value)))
            failed += 1
        except ValueError:
            pass
    return failed


def run_replay_pv_outcome_tests(my_predbat):
    """A closed-loop replay of an hour of midday PV, once per forecast case: the PV fed in follows the yaml's forecast.

    The harness forecast's p50 is exactly what the dummy generated, with p10 at 0.6 and p90 at 1.2 times it. PV steps
    from 2 kW to 4 kW half way through the hour, so each run's PV so far pins the gaps to the right minutes. More PV
    must leave more energy stored or exported for no more cost. Each case replays on a fresh instance, as --replay_pv_outcome all
    does.
    """
    # Half-hourly kW: 2 kW from 11:00, 4 kW from 11:30 to 16:00, against a flat 0.5 kW load, so the 10 kWh battery
    # charges but does not fill in the hour
    pv_profile = [0.0] * 22 + [2.0] + [4.0] * 9 + [0.0] * 16
    failed = 0
    with tempfile.TemporaryDirectory() as folder:
        _, yaml_path, log_path, _ = record_live(datetime(2026, 6, 21, 11, 0), 13, [0.5], pv_profile, {"battery_size": 10}, folder)
        try:
            replay_forward(new_predbat(folder), yaml_path, log_path, quiet=True, pv_outcome="pv10")
            print("ERROR: a PV outcome without simulate should be refused")
            failed += 1
        except ValueError:
            pass
        results, pv_at = {}, {}
        for outcome in ("pv10", "pv50", "pv90"):
            replayer = new_predbat(folder)
            rows = replay_forward(replayer, yaml_path, log_path, quiet=True, simulate=True, pv_outcome=outcome)
            results[outcome] = outcome_summary(replayer, rows)
            pv_at[outcome] = [row["pv_kwh"] for row in rows]
    failed += test_replay_pv_outcome_all_wiring()
    pv10, pv50, pv90 = results["pv10"], results["pv50"], results["pv90"]
    print("PV outcome replay: " + ", ".join("{} PV {} kWh end SoC {} kWh cost {}p after end value {}p".format(name, summary["pv_kwh"], summary["end_soc_kwh"], summary["cost_p"], summary["cost_less_end_value_p"]) for name, summary in results.items()))
    # The yaml is taken at 11:00 and the runs follow every 5 minutes, so by the 6th run (11:30) PV50 has fed half an
    # hour at 2 kW, and by the 12th (12:00) another half hour at 4 kW. A gap read a step early or late misses by 0.17 kWh
    for run, when, expected in ((6, "11:30", 1.0), (12, "12:00", 3.0)):
        got = pv_at["pv50"][run - 1] if len(pv_at["pv50"]) >= run else None
        if got is None or abs(got - expected) > 0.02:
            print("ERROR: by {} the PV50 outcome had fed {} kWh, expected {} kWh".format(when, got, expected))
            failed += 1
    for name, summary, ratio in (("PV10", pv10, 0.6), ("PV90", pv90, 1.2)):
        if not math.isclose(summary["pv_kwh"], pv50["pv_kwh"] * ratio, rel_tol=0.01):
            print("ERROR: the {} outcome fed {} kWh, expected {} times PV50's {} kWh".format(name, summary["pv_kwh"], ratio, pv50["pv_kwh"]))
            failed += 1
    # The plan is free to sell the extra PV rather than store it, so what is left in the battery alone need not rise
    kept = [summary["end_soc_kwh"] + summary["export_kwh"] - summary["import_kwh"] for summary in (pv10, pv50, pv90)]
    if not kept[0] < kept[1] < kept[2]:
        print("ERROR: more PV should leave more energy stored or exported, got {:.3f} / {:.3f} / {:.3f} kWh for PV10 / PV50 / PV90".format(*kept))
        failed += 1
    if not pv10["cost_less_end_value_p"] >= pv50["cost_less_end_value_p"] >= pv90["cost_less_end_value_p"]:
        print("ERROR: more PV should not cost more, got {} / {} / {}p for PV10 / PV50 / PV90".format(pv10["cost_less_end_value_p"], pv50["cost_less_end_value_p"], pv90["cost_less_end_value_p"]))
        failed += 1
    return failed
