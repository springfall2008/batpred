# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""
Tests for load_exclude_sessions (#1564): the record of when sessions and one-off rate overrides ran, and leaving their
load out of the standard load forecasts, the in-day adjustment and the Load ML history.
"""

from datetime import datetime, timedelta, timezone

from const import BATTERY_RATE_GRID_LOAD_WAIT_MINUTES, PREDICT_STEP
from load_sessions import LOAD_SESSION_STORE_MODULE, LOAD_SESSION_STORE_NAME, merge_session_windows, parse_session_window
from tests.test_fetch_sensor_data import _Components, _run_fetch
from utils import MinuteArray

DAY = 24 * 60
NORMAL = 0.01  # kWh a minute
SPIKE = 0.1


class FakeStorage:
    """In-memory storage component, which can be made to look unreachable: load gives None and save False."""

    def __init__(self, data=None):
        """Start with data saved, or nothing."""
        self.data = data
        self.down = False
        self.loads = 0
        self.saves = 0

    async def load(self, module, filename):
        """The saved data, or None when there is none or the store is down. Only the sessions are held, as a full fetch reads other records too."""
        if (module, filename) != (LOAD_SESSION_STORE_MODULE, LOAD_SESSION_STORE_NAME):
            return None
        self.loads += 1
        return None if self.down else self.data

    async def save(self, module, filename, data, format="yaml", expiry=None):
        """Keep the sessions unless the store is down."""
        if (module, filename) != (LOAD_SESSION_STORE_MODULE, LOAD_SESSION_STORE_NAME):
            return True
        self.saves += 1
        if self.down:
            return False
        self.data = data
        return True


def check(failed, condition, message):
    """Print an error and return True when condition is False, else the failure state so far."""
    if not condition:
        print("ERROR: {}".format(message))
        return True
    return failed


def set_clock(p, minutes_now=12 * 60):
    """Put the instance on a fixed winter day, so no clock change is near."""
    p.midnight_utc = datetime(2026, 1, 15, tzinfo=timezone.utc)
    p.local_tz = timezone.utc
    p.minutes_now = minutes_now
    p.now_utc = p.midnight_utc + timedelta(minutes=minutes_now)


def at(p, minute):
    """The time a number of minutes after midnight today, in UTC."""
    return p.midnight_utc + timedelta(minutes=minute)


def event(p, start, end, **extra):
    """An Octopus session slot between two minutes from midnight."""
    return dict(start=at(p, start).isoformat(), end=at(p, end).isoformat(), rate=0, **extra)


def load_history(p, days, spikes):
    """A load history of NORMAL a minute, apart from SPIKE in each (start, end) window given in minutes from midnight today."""
    size = days * DAY + 10
    data = {size - 1: 0.0}
    for index in range(size - 2, -1, -1):
        minute = p.minutes_now - index - 1  # Index i is the minute ending i minutes ago
        data[index] = data[index + 1] + (SPIKE if any(start <= minute < end for start, end in spikes) else NORMAL)
    return MinuteArray(data, size)


def set_sessions(p, windows):
    """Record windows given in minutes from midnight today, and turn the switch on."""
    p.load_session_windows = [(at(p, start), at(p, end)) for start, end in windows]
    p.load_exclude_sessions = True
    p.load_session_minutes = p.load_session_minutes_at(p.now_utc)


def set_plain_load(p):
    """No car, iBoost or base load, so the load is what the history holds."""
    p.car_charging_hold = False
    p.car_charging_energy = {}
    p.iboost_energy_subtract = False
    p.iboost_energy_today = {}
    p.load_exclude_energy = {}
    p.base_load = 0.0


def reset_sources(p):
    """No sessions or overrides from any source, and nothing recorded."""
    p.load_sessions_reset()
    p.octopus_free_slots = []
    p.octopus_saving_slots = []
    p.axle_sessions = []
    p.manual_import_rates = {}
    p.manual_export_rates = {}
    p.plan_interval_minutes = 30
    p.components = None


def _windows(p):
    """parse_session_window() refuses what it cannot use and merge_session_windows() joins what touches."""
    failed = False
    window = parse_session_window("2026-01-15T13:00:00+01:00", "2026-01-15T13:00:00Z")
    failed = check(failed, window == (at(p, 720), at(p, 780)), "times should be read in UTC, got {}".format(window))
    for start, end in ((None, None), ("rubbish", "2026-01-15T13:00:00Z"), ("2026-01-15T13:00:00Z", "2026-01-15T12:00:00Z"), (5, 6)):
        failed = check(failed, parse_session_window(start, end) is None, "{} to {} should be refused".format(start, end))
    merged = merge_session_windows([(5, 6), (1, 3), (3, 4), (2, 3)])
    failed = check(failed, merged == [(1, 4), (5, 6)], "touching windows should join, got {}".format(merged))
    return failed


def _sources(p):
    """Every kind of session or one-off override is recorded once it starts, and nothing else is."""
    failed = False
    for name, settings, expected in (
        ("a free session", {"octopus_free_slots": [event(p, 660, 720)]}, [(660, 720)]),
        ("yesterday's free session", {"octopus_free_slots": [event(p, -780, -720)]}, [(-780, -720)]),
        ("a joined Power Down", {"octopus_saving_slots": [event(p, 700, 760, state=True)]}, [(700, 760)]),
        ("a Power Down without times", {"octopus_saving_slots": [{"start": None, "end": None, "rate": 10, "state": True}]}, [(720, 750)]),
        ("an Axle session", {"axle_sessions": [{"start_time": at(p, 600).isoformat(), "end_time": at(p, 660).isoformat(), "import_export": "export"}]}, [(600, 660)]),
        ("a manual import rate", {"manual_import_rates": {minute: 0 for minute in range(720, 810)}}, [(720, 750)]),
        ("a manual export rate", {"manual_export_rates": {minute: 0 for minute in range(720, 750)}}, [(720, 750)]),
        ("a dated override", {"rate_override_windows": [(690, 780)]}, [(690, 780)]),
        ("a dated override of two hours", {"rate_override_windows": [(660, 780)]}, [(660, 780)]),
        ("a dated override of over two hours", {"rate_override_windows": [(660, 781)]}, []),
        ("a free session of over two hours", {"octopus_free_slots": [event(p, 540, 720)]}, [(540, 720)]),
        ("a session still to start", {"octopus_free_slots": [event(p, 725, 780)]}, []),
        ("a manual rate still to start", {"manual_import_rates": {minute: 0 for minute in range(780, 810)}}, []),
        ("a dated override still to start", {"rate_override_windows": [(721, 780)]}, []),
        ("an older dated override", {"rate_override_windows": [(-600, -540)]}, []),
        ("a session that cannot be read", {"octopus_free_slots": [{"start": "soon", "end": "later", "rate": 0}]}, []),
        ("a session over three months ago", {"octopus_free_slots": [event(p, -91 * DAY, -91 * DAY + 60)]}, []),
    ):
        reset_sources(p)
        for attribute, value in settings.items():
            setattr(p, attribute, value)
        p.update_load_sessions(save=False)
        failed = check(failed, p.load_session_windows == [], "{} should not be recorded with save off".format(name))
        p.update_load_sessions()
        recorded = [(int((start - p.midnight_utc).total_seconds() / 60), int((end - p.midnight_utc).total_seconds() / 60)) for start, end in p.load_session_windows]
        failed = check(failed, recorded == expected, "{} should record {}, got {}".format(name, expected, recorded))
        failed = check(failed, p.load_session_minutes == set(), "{} should not be left out with the switch off".format(name))
        p.load_exclude_sessions = True
        p.update_load_sessions()
        started = {minute for start, end in expected for minute in range(max(p.minutes_now - end, 0), p.minutes_now - start)}
        failed = check(failed, p.load_session_minutes == started, "{} should leave out {} minutes with the switch on, got {}".format(name, len(started), len(p.load_session_minutes)))

    # Load ML can keep more history than that, with the load in it as it was
    reset_sources(p)
    p.octopus_free_slots = [event(p, -91 * DAY, -91 * DAY + 60)]
    p.args["load_ml_database_days"] = 120
    try:
        p.update_load_sessions()
    finally:
        del p.args["load_ml_database_days"]
    return check(failed, len(p.load_session_windows) == 1, "a session still in the Load ML database should be recorded")


def _logging(p):
    """An override that is too long, and how many sessions are left out, are logged when they change and not every cycle."""
    failed = False
    reset_sources(p)
    p.load_minutes_age = 7
    p.load_exclude_sessions = True
    p.rate_override_windows = [(0, DAY)]
    p.load_session_windows = [(at(p, -30 * DAY), at(p, -30 * DAY + 60)), (at(p, -7 * DAY + 660), at(p, -7 * DAY + 730))]
    logged = []
    p.log = lambda message, *args, **kwargs: logged.append(message)

    def cycle(minutes=0):
        """What one cycle logs, a number of minutes later."""
        logged.clear()
        p.now_utc += timedelta(minutes=minutes)
        p.update_load_sessions()
        return list(logged)

    try:
        first = cycle()
        failed = check(failed, len(first) == 2 and "Thu 15/01 00:00 to Fri 16/01 00:00" in first[0] and "leaving 1 session" in first[1] and "last 7 day" in first[1], "the long override and the one session in the history should be logged, got {}".format(first))
        failed = check(failed, cycle(5) == [], "an unchanged count and override should not be logged again, got {}".format(logged))
        aged = cycle(10)
        failed = check(failed, len(aged) == 1 and "leaving 0 session" in aged[0], "a session leaving the history should be logged, got {}".format(aged))
        failed = check(failed, len(p.load_session_windows) == 2, "both sessions should still be on record")
    finally:
        del p.log
    return failed


def _override_windows(p):
    """The dated entries of the rate overrides are noted as they are applied, and the undated ones are not."""
    reset_sources(p)
    overrides = [
        {"date": "2026-01-15", "start": "11:00:00", "end": "13:00:00", "rate": 0},
        {"date": "2026-01-16", "start": "11:00:00", "end": "13:00:00", "rate_increment": -5},
        {"start": "17:00:00", "end": "19:00:00", "rate_increment": -10},
    ]
    rates, _ = p.apply_rate_overrides({minute: 20.0 for minute in range(2 * DAY)}, {}, set(), overrides, "rates_import_override", {}, True, {})
    failed = check(False, p.rate_override_windows == [(660, 780), (DAY + 660, DAY + 780)], "only the dated overrides should be noted, got {}".format(p.rate_override_windows))
    return check(failed, rates[700] == 0 and rates[1050] == 10.0, "the overrides should still apply, got {} and {}".format(rates[700], rates[1050]))


def _storage(p):
    """The record survives a restart, and one that could not be read is not lost by saving over it."""
    failed = False
    reset_sources(p)
    storage = FakeStorage()
    p.components = _Components(storage=storage)
    p.octopus_free_slots = [event(p, 660, 720)]
    p.update_load_sessions()
    p.now_utc += timedelta(minutes=BATTERY_RATE_GRID_LOAD_WAIT_MINUTES)
    p.update_load_sessions()
    failed = check(failed, storage.saves == 0, "nothing should be saved until several reads have found the store empty, got {} saves".format(storage.saves))
    p.update_load_sessions()
    failed = check(failed, storage.data == {"windows": [["2026-01-15T11:00:00+0000", "2026-01-15T12:00:00+0000"]]}, "the session should be saved, got {}".format(storage.data))
    p.update_load_sessions()
    failed = check(failed, storage.saves == 1, "an unchanged record should not be saved again, got {} saves".format(storage.saves))

    # A restart once the session is no longer listed
    reset_sources(p)
    p.components = _Components(storage=storage)
    p.update_load_sessions()
    failed = check(failed, p.load_session_windows == [(at(p, 660), at(p, 720))], "the session should be read back, got {}".format(p.load_session_windows))

    # A restart with the store down for a while: the record is read as soon as the store recovers, with no new session needed
    reset_sources(p)
    p.components = _Components(storage=storage)
    storage.down = True
    for _ in range(12):
        p.now_utc += timedelta(minutes=5)
        p.update_load_sessions()
    failed = check(failed, p.load_session_windows == [], "nothing should be read with the store down")
    storage.down = False
    p.update_load_sessions()
    failed = check(failed, p.load_session_windows == [(at(p, 660), at(p, 720))], "the session should be read once the store recovers, got {}".format(p.load_session_windows))
    loads = storage.loads
    p.update_load_sessions()
    failed = check(failed, storage.loads == loads, "a record that has been read should not be read again")

    # Reads fail just after a restart, though saving works: the saved record is not lost to a session that has started
    reset_sources(p)
    p.components = _Components(storage=storage)
    real_load = storage.load
    storage.load = FakeStorage().load
    p.octopus_free_slots = [event(p, 600, 630)]
    p.update_load_sessions()
    p.update_load_sessions()
    failed = check(failed, len(storage.data["windows"]) == 1 and p.load_session_save_pending, "the session should wait to be saved, got {}".format(storage.data))
    storage.load = real_load
    p.update_load_sessions()
    failed = check(failed, p.load_session_windows == [(at(p, 600), at(p, 630)), (at(p, 660), at(p, 720))] and len(storage.data["windows"]) == 2, "both sessions should be kept, got {} saved {}".format(p.load_session_windows, storage.data))

    # Bad data is skipped, and a store that raises is only warned about
    reset_sources(p)
    p.components = _Components(storage=FakeStorage({"windows": [["bad", "worse"], ["2026-01-15T11:00:00+0000"], 7, ["2026-01-15T11:00:00+0000", "2026-01-15T12:00:00+0000"]]}))
    p.update_load_sessions()
    failed = check(failed, p.load_session_windows == [(at(p, 660), at(p, 720))], "only the readable session should be kept, got {}".format(p.load_session_windows))
    reset_sources(p)
    p.components = _Components(storage=object())
    p.octopus_free_slots = [event(p, 660, 720)]
    p.update_load_sessions()
    failed = check(failed, p.load_session_windows == [(at(p, 660), at(p, 720))] and p.load_session_save_pending, "a store that raises should leave the session recorded and still to save")
    p.components = None
    return failed


def step_loads(forecast, day):
    """The kWh of each five minutes of a day of a cumulative forecast."""
    return [forecast[minute + PREDICT_STEP] - forecast[minute] for minute in range(day * DAY, (day + 1) * DAY, PREDICT_STEP)]


def _weighted_forecast(p):
    """The weighted forecast skips the days with a session, or uses them where there is nothing else."""
    failed = False
    reset_sources(p)
    set_plain_load(p)
    p.forecast_minutes = 2 * DAY
    p.holiday_days_left = 0
    p.load_minutes_age = 3
    p.max_days_previous = 4
    p.get_holiday_minutes = lambda now_utc, num_days: None
    normal = NORMAL * PREDICT_STEP
    session = (13 * 60 - DAY, 14 * 60 - DAY)
    p.load_minutes = load_history(p, 5, [session])

    forecast = step_loads(p.compute_load_forecast_history(p.now_utc), 1)
    failed = check(failed, max(forecast) > 2 * normal, "with the switch off yesterday's session should be forecast again tomorrow, got {}".format(max(forecast)))
    set_sessions(p, [session])
    forecast = step_loads(p.compute_load_forecast_history(p.now_utc), 1)
    failed = check(failed, all(abs(load - normal) < 0.001 for load in forecast), "with the switch on tomorrow should be a normal day, got {} to {}".format(min(forecast), max(forecast)))

    # The same override every day: there is no normal load to use at that time, so the load it had is still the best guess
    daily = [(13 * 60 - day * DAY, 14 * 60 - day * DAY) for day in range(0, 5)]
    p.load_minutes = load_history(p, 5, daily)
    set_sessions(p, daily)
    forecast = step_loads(p.compute_load_forecast_history(p.now_utc), 1)
    failed = check(failed, abs(max(forecast) - SPIKE * PREDICT_STEP) < 0.001, "a time every day has a session at should keep its load, got {}".format(max(forecast)))
    del p.get_holiday_minutes
    return failed


def _fixed_days(p):
    """With days_previous_auto off, the days with a session drop out of the average unless they all had one."""
    failed = False
    reset_sources(p)
    set_plain_load(p)
    p.load_minutes_age = 3
    session = (13 * 60 - DAY, 14 * 60 - DAY)
    data = load_history(p, 5, [session])
    ahead = 90  # 13:30 today
    for days, weights, switch, expected in (
        ([1, 2], [1, 1], False, (SPIKE + NORMAL) / 2),
        ([1, 2], [1, 1], True, NORMAL),
        ([1], [1], True, SPIKE),
        ([1, 2], [1, 0], True, SPIKE),
    ):
        p.days_previous, p.days_previous_weight = days, weights
        set_sessions(p, [session] if switch else [])
        load, _ = p.get_filtered_load_minute(data, ahead, historical=True, step=PREDICT_STEP)
        failed = check(failed, abs(load - expected * PREDICT_STEP) < 0.0001, "days {} weights {} switch {} should give {}, got {}".format(days, weights, switch, expected * PREDICT_STEP, load))

    # The end of the forecast reads past the last day and wraps, as get_from_incrementing() does
    p.load_session_minutes = {DAY - 5}
    failed = check(failed, p.load_session_excluded([-5]) and not p.load_session_excluded([5]), "a negative index should wrap by a day")
    return failed


def _inday_adjustment(p):
    """Today's session load does not scale up the rest of the day, and is still in today's actual load."""
    failed = False
    reset_sources(p)
    set_plain_load(p)
    p.load_minutes_age = 1
    p.days_previous, p.days_previous_weight = [1], [1]
    p.load_forecast_only = False
    p.load_scaling = 1.0
    p.load_scaling_dynamic = {}
    p.manual_load_adjust = {}
    p.house_load_additional_forecast_adjust = {}
    p.calculate_inday_adjustment = True
    p.metric_inday_adjust_damping = 1.0
    session = (9 * 60, 10 * 60)
    data = load_history(p, 3, [session])
    p.get_history_wrapper = lambda **kwargs: []

    def factor():
        """The in-day adjustment, and the actual load published for today."""
        value = p.load_today_comparison(data, {}, {}, {}, p.minutes_now, save=True)
        return value, p.dashboard_values["predbat.load_energy_actual"]["state"]

    before, actual_before = factor()
    set_sessions(p, [session])
    after, actual_after = factor()
    failed = check(failed, before > 1.1, "with the switch off the session should raise the adjustment, got {}".format(before))
    failed = check(failed, abs(after - 1.0) < 0.001, "with the switch on it should not, got {}".format(after))
    failed = check(failed, actual_before == actual_after, "the actual load should not change, {} to {}".format(actual_before, actual_after))

    # A named load that ran in the session is already taken off the actual load, so must not be taken off twice
    p.house_load_additional_forecast_adjust = {minute: (SPIKE - NORMAL) * 30 for minute in range(*session)}
    after, _ = factor()
    failed = check(failed, abs(after - 1.0) < 0.001, "a named load in the session should be counted once, got {}".format(after))
    del p.get_history_wrapper
    return failed


def _full_fetch(p):
    """fetch_sensor_data() records what is running and forecasts without the recorded sessions, and the setting is read."""
    failed = False
    reset_sources(p)
    set_plain_load(p)
    spike_start = p.midnight_utc - timedelta(days=1) + timedelta(hours=10)
    total = 0.0
    history = []
    when = p.midnight_utc - timedelta(days=9)
    while when <= p.now_utc:
        history.append({"state": round(total, 4), "last_updated": when.isoformat(), "attributes": {"unit_of_measurement": "kWh"}})
        total += PREDICT_STEP * (SPIKE if spike_start <= when < spike_start + timedelta(hours=1) else NORMAL)
        when += timedelta(minutes=PREDICT_STEP)
    storage = FakeStorage({"windows": [[spike_start.isoformat(), (spike_start + timedelta(hours=1)).isoformat()]]})
    today = p.midnight_utc.strftime("%Y-%m-%d")
    args = {
        "load_today": "sensor.load_today_test",
        "rates_import": [{"rate": 20.0}],
        "rates_import_override": [{"date": today, "start": "11:00:00", "end": "13:00:00", "rate": 0}, {"date": today, "start": "20:00:00", "end": "21:00:00", "rate": 0}, {"start": "17:00:00", "end": "19:00:00", "rate_increment": 5}],
    }
    highest = {}
    for switch in (False, True):
        patches = {"components": _Components(storage=storage), "load_exclude_sessions": switch, "load_forecast_history": True, "load_forecast_only": False, "max_days_previous": 8, "holiday_days_left": 0, "forecast_minutes": 2 * DAY}
        _, watched = _run_fetch(p, args=args, save=True, patches=patches, history={"sensor.load_today_test": history}, watch=("load_forecast", "load_session_windows"))
        highest[switch] = max(step_loads(watched["load_forecast"], 1))
        expected = [(spike_start, spike_start + timedelta(hours=1)), (at(p, 660), at(p, 780))]
        failed = check(failed, watched["load_session_windows"] == expected, "the stored session and the override now running should be recorded, got {}".format(watched["load_session_windows"]))
    normal = NORMAL * PREDICT_STEP
    failed = check(failed, highest[False] > 1.5 * normal and highest[True] < 1.1 * normal, "yesterday's session should be in tomorrow's forecast only with the switch off, got {}".format(highest))

    items = {name: p.config_index[name] for name in ("expert_mode", "load_exclude_sessions")}
    saved = {name: item.get("value") for name, item in items.items()}
    try:
        for expert, value, expected in ((True, True, True), (True, False, False), (False, True, False)):
            items["expert_mode"]["value"] = expert
            items["load_exclude_sessions"]["value"] = value
            p.fetch_config_options()
            failed = check(failed, p.load_exclude_sessions is expected, "expert mode {} and switch {} should give {}, got {}".format(expert, value, expected, p.load_exclude_sessions))
    finally:
        for name, item in items.items():
            item["value"] = saved[name]
    return failed


def test_load_sessions(my_predbat):
    """Run the load_exclude_sessions tests."""
    print("**** Running load_sessions tests ****")
    failed = False
    saved = dict(my_predbat.__dict__)
    try:
        for sub_test in (_windows, _sources, _logging, _override_windows, _storage, _weighted_forecast, _fixed_days, _inday_adjustment, _full_fetch):
            print("  {}".format(sub_test.__name__))
            set_clock(my_predbat)
            failed |= sub_test(my_predbat)
    finally:
        for name in [name for name in my_predbat.__dict__ if name not in saved]:
            delattr(my_predbat, name)
        my_predbat.__dict__.update(saved)
    return failed
