"""
Tests for the Octopus Saving Session baseline store and calculator (issue #2090)
"""

import json
import os
from datetime import date, datetime, timedelta, timezone

from const import TIME_FORMAT
from saving_baseline import SLOTS_PER_DAY, SavingBaseline, assumed_session_value_pence, easter_sunday, expected_reward_pence, is_non_working_day, localize, predicted_session_net, running_total_at, session_credit_pence, uk_bank_holidays

try:
    import pytz

    LONDON = pytz.timezone("Europe/London")
except ImportError:  # pragma: no cover - pytz is always installed with Predbat
    from zoneinfo import ZoneInfo

    LONDON = ZoneInfo("Europe/London")
FIXTURE = os.path.join(os.path.dirname(__file__), "saving_baseline_fixture.json")


def _london(year, month, day, hour, minute=0):
    """Return a Europe/London local time."""
    return localize(LONDON, datetime(year, month, day, hour, minute))


def _check(condition, message):
    """Print a failure message and return True when the condition does not hold."""
    if not condition:
        print("ERROR: " + message)
        return True
    return False


def _fixture_store():
    """Load a SavingBaseline from the real-data fixture (one household, 16:30-19:00 half hours, 1 Sep - 25 Nov 2026)."""
    with open(FIXTURE) as handle:
        fixture = json.load(handle)
    store = SavingBaseline()
    for day, slots in fixture["net"].items():
        values = [None] * SLOTS_PER_DAY
        for index, value in slots.items():
            values[int(index)] = value
        store.net[day] = values
    for day in fixture["session_days"]:
        store.record_session_day(date.fromisoformat(day))
    return store


def _test_bank_holidays():
    """Easter and the England and Wales bank holidays, including substitute days."""
    failed = False
    failed |= _check(easter_sunday(2026) == date(2026, 4, 5), "Easter 2026 should be 5 April")
    failed |= _check(easter_sunday(2027) == date(2027, 3, 28), "Easter 2027 should be 28 March")
    holidays_2026 = {date(2026, 1, 1), date(2026, 4, 3), date(2026, 4, 6), date(2026, 5, 4), date(2026, 5, 25), date(2026, 8, 31), date(2026, 12, 25), date(2026, 12, 28)}
    failed |= _check(uk_bank_holidays(2026) == holidays_2026, "2026 bank holidays wrong: {}".format(sorted(uk_bank_holidays(2026))))
    # 2027: Christmas Saturday and Boxing Day Sunday, so the holidays move to Monday 27 and Tuesday 28
    failed |= _check({date(2027, 12, 27), date(2027, 12, 28)} <= uk_bank_holidays(2027), "2027 Christmas substitutes missing")
    failed |= _check(is_non_working_day(date(2026, 8, 31)), "Summer bank holiday should be non-working")
    failed |= _check(is_non_working_day(date(2026, 11, 28)), "Saturday should be non-working")
    failed |= _check(not is_non_working_day(date(2026, 11, 27)), "Friday should be working")
    return failed


def _test_working_day_rule():
    """10 most recent eligible weekdays, 5-9 accepted, fewer than 5 gives no baseline, session days skipped."""
    failed = False
    store = SavingBaseline()
    # Monday 30 Nov 2026 session at 17:00; weekdays before it have net import equal to their day number
    session = _london(2026, 11, 30, 17)
    day = date(2026, 11, 27)
    added = 0
    while added < 12:
        if day.weekday() < 5:
            store.record_net(day, 34, float(day.day))
            store.record_net(day, 35, float(day.day))
            added += 1
        day -= timedelta(days=1)
    baseline, info = store.baseline_for(session, 2)
    expected_days = []
    day = date(2026, 11, 27)
    while len(expected_days) < 10:
        if day.weekday() < 5:
            expected_days.append(day.day)
        day -= timedelta(days=1)
    expected = round(sum(expected_days) / 10, 4)
    failed |= _check(baseline == [expected, expected], "working-day baseline {} expected {}".format(baseline, expected))
    failed |= _check(info["days_used"] == 10 and info["day_type"] == "working", "should use 10 working days: {}".format(info))

    # A session day in the window is skipped and an older day takes its place
    store.record_session_day(date(2026, 11, 27))
    baseline, info = store.baseline_for(session, 2)
    failed |= _check("2026-11-27" not in info["days"] and info["days_used"] == 10, "session day should be excluded: {}".format(info))

    # Only 5 eligible days: accepted; only 4: no baseline
    small = SavingBaseline()
    for offset in range(5):
        small.record_net(date(2026, 11, 23) + timedelta(days=offset), 34, 1.0)
        small.record_net(date(2026, 11, 23) + timedelta(days=offset), 35, 1.0)
    baseline, info = small.baseline_for(session, 2)
    failed |= _check(baseline == [1.0, 1.0] and info["days_used"] == 5, "5 days should give a baseline: {} {}".format(baseline, info))
    small.record_session_day(date(2026, 11, 23))
    baseline, info = small.baseline_for(session, 2)
    failed |= _check(baseline is None and info["days_used"] == 4, "4 days should give no baseline: {} {}".format(baseline, info))
    return failed


def _test_non_working_day_rule():
    """Weekend sessions use the 4 most recent non-working days and the mean of the 2 medians."""
    failed = False
    store = SavingBaseline()
    # Saturday 28 Nov 2026 session at 18:00 (index 36); previous weekend days 22, 21, 15, 14 Nov
    for day, value in ((date(2026, 11, 22), 1.0), (date(2026, 11, 21), 4.0), (date(2026, 11, 15), 2.0), (date(2026, 11, 14), 10.0), (date(2026, 11, 8), 50.0)):
        store.record_net(day, 36, value)
    # A weekday value must never be used for a weekend baseline
    store.record_net(date(2026, 11, 27), 36, 99.0)
    baseline, info = store.baseline_for(_london(2026, 11, 28, 18), 1)
    failed |= _check(baseline == [3.0], "weekend baseline should be mean of medians 2 and 4 = 3.0, got {}".format(baseline))
    failed |= _check(info["day_type"] == "non-working" and info["days_used"] == 4, "weekend info wrong: {}".format(info))
    # Only 3 weekend days: no baseline
    store.record_session_day(date(2026, 11, 22))
    store.record_session_day(date(2026, 11, 8))
    baseline, info = store.baseline_for(_london(2026, 11, 28, 18), 1)
    failed |= _check(baseline is None, "3 weekend days should give no baseline, got {}".format(baseline))
    return failed


def _test_axle_short_notice():
    """Axle events first seen on the day are short notice (DFS) and exclude the day; day-ahead events do not."""
    failed = False
    store = SavingBaseline()
    # Seen the day before: not DFS
    store.record_axle_events([{"start_time": "2026-11-18T17:00:00+00:00", "end_time": "2026-11-18T18:00:00+00:00"}], datetime(2026, 11, 17, 14, 0, tzinfo=timezone.utc), LONDON)
    # Seen at 11:00 on the day: short notice
    store.record_axle_events([{"start_time": "2026-11-19T20:00:00+00:00", "end_time": "2026-11-19T21:00:00+00:00"}], datetime(2026, 11, 19, 11, 0, tzinfo=timezone.utc), LONDON)
    excluded = store.excluded_days()
    failed |= _check("2026-11-19" in excluded, "short-notice Axle day should be excluded")
    failed |= _check("2026-11-18" not in excluded, "day-ahead Axle day should not be excluded")
    # First seen only after it had started (e.g. past events found on install): unknown, day not excluded
    store.record_axle_events([{"start_time": "2026-11-21T07:00:00+0000"}], datetime(2026, 11, 29, 22, 55, tzinfo=timezone.utc), LONDON)
    failed |= _check(store.axle_events["2026-11-21T07:00:00+0000"]["short_notice"] is None and "2026-11-21" not in store.excluded_days(), "event first seen after it started should be unknown")
    # Saved data from before this rule is corrected when it loads
    old_data = {"version": 1, "axle_events": {"2026-11-25T19:00:00+0000": {"date": "2026-11-25", "first_seen": "2026-11-29T22:55:00+00:00", "short_notice": True}}}
    failed |= _check("2026-11-25" not in SavingBaseline(old_data).excluded_days(), "stale short_notice from saved data should be re-evaluated")
    # A later sighting must not change the first-seen classification
    changed = store.record_axle_events([{"start_time": "2026-11-18T17:00:00+00:00"}], datetime(2026, 11, 18, 16, 0, tzinfo=timezone.utc), LONDON)
    failed |= _check(not changed and "2026-11-18" not in store.excluded_days(), "re-seen Axle event should keep its classification")
    return failed


def _test_record_from_cumulative():
    """Half hours are recorded by local clock time from backwards cumulative import/export history."""
    failed = False
    now_utc = datetime(2026, 7, 1, 12, 10, tzinfo=timezone.utc)  # 13:10 BST
    history_minutes = 3 * 60
    # Import 1 kWh per minute in the 30 minutes before 12:00 UTC, else 0.01; export 0.02 throughout.
    # Minute j of the history covers [now - j - 1, now - j], and the backwards running total at
    # minute m (the total at now - m) sums every minute older than that.
    rate_start = datetime(2026, 7, 1, 11, 30, tzinfo=timezone.utc)
    rate_end = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)
    import_rate = [1.0 if rate_start <= now_utc - timedelta(minutes=j + 1) < rate_end else 0.01 for j in range(history_minutes)]
    import_cumulative = {m: 100.0 + sum(import_rate[m:]) for m in range(history_minutes + 1)}
    export_cumulative = {m: 50.0 + 0.02 * (history_minutes - m) for m in range(history_minutes + 1)}
    store = SavingBaseline()
    changed = store.record_net_from_cumulative(import_cumulative, export_cumulative, now_utc, LONDON, history_minutes)
    values = store.net.get("2026-07-01")
    failed |= _check(changed > 0 and values is not None, "no half hours recorded")
    if values:
        # 11:30-12:00 UTC is 12:30-13:00 BST, local index 25
        failed |= _check(abs(values[25] - (30 * 1.0 - 30 * 0.02)) < 0.01, "12:30 BST net should be 29.4, got {}".format(values[25]))
        failed |= _check(abs(values[24] - (30 * 0.01 - 30 * 0.02)) < 0.01, "12:00 BST net should be -0.3, got {}".format(values[24]))
        failed |= _check(values[26] is None, "the half hour still in progress must not be recorded")
    # Zero padding beyond the start of the history is not recorded as zero usage
    padded = dict(import_cumulative)
    for minute in range(history_minutes, history_minutes + 120):
        padded[minute] = 0.0
    store2 = SavingBaseline()
    store2.record_net_from_cumulative(padded, export_cumulative, now_utc, LONDON, history_minutes + 120)
    recorded = [index for index, value in enumerate(store2.net.get("2026-07-01", [])) if value is not None]
    failed |= _check(recorded and min(recorded) >= 19, "padding before the history start was recorded: {}".format(recorded))
    return failed


def _test_save_load_prune():
    """Data survives a save/load round trip and old days are pruned."""
    failed = False
    store = SavingBaseline()
    store.record_net(date(2026, 11, 20), 34, -1.5)
    store.record_net(date(2026, 9, 1), 34, -1.0)
    store.record_session_day(date(2026, 9, 2), joined=True)
    loaded = SavingBaseline(json.loads(json.dumps(store.to_dict())))
    failed |= _check(loaded.net["2026-11-20"][34] == -1.5 and loaded.session_days["2026-09-02"]["joined"], "round trip lost data")
    failed |= _check(SavingBaseline({"version": 999, "net": {"2026-11-20": [1.0] * 48}}).net == {}, "unknown version should be discarded")
    removed = loaded.prune(date(2026, 11, 29))
    failed |= _check(removed and "2026-09-01" not in loaded.net and "2026-11-20" in loaded.net, "prune should drop days older than 60 days")
    return failed


def _test_reward():
    """Reward is per half hour, a half hour that misses the baseline earns nothing, and Power Up is mirrored."""
    failed = False
    # Baseline 2 kWh net export (-2); exporting 1.5 kWh does not beat it: nothing
    failed |= _check(expected_reward_pence([-2.0], [-1.5], 10.0) == 0, "missing the baseline should earn 0")
    # Exporting 3 kWh beats it by 1 kWh: 10p; the other half hour misses and does not offset it
    failed |= _check(expected_reward_pence([-2.0, -2.0], [-3.0, -1.0], 10.0) == 10, "half hours should be rewarded separately")
    # Power Up: import 1 kWh above a 0.5 kWh baseline at 5p
    failed |= _check(expected_reward_pence([0.5], [1.5], 5.0, turn_up=True) == 5, "Power Up should reward import above the baseline")
    return failed


def _plan_series(now_utc, rates_per_5min, minutes):
    """Build plan-style running totals ({TIME_FORMAT stamp: total}) from a function giving kWh per 5-minute step."""
    series = {}
    total = 0.0
    for minute in range(0, minutes + 5, 5):
        at = now_utc + timedelta(minutes=minute)
        series[at.strftime(TIME_FORMAT)] = round(total, 4)
        total += rates_per_5min(at)
    return series


def _test_plan_series():
    """Session net import from the plan's running totals, including a half hour already in progress."""
    failed = False
    now_utc = datetime(2026, 11, 30, 17, 10, tzinfo=timezone.utc)
    # Plan: no import, 0.6 kWh export per 5 minutes until 18:00 (3.6 kWh per half hour), nothing after
    export_series = _plan_series(now_utc, lambda at: 0.6 if at < datetime(2026, 11, 30, 18, 0, tzinfo=timezone.utc) else 0.0, 120)
    import_series = _plan_series(now_utc, lambda at: 0.0, 120)
    failed |= _check(abs(running_total_at(export_series, now_utc + timedelta(minutes=20)) - 2.4) < 1e-6, "running total at +20 minutes should be 2.4")
    failed |= _check(running_total_at(export_series, now_utc - timedelta(minutes=5)) == 0.0, "running total before the plan should be 0")
    # 17:00-17:30 is in progress: 10 minutes already exported 1.0 kWh (backwards cumulative: total at now - m)
    export_cumulative = {m: 50.0 - 0.1 * min(m, 10) for m in range(0, 61)}
    import_cumulative = {m: 20.0 for m in range(0, 61)}
    start = datetime(2026, 11, 30, 17, 0, tzinfo=timezone.utc)
    net = predicted_session_net(import_series, export_series, start, 2, now_utc, import_cumulative, export_cumulative)
    failed |= _check(abs(net[0] - (-(1.0 + 2.4))) < 1e-6, "in-progress half hour should be -3.4 (1.0 actual + 2.4 planned), got {}".format(net))
    failed |= _check(abs(net[1] - (-3.6)) < 1e-6, "future half hour should be -3.6, got {}".format(net))
    # A half hour already over is None (the caller uses the recorded value)
    net = predicted_session_net(import_series, export_series, start - timedelta(hours=1), 2, now_utc)
    failed |= _check(net == [None, None], "half hours already over should be None, got {}".format(net))
    # 30 Nov 2026 real session: recorded -3.3/-3.6 against the 10-day baseline -2.3436/-2.2378 at 72 points/kWh (9p)
    reward = expected_reward_pence([-2.3436, -2.2378], [-3.3, -3.6], 9.0)
    failed |= _check(reward == 21, "30 Nov expected reward should be 21p (168 points), got {}".format(reward))
    failed |= _check(assumed_session_value_pence([-3.3, -3.6], 9.0) == 62, "plan currently credits 6.9 kWh x 9p = 62p")
    return failed


def _test_real_data():
    """
    Real meter data from issue #2090 (one household, net import, all known session days excluded).

    The baselines must match the Octopus integration's sensor where the integration is right
    (19 Nov), use UK clock time across the clock change (26 Oct, where the integration compared
    UTC slots and reported a 0.73 / 0.40 kWh export baseline), and reproduce Octopus awarding 0
    points on 3 Nov.
    """
    failed = False
    store = _fixture_store()
    baseline, info = store.baseline_for(_london(2026, 11, 19, 17), 2)
    failed |= _check(baseline is not None and abs(baseline[0] - (-2.9068)) < 0.02 and abs(baseline[1] - (-2.7738)) < 0.02, "19 Nov baseline {} should match integration -2.907/-2.774 ({})".format(baseline, info))
    baseline, info = store.baseline_for(_london(2026, 10, 26, 18), 2)
    failed |= _check(baseline is not None and baseline[0] < -2.5 and baseline[1] < -2.0, "26 Oct baseline {} should use UK clock time (about -2.97/-2.33)".format(baseline))
    # 3 Nov 17:30-18:30: actual net export 2.96 / 2.87 kWh did not beat the baseline, Octopus awarded 0
    baseline, info = store.baseline_for(_london(2026, 11, 3, 17, 30), 2)
    reward = expected_reward_pence(baseline, [-2.96, -2.87], 90 / 8)
    failed |= _check(reward == 0, "3 Nov should earn 0 (baseline {}), got {}p".format(baseline, reward))
    return failed


def _test_predbat_update(my_predbat):
    """
    update_saving_session_baseline() records history, excludes announced session days, persists the
    record through Storage and publishes the upcoming session's baseline.
    """
    import tempfile

    from tests.test_infra import MockStorageComponents, make_test_storage

    failed = False
    if my_predbat is None:
        return failed
    saved = {
        name: getattr(my_predbat, name, None)
        for name in (
            "components",
            "import_today",
            "export_today",
            "axle_sessions",
            "octopus_saving_joined_events",
            "octopus_saving_available_events",
            "saving_baseline",
            "saving_session_baselines",
            "saving_session_rewards",
            "import_kwh_time_best",
            "export_kwh_time_best",
            "rate_export_max",
            "now_utc",
        )
    }
    had_arg = "octopus_saving_session" in my_predbat.args
    old_arg = my_predbat.args.get("octopus_saving_session")
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            my_predbat.components = MockStorageComponents(make_test_storage(my_predbat, tmpdir))
            my_predbat.args["octopus_saving_session"] = "event.octopus_energy_test_octoplus_saving_session_event"
            # Tomorrow's 17:00 session, joined. The fixture's clock is on the real date, and sessions are only listed for 3 days
            # ahead, which a weekend or a bank holiday can put the next working day beyond (from 24 December 2026 it is the 29th),
            # so step the clock on to the day before a working day
            while is_non_working_day(my_predbat.now_utc.astimezone(my_predbat.local_tz).date() + timedelta(days=1)):
                my_predbat.now_utc += timedelta(days=1)
            now_local = my_predbat.now_utc.astimezone(my_predbat.local_tz)
            session_day = now_local.date() + timedelta(days=1)
            start = localize(my_predbat.local_tz, datetime.combine(session_day, datetime.min.time()).replace(hour=17))
            joined = [{"start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat(), "octopoints_per_kwh": 80, "event_type": "TURN_DOWN"}]
            # An announced (not joined) session three working days ago must exclude that day
            excluded_day = now_local.date() - timedelta(days=1)
            for _ in range(2):
                excluded_day -= timedelta(days=1)
                while is_non_working_day(excluded_day):
                    excluded_day -= timedelta(days=1)
            available = [{"start": localize(my_predbat.local_tz, datetime.combine(excluded_day, datetime.min.time()).replace(hour=18)).isoformat(), "end": "x", "code": "E1"}]
            my_predbat.octopus_saving_joined_events = joined
            my_predbat.octopus_saving_available_events = available
            my_predbat.axle_sessions = []
            # Steady 0.1 kWh/minute import and 0.15 kWh/minute export over the history: net -1.5 kWh per half hour
            history_minutes = my_predbat.max_days_previous * 24 * 60
            my_predbat.import_today = {m: 1.0 + 0.1 * (history_minutes - m) for m in range(history_minutes + 1)}
            my_predbat.export_today = {m: 0.15 * (history_minutes - m) for m in range(history_minutes + 1)}
            my_predbat.saving_baseline = None
            my_predbat.update_saving_session_baseline()

            store = my_predbat.saving_baseline
            failed |= _check(store is not None and store.history_days() >= my_predbat.max_days_previous - 1, "history not recorded")
            failed |= _check(store.logged_days == store.history_days(), "logged days {} should track the history {}".format(store.logged_days, store.history_days()))
            failed |= _check(excluded_day.isoformat() in store.excluded_days(), "announced session day should be excluded")
            failed |= _check(session_day.isoformat() in store.session_days and store.session_days[session_day.isoformat()]["joined"], "joined session day should be recorded")
            sessions = my_predbat.saving_session_baselines
            failed |= _check(len(sessions) == 1 and sessions[0]["joined"], "expected one upcoming session, got {}".format(sessions))
            item = my_predbat.ha_interface.dummy_items.get(my_predbat.prefix + ".octopus_event_baseline")
            failed |= _check(item is not None and item.get("state") is not None, "baseline sensor not published with a state: {}".format(item))
            published = (item or {}).get("events") or []
            failed |= _check(len(published) == 1 and "baseline_kwh" in published[0] and "baseline" not in published[0], "published sessions should carry baseline_kwh, got {}".format(published))
            if sessions and sessions[0]["baseline"] is not None:
                failed |= _check(all(abs(value + 1.5) < 0.01 for value in sessions[0]["baseline"]), "baseline should be -1.5 per half hour, got {}".format(sessions[0]["baseline"]))
            elif store.history_days() >= 7:
                failed |= _check(sessions and sessions[0]["days_used"] < 5, "baseline missing despite enough history: {}".format(sessions))

            # The plan exports 4 kWh in each half hour of the session; with the -1.5 baseline that beats it by 2.5 kWh each
            if sessions and sessions[0]["baseline"] is not None:
                # An export tariff, so the plan's rates credit the session on export
                my_predbat.rate_export_max = 15.0
                start_utc = start.astimezone(timezone.utc)
                minutes_to_end = int((start_utc + timedelta(hours=1) - my_predbat.now_utc).total_seconds() // 60) + 10
                my_predbat.import_kwh_time_best = _plan_series(my_predbat.now_utc, lambda at: 0.0, minutes_to_end)
                my_predbat.export_kwh_time_best = _plan_series(my_predbat.now_utc, lambda at: (4.0 / 6) if start_utc <= at < start_utc + timedelta(hours=1) else 0.0, minutes_to_end)
                my_predbat.update_saving_session_reward()
                rewards = my_predbat.saving_session_rewards
                expected = int(round(5.0 * 80 / 8))
                failed |= _check(rewards and rewards[0]["expected_reward_pence"] == expected, "expected reward {}p, got {}".format(expected, rewards))
                failed |= _check(rewards and rewards[0]["plan_assumed_pence"] == int(round(8.0 * 10)), "plan assumed value should be 80p, got {}".format(rewards))
                item = my_predbat.ha_interface.dummy_items.get(my_predbat.prefix + ".octopus_event_baseline")
                attributes = item if isinstance(item, dict) else {}
                failed |= _check(attributes.get("next_expected_reward_pence") == expected, "next_expected_reward_pence should be {}, got {}".format(expected, attributes.get("next_expected_reward_pence")))
                failed |= _check(attributes.get("events") and attributes["events"][0].get("expected_reward_pence") == expected, "session should carry its expected reward: {}".format(attributes.get("events")))
                failed |= _check(my_predbat.prefix + ".saving_session_reward" not in my_predbat.ha_interface.dummy_items, "there should be no separate reward sensor")

            # With no upcoming session the state must still not be null, or Home Assistant rejects the entity
            my_predbat.octopus_saving_joined_events = []
            my_predbat.octopus_saving_available_events = []
            my_predbat.update_saving_session_baseline()
            item = my_predbat.ha_interface.dummy_items.get(my_predbat.prefix + ".octopus_event_baseline")
            failed |= _check(item is not None and item.get("state") == "unknown", "no-session state should be unknown, got {}".format(item))
            failed |= _check(item.get("plan_with_event") is None, "with no comparison made, plan_with_event should be unset, got {}".format(item.get("plan_with_event")))

            # Reloads from Storage after a restart
            my_predbat.saving_baseline = None
            my_predbat.import_today = {}
            my_predbat.export_today = {}
            my_predbat.update_saving_session_baseline()
            failed |= _check(my_predbat.saving_baseline.history_days() == store.history_days(), "history not reloaded from storage")
    finally:
        for name, value in saved.items():
            setattr(my_predbat, name, value)
        if had_arg:
            my_predbat.args["octopus_saving_session"] = old_arg
        else:
            my_predbat.args.pop("octopus_saving_session", None)
    return failed


def _test_saving_plan_choice(my_predbat):
    """
    choose_saving_session_plan() plans joined sessions against their baselines (#2090): it compares the plan with
    the sessions priced in against the plan without, switches only with a margin, re-checks at most every 30
    minutes, and run_saving_plan_alternative() puts the plan in force and its rates back.
    """
    import octopus as octopus_module

    failed = False
    if my_predbat is None:
        return failed
    names = (
        "args",
        "saving_baseline",
        "saving_session_baselines",
        "octopus_saving_slots",
        "saving_plan_unpriced",
        "saving_plan_key",
        "saving_plan_evaluated",
        "saving_plan_comparison",
        "saving_plan_force_replan",
        "rate_import",
        "rate_export",
        "rate_export_max",
        "load_scaling_dynamic",
        "charge_window_best",
        "charge_limit_best",
        "now_utc",
        "metric_min_improvement_plan",
    )
    saved = {name: getattr(my_predbat, name, None) for name in names}
    saved_args = dict(my_predbat.args)
    patched = ("saving_plan_true_cost", "run_saving_plan_alternative", "calculate_plan", "publish_saving_session_baseline", "get_arg")
    real_get_arg = my_predbat.get_arg
    try:
        start = my_predbat.now_utc.replace(minute=0, second=0, microsecond=0) + timedelta(hours=3)
        start_str = start.isoformat()
        end_str = (start + timedelta(hours=1)).isoformat()
        session = {"start": start_str, "end": end_str, "joined": True, "event_type": "TURN_DOWN", "octopoints_per_kwh": 240, "baseline": [-1.0, -1.0]}
        slot = {"start": start_str, "end": end_str, "rate": 30.0, "state": True}
        other_slot = {"start": (start + timedelta(days=1)).isoformat(), "end": (start + timedelta(days=1, hours=1)).isoformat(), "rate": 30.0, "state": True}
        my_predbat.args["octopus_saving_session"] = "event.test_saving_session"
        my_predbat.saving_baseline = SavingBaseline()
        my_predbat.saving_session_baselines = [session]
        my_predbat.octopus_saving_slots = [slot, other_slot]
        my_predbat.saving_plan_unpriced = set()
        my_predbat.saving_plan_key = None
        my_predbat.saving_plan_evaluated = None
        my_predbat.saving_plan_comparison = None
        my_predbat.saving_plan_force_replan = False
        my_predbat.publish_saving_session_baseline = lambda: None
        switch = {"on": True}
        my_predbat.get_arg = lambda name, *args, **kwargs: switch["on"] if name == "octopus_event_baseline" else real_get_arg(name, *args, **kwargs)
        costs = {"now": 500.0, "alt": 480.0}
        nets = {"now": [-1.5, -1.5], "alt": [-1.0, -1.0]}
        calls = []

        def fake_true_cost(priced, candidates):
            calls.append(("now", priced))
            return costs["now"], [{"start": start_str, "expected_reward_pence": 50, "predicted_net": nets["now"]}]

        def fake_alternative(priced_now, candidates):
            calls.append(("alt", priced_now))
            return costs["alt"], [{"start": start_str, "expected_reward_pence": 70, "predicted_net": nets["alt"]}]

        my_predbat.saving_plan_true_cost = fake_true_cost
        my_predbat.run_saving_plan_alternative = fake_alternative

        # Cheaper without the session priced in by more than the margin: switch, and ask for a replan
        my_predbat.choose_saving_session_plan()
        failed |= _check(my_predbat.saving_plan_unpriced == {start}, "a plan 20p cheaper without the session should leave it unpriced, got {}".format(my_predbat.saving_plan_unpriced))
        failed |= _check(my_predbat.saving_plan_force_replan, "switching should force a replan")
        failed |= _check(my_predbat.saving_session_unpriced(start_str) and my_predbat.saving_slots_priced() == [other_slot], "only the unpriced session's slot should be left out, got {}".format(my_predbat.saving_slots_priced()))
        comparison = my_predbat.saving_plan_comparison or {}
        failed |= _check(comparison.get("priced_cost_pence") == 500.0 and comparison.get("unpriced_cost_pence") == 480.0 and comparison.get("unpriced_reward_pence") == 70, "comparison should record both plans, got {}".format(comparison))

        # Within 30 minutes and the same sessions: not made again
        calls.clear()
        my_predbat.saving_plan_force_replan = False
        my_predbat.now_utc = my_predbat.now_utc + timedelta(minutes=10)
        my_predbat.choose_saving_session_plan()
        failed |= _check(calls == [], "the second plan should not be made again within 30 minutes, got {}".format(calls))

        # After 30 minutes it is due again, but only in a cycle whose own plan was optimised afresh
        my_predbat.now_utc = my_predbat.now_utc + timedelta(minutes=25)
        my_predbat.choose_saving_session_plan(recomputed=False)
        failed |= _check(calls == [], "a cycle that kept an earlier plan should not compare it with a fresh one, got {}".format(calls))

        # Checked again from the unpriced side; within the margin (metric_min_improvement_plan) nothing changes
        my_predbat.metric_min_improvement_plan = 10.0
        costs.update({"now": 480.0, "alt": 475.0})
        my_predbat.choose_saving_session_plan()
        failed |= _check(calls == [("now", False), ("alt", False)], "the plan in force is unpriced, so the alternative should price the session in, got {}".format(calls))

        failed |= _check(my_predbat.saving_plan_unpriced == {start} and not my_predbat.saving_plan_force_replan, "a 5p difference is inside a 10p metric_min_improvement_plan, so nothing should change")

        # Priced in clearly cheaper: switch back
        my_predbat.now_utc = my_predbat.now_utc + timedelta(minutes=31)
        costs.update({"now": 480.0, "alt": 400.0})
        my_predbat.choose_saving_session_plan()
        failed |= _check(my_predbat.saving_plan_unpriced == set() and my_predbat.saving_plan_force_replan, "a priced plan 80p cheaper should switch back")

        # Much cheaper priced in, but both plans predict the same net in the session (within 0.05 kWh): optimiser noise, no switch
        calls.clear()
        my_predbat.saving_plan_unpriced = {start}
        my_predbat.saving_plan_force_replan = False
        my_predbat.now_utc = my_predbat.now_utc + timedelta(minutes=35)
        costs.update({"now": 480.0, "alt": 400.0})
        nets.update({"now": [-1.5, -1.5], "alt": [-1.52, -1.48]})
        my_predbat.choose_saving_session_plan()
        failed |= _check(len(calls) == 2, "the comparison should have run, got {}".format(calls))
        failed |= _check(my_predbat.saving_plan_unpriced == {start} and not my_predbat.saving_plan_force_replan, "the same net in the session should keep the plan in force, got {}".format(my_predbat.saving_plan_unpriced))
        failed |= _check((my_predbat.saving_plan_comparison or {}).get("same_event_net") is True, "the comparison should record the same net, got {}".format(my_predbat.saving_plan_comparison))

        # A different net in the session lets the same costs switch
        calls.clear()
        my_predbat.now_utc = my_predbat.now_utc + timedelta(minutes=35)
        nets.update({"alt": [-1.6, -1.5]})
        my_predbat.choose_saving_session_plan()
        failed |= _check(my_predbat.saving_plan_unpriced == set() and my_predbat.saving_plan_force_replan, "a different net in the session should switch to pricing it in, got {}".format(my_predbat.saving_plan_unpriced))
        failed |= _check((my_predbat.saving_plan_comparison or {}).get("same_event_net") is False, "the comparison should record a different net, got {}".format(my_predbat.saving_plan_comparison))

        # The match itself: a missing half hour, a missing session or no sessions count as different
        match = my_predbat.saving_session_nets_match
        failed |= _check(match([{"start": "a", "predicted_net": [-1.0, -2.0]}], [{"start": "a", "predicted_net": [-1.04, -1.96]}]), "nets within 0.05 kWh should match")
        failed |= _check(not match([{"start": "a", "predicted_net": [-1.0, -2.0]}], [{"start": "a", "predicted_net": [-1.0, -2.1]}]), "a half hour 0.1 kWh apart should not match")
        failed |= _check(not match([{"start": "a", "predicted_net": [-1.0, None]}], [{"start": "a", "predicted_net": [-1.0, None]}]), "a half hour with no prediction should not match")
        failed |= _check(not match([{"start": "a", "predicted_net": [-1.0]}], [{"start": "b", "predicted_net": [-1.0]}]), "different sessions should not match")
        failed |= _check(not match([], []), "no sessions should not match")

        # A joined session in the plan with no baseline: plan as normal, no second plan
        calls.clear()
        my_predbat.saving_plan_unpriced = {start}
        my_predbat.saving_plan_key = None
        my_predbat.saving_session_baselines = [dict(session, baseline=None)]
        my_predbat.choose_saving_session_plan()
        failed |= _check(calls == [] and my_predbat.saving_plan_unpriced == set(), "a session without a baseline should be priced in as normal, calls {}".format(calls))

        # Switched off: always priced in
        my_predbat.saving_session_baselines = [session]
        my_predbat.saving_plan_unpriced = {start}
        switch["on"] = False
        my_predbat.choose_saving_session_plan()
        failed |= _check(calls == [] and my_predbat.saving_plan_unpriced == set() and my_predbat.saving_plan_comparison is None, "switched off, sessions should be priced in")

        # run_saving_plan_alternative(): the rates the second plan sees, and everything put back afterwards
        del my_predbat.run_saving_plan_alternative
        my_predbat.rate_import = {minute: 20.0 for minute in range(0, 48 * 60)}
        my_predbat.rate_export = {minute: 15.0 for minute in range(0, 48 * 60)}
        my_predbat.rate_export_max = 15.0
        my_predbat.load_scaling_dynamic = {}
        my_predbat.charge_window_best = [{"start": 0, "end": 60}]
        my_predbat.charge_limit_best = [5.0]
        session_minute = int((start - my_predbat.midnight_utc).total_seconds() // 60)
        priced_import = dict(my_predbat.rate_import)
        priced_export = dict(my_predbat.rate_export)
        my_predbat.load_saving_slot([slot], priced_import, export=False, rate_replicate={})
        my_predbat.load_saving_slot([slot], priced_export, export=True, rate_replicate={})
        my_predbat.rate_import, my_predbat.rate_export, my_predbat.load_scaling_dynamic = priced_import, priced_export, {}
        seen = {}

        def fake_calculate_plan(recompute=True, debug_mode=False, publish=True):
            seen["rates"] = (my_predbat.rate_import.get(session_minute), my_predbat.rate_export.get(session_minute), my_predbat.rate_import.get(0))
            seen["publish"] = publish
            my_predbat.charge_window_best.append({"start": 100, "end": 200})
            my_predbat.charge_limit_best = [1.0, 2.0]

        my_predbat.calculate_plan = fake_calculate_plan
        my_predbat.saving_plan_true_cost = lambda priced, candidates: (123.0 if not priced else None, [])
        result = my_predbat.run_saving_plan_alternative(True, {start})
        failed |= _check(result[0] == 123.0, "the alternative should be costed unpriced, got {}".format(result))
        failed |= _check(seen.get("rates") == (20.0, 15.0, 20.0) and seen.get("publish") is False, "the second plan should see the session taken off both rates and not publish, got {}".format(seen))
        failed |= _check(my_predbat.rate_import is priced_import and my_predbat.rate_import.get(session_minute) == 50.0 and my_predbat.rate_export.get(session_minute) == 45.0, "the plan's own rates should be put back")
        failed |= _check(my_predbat.charge_window_best == [{"start": 0, "end": 60}] and my_predbat.charge_limit_best == [5.0], "the plan in force should be put back, got {} {}".format(my_predbat.charge_window_best, my_predbat.charge_limit_best))
        failed |= _check(my_predbat.load_scaling_dynamic == {}, "working out the session's rates should not leave load scaling behind")
        failed |= _check(octopus_module.SAVING_PLAN_REEVALUATE_MINUTES == 30, "the re-check interval is documented as 30 minutes")
    finally:
        for name in patched:
            if name in my_predbat.__dict__:
                del my_predbat.__dict__[name]
        for name, value in saved.items():
            setattr(my_predbat, name, value)
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
    return failed


def _test_saving_plan_true_cost(my_predbat):
    """saving_plan_true_cost(): the plan's metric, plus what pricing the session in credited it, less Octopus's reward."""
    failed = False
    if my_predbat is None:
        return failed
    start = "2026-12-04T17:00:00+00:00"
    values = [{"start": start, "expected_reward_pence": 60, "plan_assumed_pence": 150, "plan_assumed_remaining_pence": 150}, {"start": "2026-12-05T17:00:00+00:00", "expected_reward_pence": 99, "plan_assumed_pence": 99}]
    patched = {
        "run_prediction_metric": lambda *args, **kwargs: (1000.0, 0, 0, 0, 0, 0, 0, 0),
        "run_prediction": lambda *args, **kwargs: None,
        "value_saving_sessions": lambda import_kwh_time, export_kwh_time: values,
    }
    try:
        for name, func in patched.items():
            setattr(my_predbat, name, func)
        candidates = {datetime(2026, 12, 4, 17, tzinfo=timezone.utc)}
        failed |= _check(my_predbat.saving_plan_true_cost(True, candidates)[0] == 1000.0 + 150 - 60, "priced: metric plus what the rates credited, less the reward")
        failed |= _check(my_predbat.saving_plan_true_cost(False, candidates)[0] == 1000.0 - 60, "unpriced: metric less the reward")
        # A session under way: only the credit still to come goes back on, as the metric holds nothing for the past
        values[0]["plan_assumed_remaining_pence"] = 40
        failed |= _check(my_predbat.saving_plan_true_cost(True, candidates)[0] == 1000.0 + 40 - 60, "priced, under way: metric plus the credit still to come, less the reward")
        values[0]["expected_reward_pence"] = None
        failed |= _check(my_predbat.saving_plan_true_cost(True, candidates) == (None, None), "no reward, no cost")
    finally:
        for name in patched:
            my_predbat.__dict__.pop(name, None)
    return failed


def _test_saving_review_round2(my_predbat):
    """
    Second PR review (#2090): the credit added back to a priced plan's metric is blended across the PV scenarios as
    compute_metric() blends the metric; and saving_display_begin() runs no prediction when there is no event.
    """
    failed = False
    if my_predbat is None:
        return failed
    start = "2026-12-04T13:00:00+00:00"
    candidates = {datetime(2026, 12, 4, 13, tzinfo=timezone.utc)}
    credit_by_scenario = {False: 150.0, 1: 100.0, 2: 200.0}
    ran = []

    def fake_run_prediction(charge_limit, charge_window, export_window, export_limits, pv_scenario, *args, **kwargs):
        """Record which scenario ran, so value_saving_sessions() can answer for it."""
        ran.append(pv_scenario)

    def fake_value_saving_sessions(import_kwh_time, export_kwh_time):
        """The session's credit in the scenario last run."""
        credit = credit_by_scenario[ran[-1]]
        return [{"start": start, "expected_reward_pence": 60.0, "plan_assumed_pence": credit, "plan_assumed_remaining_pence": credit}]

    patched = {
        "run_prediction_metric": lambda *args, **kwargs: (1000.0, 0, 0, 0, 0, 0, 0, 0),
        "run_prediction": fake_run_prediction,
        "value_saving_sessions": fake_value_saving_sessions,
    }
    saved = (my_predbat.pv_metric10_weight, my_predbat.pv_metric90_weight, my_predbat.octopus_saving_slots, my_predbat.saving_baseline, my_predbat.saving_display_saved)
    real_get_arg = my_predbat.get_arg
    try:
        for name, func in patched.items():
            setattr(my_predbat, name, func)
        my_predbat.pv_metric10_weight, my_predbat.pv_metric90_weight = 0.15, 0.1
        cost, _ = my_predbat.saving_plan_true_cost(True, candidates)
        expected = 1000.0 + 0.75 * 150 + 0.15 * 100 + 0.1 * 200 - 60
        failed |= _check(abs(cost - expected) < 1e-6, "priced: the credit added back should be blended like the metric, expected {} got {}".format(expected, cost))
        failed |= _check(ran == [1, 2, False], "the nominal scenario should run last, got {}".format(ran))
        ran.clear()
        cost, _ = my_predbat.saving_plan_true_cost(False, candidates)
        failed |= _check(cost == 1000.0 - 60 and ran == [False], "unpriced: no credit to add back, so only the nominal run, got {} {}".format(cost, ran))
        ran.clear()
        my_predbat.pv_metric90_weight = 0.0
        cost, _ = my_predbat.saving_plan_true_cost(True, candidates)
        failed |= _check(abs(cost - (1000.0 + 0.85 * 150 + 0.15 * 100 - 60)) < 1e-6 and ran == [1, False], "PV90 off: only PV10 is blended in, got {} {}".format(cost, ran))

        # The weights shared with compute_metric(): PV90 only when simulated, and PV10 and PV90 scaled down together past 1
        my_predbat.pv_metric10_weight, my_predbat.pv_metric90_weight = 0.15, 0.1
        failed |= _check(my_predbat.pv_scenario_weights(False) == (0.85, 0.15, 0.0), "without PV90 its weight should go to nominal, got {}".format(my_predbat.pv_scenario_weights(False)))
        nominal, weight10, weight90 = my_predbat.pv_scenario_weights(True)
        failed |= _check(abs(nominal - 0.75) < 1e-9 and weight10 == 0.15 and weight90 == 0.1, "with PV90 all three should be weighted, got {}".format((nominal, weight10, weight90)))
        my_predbat.pv_metric10_weight, my_predbat.pv_metric90_weight = 0.8, 0.8
        nominal, weight10, weight90 = my_predbat.pv_scenario_weights(True)
        failed |= _check(abs(nominal) < 1e-9 and abs(weight10 - 0.5) < 1e-9 and abs(weight90 - 0.5) < 1e-9, "weights over 1 should be scaled down together, got {}".format((nominal, weight10, weight90)))

        # No event: saving_display_begin() has nothing to adjust, so it runs no prediction
        ran.clear()
        my_predbat.get_arg = lambda name, *args, **kwargs: True if name == "octopus_event_baseline" else real_get_arg(name, *args, **kwargs)
        my_predbat.saving_baseline = SavingBaseline()
        my_predbat.saving_display_saved = None
        my_predbat.octopus_saving_slots = []
        my_predbat.saving_display_begin()
        failed |= _check(ran == [] and my_predbat.saving_display_saved is None, "with no event no prediction should run, got {}".format(ran))
    finally:
        for name in patched:
            my_predbat.__dict__.pop(name, None)
        my_predbat.__dict__.pop("get_arg", None)
        my_predbat.pv_metric10_weight, my_predbat.pv_metric90_weight, my_predbat.octopus_saving_slots, my_predbat.saving_baseline, my_predbat.saving_display_saved = saved
    return failed


def _test_saving_review_round3(my_predbat):
    """
    Third PR review (#2090): the plan in force prices every candidate session in or none of them, so a newly joined
    session alongside an unpriced one resets to all priced before comparing, and sessions no longer in the plan are
    forgotten; and a joined session planned without its rate still gets the household's load scaling.
    """
    failed = False
    if my_predbat is None:
        return failed
    names = ("saving_baseline", "saving_session_baselines", "octopus_saving_slots", "saving_plan_unpriced", "saving_plan_key", "saving_plan_evaluated", "saving_plan_force_replan", "load_scaling_dynamic", "load_scaling_saving")
    saved = {name: getattr(my_predbat, name, None) for name in names}
    saved_args = dict(my_predbat.args)
    real_get_arg = my_predbat.get_arg
    calls = []
    try:
        base = my_predbat.now_utc.replace(minute=0, second=0, microsecond=0)
        start_a, start_b, start_old = base + timedelta(hours=3), base + timedelta(hours=5), base - timedelta(hours=3)

        def session(start):
            """A joined Power Down with a baseline."""
            return {"start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat(), "joined": True, "event_type": "TURN_DOWN", "baseline": [-1.0, -1.0]}

        my_predbat.args["octopus_saving_session"] = "event.test_saving_session"
        my_predbat.get_arg = lambda name, *args, **kwargs: True if name == "octopus_event_baseline" else real_get_arg(name, *args, **kwargs)
        my_predbat.saving_baseline = SavingBaseline()
        my_predbat.saving_plan_true_cost = lambda priced, candidates: calls.append(priced) or (None, None)

        # A was planned unpriced; B is newly joined, so the rates in force price B in but not A
        my_predbat.saving_session_baselines = [session(start_a), session(start_b)]
        my_predbat.saving_plan_unpriced = {start_a}
        my_predbat.saving_plan_key = (start_a,)
        my_predbat.saving_plan_force_replan = False
        my_predbat.choose_saving_session_plan()
        failed |= _check(my_predbat.saving_plan_unpriced == set() and my_predbat.saving_plan_force_replan, "a mix of priced and unpriced should be reset to all priced with a replan, got {}".format(my_predbat.saving_plan_unpriced))
        failed |= _check(calls == [] and my_predbat.saving_plan_key is None, "no comparison should run on the mixed rates, got {}".format(calls))

        # Once the next fetch has built the rates with both priced in (clearing the flag) and replanned, the comparison runs
        my_predbat.saving_plan_force_replan = False
        my_predbat.choose_saving_session_plan()
        failed |= _check(calls == [True], "the next cycle should compare with both priced in, got {}".format(calls))

        # A session no longer in the plan is forgotten, leaving the plan in force unpriced for the one still in it
        calls.clear()
        my_predbat.saving_session_baselines = [session(start_a)]
        my_predbat.saving_plan_unpriced = {start_a, start_old}
        my_predbat.saving_plan_key = None
        my_predbat.saving_plan_force_replan = False
        my_predbat.choose_saving_session_plan()
        failed |= _check(my_predbat.saving_plan_unpriced == {start_a} and calls == [], "a stale session should be dropped, comparing after the next fetch, got {} {}".format(my_predbat.saving_plan_unpriced, calls))
        my_predbat.saving_plan_force_replan = False
        my_predbat.choose_saving_session_plan()
        failed |= _check(calls == [False], "after the fetch the rest should be compared unpriced, got {}".format(calls))

        # The load scaling applies to a joined Power Down planned without its rate, but its rates are left alone
        slot_a = {"start": start_a.isoformat(), "end": (start_a + timedelta(minutes=30)).isoformat(), "rate": 30.0, "state": False}
        slot_up = {"start": start_b.isoformat(), "end": (start_b + timedelta(minutes=30)).isoformat(), "rate": 30.0, "state": False, "event_type": "TURN_UP"}
        my_predbat.octopus_saving_slots = [slot_a, slot_up]
        my_predbat.saving_plan_unpriced = {start_a, start_b}
        failed |= _check(my_predbat.saving_slots_unpriced() == [slot_a, slot_up] and my_predbat.saving_slots_priced() == [], "both slots should be unpriced")
        my_predbat.load_scaling_saving = 0.8
        my_predbat.load_scaling_dynamic = {}
        minute_a = int((start_a - my_predbat.midnight_utc).total_seconds() // 60)
        minute_b = int((start_b - my_predbat.midnight_utc).total_seconds() // 60)
        rates = {minute: 25.0 for minute in range(0, 3 * 1440)}
        my_predbat.load_saving_slot(my_predbat.saving_slots_unpriced(), rates, export=False, scale_only=True)
        failed |= _check(all(rate == 25.0 for rate in rates.values()), "scale_only should leave the rates alone")
        failed |= _check(all(my_predbat.load_scaling_dynamic.get(minute) == 0.8 for minute in range(minute_a, minute_a + 30)), "the unpriced Power Down should get the load scaling")
        failed |= _check(minute_b not in my_predbat.load_scaling_dynamic, "a Power Up should not be scaled down")
        my_predbat.saving_plan_unpriced = set()
        failed |= _check(my_predbat.saving_slots_unpriced() == [], "with nothing unpriced there should be no unpriced slots")
    finally:
        my_predbat.__dict__.pop("saving_plan_true_cost", None)
        my_predbat.__dict__.pop("get_arg", None)
        for name, value in saved.items():
            setattr(my_predbat, name, value)
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
    return failed


def _test_saving_review_round4(my_predbat):
    """
    Fourth PR review (#2090): a rate override or manual rate replaces a saving session's rate in its minutes (an
    incremental one adds to it), so those minutes keep the user's rate when published, get no session rate added or
    taken away in the plan compared, and earn the plan no session credit to add back.
    """
    failed = False
    if my_predbat is None:
        return failed
    names = (
        "rate_import",
        "rate_export",
        "rate_export_max",
        "rate_import_replicated",
        "rate_export_replicated",
        "octopus_saving_slots",
        "saving_plan_unpriced",
        "saving_baseline",
        "saving_session_baselines",
        "now_utc",
        "import_today",
        "export_today",
        "load_scaling_dynamic",
    )
    saved = {name: getattr(my_predbat, name, None) for name in names}
    saved_args = dict(my_predbat.args)
    real_get_arg = my_predbat.get_arg
    try:
        now_utc = my_predbat.midnight_utc + timedelta(hours=15)
        start_utc = my_predbat.midnight_utc + timedelta(hours=17)
        first = 17 * 60
        my_predbat.now_utc = now_utc
        my_predbat.import_today, my_predbat.export_today = {}, {}
        my_predbat.rate_export_max = 15.0
        # The plan exports 3 kWh and imports 0.5 kWh in each half hour of a 17:00-18:00 event

        def in_event(at):
            """True inside the 17:00-18:00 event."""
            return start_utc <= at < start_utc + timedelta(hours=1)

        series_import = _plan_series(now_utc, lambda at: 0.5 / 6 if in_event(at) else 0.0, 4 * 60)
        series_export = _plan_series(now_utc, lambda at: 3.0 / 6 if in_event(at) else 0.0, 4 * 60)

        # With every minute carrying the event rate, the credit is the rate on the plan's net export, as before
        net = predicted_session_net(series_import, series_export, start_utc, 2, now_utc)
        failed |= _check(session_credit_pence(series_import, series_export, start_utc, 2, now_utc, 10.0) == assumed_session_value_pence(net, 10.0) == 50, "with no override the credit should be the rate on net export (50p)")
        # With the import rate overridden throughout, only the export is credited
        failed |= _check(session_credit_pence(series_import, series_export, start_utc, 2, now_utc, 10.0, import_share=lambda when, minutes: 0.0) == 60, "with import overridden only the 6 kWh export should be credited")

        # Tags: a fixed or manual override replaces the rate, an incremental one adds to it
        my_predbat.rate_import_replicated = {first + minute: "user" for minute in range(30)}
        my_predbat.rate_import_replicated.update({first + 30 + minute: "increment" for minute in range(30)})
        my_predbat.rate_export_replicated = {first + minute: "manual" for minute in range(15)}
        failed |= _check(my_predbat.saving_rate_overridden(first) and not my_predbat.saving_rate_overridden(first + 30), "user replaces the event rate, increment does not")
        failed |= _check(my_predbat.saving_rate_overridden(first, export=True) and not my_predbat.saving_rate_overridden(first + 20, export=True), "a manual export rate replaces the event rate")
        failed |= _check(my_predbat.saving_rate_share(start_utc, 30, export=True) == 0.5, "half the first export half hour carries the event rate")
        my_predbat.rate_export_max = 0.0
        failed |= _check(my_predbat.saving_rate_share(start_utc + timedelta(minutes=30), 30, export=True) == 0.0, "without an export tariff no export minute carries the event rate")
        my_predbat.rate_export_max = 15.0

        # The plan's credit leaves out the overridden minutes: import only charged in the second half hour, export credited
        # for 15 minutes of the first and all of the second
        my_predbat.saving_baseline = SavingBaseline()
        my_predbat.saving_session_baselines = [{"start": start_utc.isoformat(), "end": (start_utc + timedelta(hours=1)).isoformat(), "joined": True, "octopoints_per_kwh": 80, "baseline": [-1.0, -1.0]}]
        values = my_predbat.value_saving_sessions(series_import, series_export)
        expected = int(round(10.0 * (1.5 + 3.0 - 0.5)))
        failed |= _check(values and values[0]["plan_assumed_remaining_pence"] == expected, "the credit should leave out the overridden minutes, expected {} got {}".format(expected, values and values[0]["plan_assumed_remaining_pence"]))

        # The compared plan neither adds nor takes away the event rate in an overridden minute
        my_predbat.rate_import = {minute: 50.0 for minute in range(0, 2 * 1440)}
        my_predbat.rate_export = {minute: 15.0 for minute in range(0, 2 * 1440)}
        my_predbat.octopus_saving_slots = [{"start": start_utc.isoformat(), "end": (start_utc + timedelta(hours=1)).isoformat(), "rate": 10.0, "state": False}]
        delta_import, delta_export = my_predbat.saving_rate_deltas({start_utc})
        failed |= _check(delta_import[first] == 0.0 and delta_import[first + 30] == 10.0, "the overridden import minute should get no event rate, got {} {}".format(delta_import[first], delta_import[first + 30]))
        failed |= _check(delta_export[first] == 0.0 and delta_export[first + 20] == 10.0, "the overridden export minute should get no event rate, got {} {}".format(delta_export[first], delta_export[first + 20]))

        # Published rates: an overridden minute keeps the user's rate
        my_predbat.args["octopus_saving_session"] = "event.test_saving_session"
        my_predbat.get_arg = lambda name, *args, **kwargs: True if name == "octopus_event_baseline" else real_get_arg(name, *args, **kwargs)
        my_predbat.saving_plan_unpriced = set()
        my_predbat.saving_baseline.baseline_for = lambda start_local, slots: ([-1.0, -1.0], {"days_used": 10})
        display_import, display_export = my_predbat.saving_display_rates(series_import, series_export)
        failed |= _check(display_import is not None and display_import[first] == 50.0, "an overridden import minute should keep the user's rate, got {}".format(display_import and display_import[first]))
        failed |= _check(display_import is not None and display_import[first + 30] != 50.0, "an incremental override's minute should still be adjusted")
        failed |= _check(display_export is not None and display_export[first] == 15.0 and display_export[first + 20] != 15.0, "only the overridden export minutes should keep their rate")
    finally:
        my_predbat.__dict__.pop("get_arg", None)
        for name, value in saved.items():
            setattr(my_predbat, name, value)
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
    return failed


def _test_saving_review_round5(my_predbat):
    """
    Fifth PR review (#2090): once which events are priced in changes, this cycle's rates no longer match it until the
    next fetch, so a later plan in the same cycle (the late recompute of an ageing plan) neither publishes adjusted
    rates nor compares plans; once the next cycle has fetched and replanned, both go ahead.
    """
    failed = False
    if my_predbat is None:
        return failed
    names = ("saving_baseline", "saving_session_baselines", "octopus_saving_slots", "saving_plan_unpriced", "saving_plan_key", "saving_plan_evaluated", "saving_plan_force_replan", "saving_display_saved", "rate_import")
    saved = {name: getattr(my_predbat, name, None) for name in names}
    saved_args = dict(my_predbat.args)
    real_get_arg = my_predbat.get_arg
    calls = []
    try:
        base = my_predbat.now_utc.replace(minute=0, second=0, microsecond=0)
        start_a, start_b = base + timedelta(hours=3), base + timedelta(hours=5)

        def session(start):
            """A joined Power Down with a baseline."""
            return {"start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat(), "joined": True, "event_type": "TURN_DOWN", "baseline": [-1.0, -1.0]}

        my_predbat.args["octopus_saving_session"] = "event.test_saving_session"
        my_predbat.get_arg = lambda name, *args, **kwargs: True if name == "octopus_event_baseline" else real_get_arg(name, *args, **kwargs)
        my_predbat.saving_baseline = SavingBaseline()
        my_predbat.saving_plan_true_cost = lambda priced, candidates: calls.append(("compare", priced)) or (None, None)
        my_predbat.run_prediction = lambda *args, **kwargs: calls.append(("predict",))
        my_predbat.octopus_saving_slots = [{"start": start_a.isoformat(), "end": (start_a + timedelta(hours=1)).isoformat(), "rate": 30.0, "state": False}]
        my_predbat.rate_import = {minute: 25.0 for minute in range(0, 2 * 1440)}

        # A was planned unpriced and B is newly joined: the plan without a recompute resets to all priced, for the next fetch
        my_predbat.saving_session_baselines = [session(start_a), session(start_b)]
        my_predbat.saving_plan_unpriced = {start_a}
        my_predbat.saving_plan_key = (start_a,)
        my_predbat.saving_plan_force_replan = False
        my_predbat.update_saving_session_plan(recomputed=False)
        failed |= _check(my_predbat.saving_plan_unpriced == set() and my_predbat.saving_plan_force_replan, "the mix should be reset to all priced with a replan")

        # The same cycle's late recompute: its rates still price A out, so it neither adjusts the published rates nor compares
        my_predbat.saving_display_saved = None
        my_predbat.saving_display_begin()
        failed |= _check(calls == [] and my_predbat.saving_display_saved is None, "the late recompute should not adjust the published rates, got {}".format(calls))
        my_predbat.update_saving_session_plan(recomputed=True)
        failed |= _check(calls == [], "the late recompute should not compare plans on rates that don't match, got {}".format(calls))

        # The next cycle fetches the rates for the new set and clears the flag: now it compares, with both priced in
        my_predbat.saving_plan_force_replan = False
        my_predbat.update_saving_session_plan(recomputed=True)
        failed |= _check(calls == [("compare", True)], "after the fetch the comparison should run with both priced in, got {}".format(calls))
        calls.clear()
        my_predbat.saving_display_begin()
        failed |= _check(calls == [("predict",)], "after the fetch the published rates should be worked out again, got {}".format(calls))
    finally:
        for name in ("saving_plan_true_cost", "run_prediction", "get_arg"):
            my_predbat.__dict__.pop(name, None)
        for name, value in saved.items():
            setattr(my_predbat, name, value)
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
    return failed


def _test_saving_plan_end_to_end(my_predbat):
    """
    choose_saving_session_plan() on a real plan (#2090): a 17:00-18:00 session priced at 100p on the committed template,
    with a 10 kWh battery at 60%. Against a baseline of 3 kWh exported each half hour, which the battery can't beat, the
    session earns nothing either way, so the plan made without it priced in is cheaper and is chosen. Against a baseline
    of 0.2 kWh imported, exporting through the session earns a reward, so the priced plan is kept. Either way the plan
    in force and its rates are put back. my_predbat is unused: a fresh instance is loaded, as test_plan_dark_freeze does.
    """
    import contextlib
    import io

    from tests.test_infra import reset_inverter
    from tests.test_random_scenarios import RANDOM_TEMPLATE, apply_scenario_to_predbat
    from unit_test import create_predbat

    failed = False
    session_start, minutes_now = 17 * 60, 15 * 60

    def day(fn):
        """A per-minute daily profile."""
        return [fn(minute) for minute in range(1440)]

    scenario = {
        "id": 0,
        "seed": 0,
        "params": {
            "battery": {"soc_max_kwh": 10.0, "initial_soc_percent": 60.0, "rate_max_charge_kw": 3.0, "rate_max_discharge_kw": 3.0},
            "inverter": {"hybrid": True, "inverter_limit_kw": 5.0, "export_limit_kw": 5.0},
            "clock": {"minutes_now": minutes_now},
            "load_scaling": {"nominal": 1.0, "pv10": 1.0, "pv90": 1.0},
        },
        "data": {
            "rate_import_day": day(lambda minute: 25.0),
            "rate_export_day": day(lambda minute: 15.0),
            "load_day_kwh": day(lambda minute: 0.5 / 60.0),
            "pv_day_kw": day(lambda minute: 3.0 if 8 * 60 <= minute < 16 * 60 else 0.0),
        },
    }
    for baseline, expect_unpriced in (([-3.0, -3.0], True), ([0.2, 0.2], False)):
        predbat = create_predbat()
        with contextlib.redirect_stdout(io.StringIO()):
            reset_inverter(predbat)
            predbat.read_debug_yaml(RANDOM_TEMPLATE)
            predbat.config_root = "./"
            predbat.save_restore_dir = "./"
            predbat.load_user_config()
            apply_scenario_to_predbat(predbat, scenario)
            predbat.args["threads"] = 0
            predbat.plan_valid = False
            predbat.debug_enable = False
            start = predbat.midnight_utc + timedelta(minutes=session_start)
            slot = {"start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat(), "rate": 100.0, "state": True}
            predbat.octopus_saving_slots = [slot]
            rate_import, rate_export = dict(predbat.rate_import), dict(predbat.rate_export)
            predbat.load_saving_slot([slot], rate_import, export=False, rate_replicate={})
            predbat.load_saving_slot([slot], rate_export, export=True, rate_replicate={})
            predbat.rate_import, predbat.rate_export = rate_import, rate_export
            predbat.rate_export_max = max(rate_export.values())
            predbat.calculate_plan(recompute=True)
            predbat.args["octopus_saving_session"] = "event.test_saving_session"
            predbat.saving_baseline = SavingBaseline()
            predbat.import_today, predbat.export_today = {}, {}
            predbat.saving_session_baselines = [{"start": slot["start"], "end": slot["end"], "joined": True, "event_type": "TURN_DOWN", "octopoints_per_kwh": 800, "baseline": baseline}]
            real_get_arg = predbat.get_arg
            predbat.get_arg = lambda name, *args, real_get_arg=real_get_arg, **kwargs: True if name == "octopus_event_baseline" else real_get_arg(name, *args, **kwargs)
            before = (list(predbat.export_window_best), list(predbat.export_limits_best), predbat.rate_import[session_start], predbat.rate_export[session_start])
            predbat.choose_saving_session_plan()
        after = (list(predbat.export_window_best), list(predbat.export_limits_best), predbat.rate_import[session_start], predbat.rate_export[session_start])
        comparison = predbat.saving_plan_comparison or {}
        failed |= _check(bool(predbat.saving_plan_unpriced) == expect_unpriced, "baseline {}: expected unpriced {} from {}".format(baseline, expect_unpriced, comparison))
        failed |= _check(predbat.saving_plan_force_replan == expect_unpriced, "baseline {}: a switch, and only a switch, should force a replan".format(baseline))
        failed |= _check(before == after, "baseline {}: the plan in force and its rates should be put back, {} became {}".format(baseline, before, after))
        if expect_unpriced:
            failed |= _check(comparison.get("priced_reward_pence") == 0, "a baseline the battery can't beat should earn nothing, got {}".format(comparison))
        else:
            failed |= _check(comparison.get("priced_reward_pence", 0) > comparison.get("unpriced_reward_pence", 0), "the priced plan should earn more reward, got {}".format(comparison))
            # Publishing the plan (#2090): the published rates value the session at its real reward - in each half hour
            # (published rate - tariff rate) x net import = -reward - and the planner's own rates are back in force afterwards
            predbat.saving_baseline.baseline_for = lambda start_local, slots, baseline=baseline: (list(baseline), {"days_used": 10})
            full_import = predbat.rate_import[session_start]
            applied = 0.0 if predbat.saving_session_unpriced(slot["start"]) else 100.0
            with contextlib.redirect_stdout(io.StringIO()):
                predbat.calculate_plan(recompute=False)
            display = predbat.rate_import_display
            net = predicted_session_net(predbat.import_kwh_time_best, predbat.export_kwh_time_best, start, 2, predbat.now_utc)
            for index in range(2):
                reward = 100.0 * max(0.0, baseline[index] - net[index])
                shown = (display[session_start + 30 * index] - (full_import - applied)) if display else 0.0
                failed |= _check(
                    abs(shown * net[index] + reward) < 0.05, "baseline {} half hour {}: the published rate should add {}p for net {} (reward {}p), added {}p".format(baseline, index, -reward / net[index] if net[index] else 0, net[index], reward, shown)
                )
            failed |= _check(predbat.rate_import[session_start] == full_import and predbat.prediction.rate_import[session_start] == full_import, "the planner's rates should be back in force after publishing")

            # A failure while publishing still puts the planner's rates back, so the next cycle neither publishes the full
            # event rate nor restores stale rates over fresh ones
            def failing_publish(*args, **kwargs):
                """Stand in for publish_html_plan() failing part way through publishing."""
                raise RuntimeError("publish failed")

            predbat.publish_html_plan = failing_publish
            raised = False
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    predbat.calculate_plan(recompute=False)
            except RuntimeError:
                raised = True
            failed |= _check(raised, "the publishing failure should reach the caller")
            failed |= _check(predbat.saving_display_saved is None, "a publishing failure should not leave the display rates swapped in")
            failed |= _check(predbat.rate_import[session_start] == full_import and predbat.prediction.rate_import[session_start] == full_import, "the planner's rates should be back in force after a publishing failure")
    return failed


def _test_saving_import_only_end_to_end(my_predbat):
    """
    An import-only tariff (no export tariff) end to end (#2090): the baseline is worked out from recorded history, the
    event's rate goes on import only, the plan earns by cutting its import with the battery, the reward and the credit
    the plan assumes come from import alone, the published import rate values the event at its real reward, and the
    export rates are never touched. A 4 kWh battery at 60% faces a 4 kW evening load in a 17:00-18:00 event at 100p,
    then an 18:00-21:00 peak at 40p. Against a baseline of 2 kWh imported per half hour, which the battery can beat, the
    plan with the event priced in is kept. Against a baseline it can't beat, it earns nothing either way, so the plan
    that keeps the battery for the peak is chosen. my_predbat is unused: a fresh instance is loaded.
    """
    import contextlib
    import io

    from tests.test_infra import reset_inverter
    from tests.test_random_scenarios import RANDOM_TEMPLATE, apply_scenario_to_predbat
    from unit_test import create_predbat

    failed = False
    session_start, minutes_now = 17 * 60, 15 * 60
    event_rate = 100.0

    def day(fn):
        """A per-minute daily profile."""
        return [fn(minute) for minute in range(1440)]

    scenario = {
        "id": 0,
        "seed": 0,
        "params": {
            "battery": {"soc_max_kwh": 4.0, "initial_soc_percent": 60.0, "rate_max_charge_kw": 3.0, "rate_max_discharge_kw": 3.0},
            "inverter": {"hybrid": True, "inverter_limit_kw": 5.0, "export_limit_kw": 5.0},
            "clock": {"minutes_now": minutes_now},
            "load_scaling": {"nominal": 1.0, "pv10": 1.0, "pv90": 1.0},
        },
        "data": {
            "rate_import_day": day(lambda minute: 40.0 if 18 * 60 <= minute < 21 * 60 else 25.0),
            "rate_export_day": day(lambda minute: 0.0),
            "load_day_kwh": day(lambda minute: (4.0 if 17 * 60 <= minute < 18 * 60 else 1.0 if 18 * 60 <= minute < 21 * 60 else 0.3) / 60.0),
            "pv_day_kw": day(lambda minute: 0.0),
        },
    }
    for history_kwh, expect_unpriced in ((2.0, False), (0.2, True)):
        label = "baseline {} kWh".format(history_kwh)
        predbat = create_predbat()
        with contextlib.redirect_stdout(io.StringIO()):
            reset_inverter(predbat)
            predbat.read_debug_yaml(RANDOM_TEMPLATE)
            predbat.config_root = "./"
            predbat.save_restore_dir = "./"
            predbat.load_user_config()
            apply_scenario_to_predbat(predbat, scenario)
            predbat.args["threads"] = 0
            predbat.plan_valid = False
            predbat.debug_enable = False
            predbat.rate_export_max = max(predbat.rate_export.values())
        failed |= _check(predbat.rate_export_max <= 0, "{}: the scenario should have no export tariff, got {}".format(label, predbat.rate_export_max))
        start = predbat.midnight_utc + timedelta(minutes=session_start)
        start_local = start.astimezone(predbat.local_tz)

        # The baseline, from recorded history: the household normally imports history_kwh in each half hour of the event.
        # A day with an Octopus event on it, when it imported nothing, is left out
        history = SavingBaseline()
        event_day = start_local.date()
        recorded = 0
        back = 1
        while recorded < 12:
            past = event_day - timedelta(days=back)
            back += 1
            if is_non_working_day(past):
                continue
            values = [0.15] * SLOTS_PER_DAY
            values[34] = values[35] = history_kwh
            history.net[past.isoformat()] = values
            recorded += 1
        skipped = (event_day - timedelta(days=1)) if not is_non_working_day(event_day - timedelta(days=1)) else (event_day - timedelta(days=3))
        history.net[skipped.isoformat()][34] = history.net[skipped.isoformat()][35] = 0.0
        history.session_days[skipped.isoformat()] = {"joined": True}
        baseline, info = history.baseline_for(start_local, 2)
        failed |= _check(baseline == [history_kwh, history_kwh] and info.get("days_used") == 10, "{}: the baseline should be {} kWh from 10 working days, got {} {}".format(label, history_kwh, baseline, info))
        failed |= _check(skipped.isoformat() not in info.get("days", []), "{}: the event day in the history should be left out, got {}".format(label, info))
        if not baseline:
            continue

        slot = {"start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat(), "rate": event_rate, "state": False}
        with contextlib.redirect_stdout(io.StringIO()):
            predbat.octopus_saving_slots = [slot]
            # As fetch prices it in: the event rate on import, and on export only with an export tariff
            rate_import, rate_export = dict(predbat.rate_import), dict(predbat.rate_export)
            predbat.load_saving_slot([slot], rate_import, export=False, rate_replicate={})
            if predbat.rate_export_max > 0:
                predbat.load_saving_slot([slot], rate_export, export=True, rate_replicate={})
            predbat.rate_import, predbat.rate_export = rate_import, rate_export
            predbat.calculate_plan(recompute=True)
            predbat.args["octopus_saving_session"] = "event.test_saving_session"
            predbat.saving_baseline = history
            predbat.import_today, predbat.export_today = {}, {}
            predbat.saving_session_baselines = [{"start": slot["start"], "end": slot["end"], "joined": True, "event_type": "TURN_DOWN", "octopoints_per_kwh": event_rate * 8, "baseline": baseline}]
            real_get_arg = predbat.get_arg
            predbat.get_arg = lambda name, *args, real_get_arg=real_get_arg, **kwargs: True if name == "octopus_event_baseline" else real_get_arg(name, *args, **kwargs)
        export_tariff = dict(predbat.rate_export)

        # The event's rate goes on import only: the compared plan adds or takes away nothing on export
        delta_import, delta_export = predbat.saving_rate_deltas({start})
        failed |= _check(delta_import.get(session_start) == event_rate and delta_import.get(session_start - 1) == 0.0, "{}: the event rate should go on import in the event only".format(label))
        failed |= _check(not any(delta_export.values()), "{}: no event rate should go on export without an export tariff".format(label))

        # The plan cuts its import with the battery; the reward is for import below the baseline, and the credit the plan
        # assumes is the event rate on the import it still has, with nothing for export
        values = predbat.value_saving_sessions(predbat.import_kwh_time_best, predbat.export_kwh_time_best)
        value = values[0] if values else {}
        net = value.get("predicted_net") or [None, None]
        imported = [running_total_at(predbat.import_kwh_time_best, start + timedelta(minutes=30 * (index + 1))) - running_total_at(predbat.import_kwh_time_best, start + timedelta(minutes=30 * index)) for index in range(2)]
        exported = running_total_at(predbat.export_kwh_time_best, start + timedelta(hours=1)) - running_total_at(predbat.export_kwh_time_best, start)
        expected_reward = int(round(sum(max(0.0, history_kwh - kwh) for kwh in net if kwh is not None) * event_rate))
        failed |= _check(value.get("expected_reward_pence") == expected_reward, "{}: expected reward {}p for net {}, got {}".format(label, expected_reward, net, value))
        failed |= _check(
            value.get("plan_assumed_remaining_pence") == int(round(-event_rate * sum(imported))), "{}: the plan's credit should be the event rate on its import ({} kWh) alone, got {}".format(label, imported, value.get("plan_assumed_remaining_pence"))
        )
        if not expect_unpriced:
            failed |= _check(all(kwh is not None and kwh < history_kwh for kwh in net), "{}: the priced plan should import less than the baseline in the event, got {}".format(label, net))
            failed |= _check(expected_reward > 0, "{}: cutting import below the baseline should earn a reward".format(label))

        # The comparison
        with contextlib.redirect_stdout(io.StringIO()):
            predbat.choose_saving_session_plan()
        comparison = predbat.saving_plan_comparison or {}
        failed |= _check(bool(predbat.saving_plan_unpriced) == expect_unpriced, "{}: expected unpriced {} from {}".format(label, expect_unpriced, comparison))
        failed |= _check(not comparison.get("same_event_net"), "{}: the two plans should do different things in the event, got {}".format(label, comparison))
        if expect_unpriced:
            failed |= _check(comparison.get("priced_reward_pence") == 0 and comparison.get("unpriced_reward_pence") == 0, "{}: a baseline the battery can't beat should earn nothing either way, got {}".format(label, comparison))
        else:
            failed |= _check(comparison.get("priced_reward_pence", 0) > comparison.get("unpriced_reward_pence", 0), "{}: the priced plan should earn more reward, got {}".format(label, comparison))

            # Publishing: the import rate values each half hour at its real reward - (published - tariff) x net import =
            # -reward - and the export rates are left as the tariff
            tariff_import = predbat.rate_import[session_start] - event_rate
            predbat.saving_baseline.baseline_for = lambda start_local, slots, baseline=baseline: (list(baseline), {"days_used": 10})
            with contextlib.redirect_stdout(io.StringIO()):
                predbat.calculate_plan(recompute=False)
            display_import, display_export = predbat.rate_import_display, predbat.rate_export_display
            failed |= _check(display_import is not None and display_export is not None, "{}: the published rates should be adjusted".format(label))
            if display_import is not None and display_export is not None:
                net = predicted_session_net(predbat.import_kwh_time_best, predbat.export_kwh_time_best, start, 2, predbat.now_utc)
                for index in range(2):
                    minute = session_start + 30 * index
                    reward = event_rate * max(0.0, history_kwh - net[index])
                    shown = display_import[minute] - tariff_import
                    failed |= _check(
                        abs(shown * net[index] + reward) < 0.05, "{} half hour {}: published import rate should add {}p for net {} (reward {}p), added {}p".format(label, index, -reward / net[index] if net[index] else 0, net[index], reward, shown)
                    )
                failed |= _check(all(display_export[minute] == export_tariff[minute] for minute in range(session_start, session_start + 60)), "{}: the published export rates should be the tariff in the event".format(label))
            failed |= _check(all(predbat.rate_export[minute] == export_tariff[minute] for minute in range(session_start - 60, session_start + 120)), "{}: the export rates should never get the event rate".format(label))
        failed |= _check(exported < 0.01, "{}: with no export tariff the plan should not export in the event, got {} kWh".format(label, exported))
    return failed


def _test_saving_review_fixes(my_predbat):
    """
    PR review fixes (#2090): a session with no reported rate and no octopus_saving_session_rate fallback is left unvalued, as
    fetch_octopus_sessions() leaves it unpriced; the live Axle short-notice classification survives a reload; a session
    running past midnight publishes without error; and the baseline history round-trips through a debug dump as a real
    SavingBaseline, so a replay can use it.
    """
    failed = False
    if my_predbat is None:
        return failed
    from userinterface import DEBUG_YAML_LOADER

    names = ("saving_session_baselines", "saving_baseline", "octopus_saving_slots", "saving_plan_unpriced", "rate_import", "rate_export", "rate_export_max", "now_utc", "import_today", "export_today")
    saved = {name: getattr(my_predbat, name, None) for name in names}
    saved_args = dict(my_predbat.args)
    try:
        start_utc = my_predbat.midnight_utc + timedelta(days=1, hours=17)
        session = {"start": start_utc.isoformat(), "end": (start_utc + timedelta(hours=1)).isoformat(), "joined": True, "octopoints_per_kwh": None, "baseline": [-1.0, -1.0]}
        my_predbat.saving_baseline = SavingBaseline()
        my_predbat.saving_session_baselines = [session]
        my_predbat.import_today, my_predbat.export_today = {}, {}
        series = _plan_series(my_predbat.now_utc, lambda at: 0.0, 3000)
        # No rate reported and no fallback: nothing priced it in, so nothing values it
        my_predbat.args.pop("octopus_saving_session_rate", None)
        failed |= _check(my_predbat.value_saving_sessions(series, series) == [], "a session with no rate and no fallback should not be valued")
        # With a fallback configured it is priced, and valued, at that rate
        my_predbat.args["octopus_saving_session_rate"] = 20.0
        values = my_predbat.value_saving_sessions(series, series)
        failed |= _check(len(values) == 1 and values[0].get("rate_pence") == 20.0, "a session with a fallback rate should be valued at it, got {}".format(values))

        # A day-ahead Axle event near local midnight keeps its live classification after a reload
        store = SavingBaseline()
        store.axle_events["2026-07-01T23:15:00+00:00"] = {"date": "2026-07-02", "first_seen": "2026-07-01T22:00:00+00:00", "short_notice": False}
        reloaded = SavingBaseline(store.to_dict())
        failed |= _check(reloaded.axle_events["2026-07-01T23:15:00+00:00"]["short_notice"] is False, "the saved short_notice should survive a reload, got {}".format(reloaded.axle_events))
        # A record saved without one is still classified
        legacy = store.to_dict()
        del legacy["axle_events"]["2026-07-01T23:15:00+00:00"]["short_notice"]
        failed |= _check("short_notice" in SavingBaseline(legacy).axle_events["2026-07-01T23:15:00+00:00"], "a record saved without short_notice should be classified on load")

        # A session from 23:30 to 00:30 has a baseline for its first half hour only; publishing it must not fail
        late_start = my_predbat.midnight_utc + timedelta(days=1) - timedelta(minutes=30)
        late_local = late_start.astimezone(my_predbat.local_tz)
        my_predbat.saving_baseline.baseline_for = lambda start_local, slots: ([-1.0], {"days_used": 10})
        my_predbat.octopus_saving_slots = [{"start": late_start.isoformat(), "end": (late_start + timedelta(hours=1)).isoformat(), "rate": 20.0, "state": True}]
        my_predbat.saving_plan_unpriced = set()
        my_predbat.rate_import = {minute: 25.0 for minute in range(-1440, 2 * 1440)}
        my_predbat.rate_export = {minute: 15.0 for minute in range(-1440, 2 * 1440)}
        my_predbat.rate_export_max = 15.0
        my_predbat.args["octopus_saving_session"] = "event.test_saving_session"
        real_get_arg = my_predbat.get_arg
        my_predbat.get_arg = lambda name, *args, **kwargs: True if name == "octopus_event_baseline" else real_get_arg(name, *args, **kwargs)
        try:
            display = my_predbat.saving_display_rates(series, _plan_series(my_predbat.now_utc, lambda at: 0.05 if at >= late_start else 0.0, 3000))
            failed |= _check(display[0] is not None, "the session before midnight should still be adjusted")
        except IndexError as e:
            failed |= _check(False, "a session running past midnight should publish without error, got {} ({})".format(e, late_local))
        finally:
            my_predbat.__dict__.pop("get_arg", None)

        # The baseline history in a debug dump comes back as a SavingBaseline a replay can use
        history = SavingBaseline()
        history.net["2026-12-01"] = [0.0] * SLOTS_PER_DAY
        my_predbat.saving_baseline = history
        text = my_predbat.create_debug_yaml(write_file=False)
        loader = DEBUG_YAML_LOADER(text)
        try:
            debug = loader.get_single_data()
            unknown = set(loader.unknown_object_tags)
        finally:
            loader.dispose()
        failed |= _check(not unknown, "a dump should hold no object the replay loader does not know, got {}".format(sorted(unknown)))
        restored = debug.get("saving_baseline")
        failed |= _check(isinstance(restored, SavingBaseline) and restored.net.get("2026-12-01") == [0.0] * SLOTS_PER_DAY, "the baseline history should replay as a SavingBaseline, got {}".format(type(restored)))
    finally:
        for name, value in saved.items():
            setattr(my_predbat, name, value)
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
    return failed


def _test_saving_display_rates(my_predbat):
    """
    saving_display_rates() (#2090): in each half hour of a joined session with a baseline, the published rates
    replace the full session rate the planner added with the real reward over the net export - from the plan
    for half hours to come, from the recorded net for those over - or nothing when the baseline isn't beaten.
    """
    failed = False
    if my_predbat is None:
        return failed
    names = ("args", "saving_baseline", "octopus_saving_slots", "saving_plan_unpriced", "rate_import", "rate_export", "rate_export_max", "now_utc", "import_today", "export_today")
    saved = {name: getattr(my_predbat, name, None) for name in names}
    saved_args = dict(my_predbat.args)
    real_get_arg = my_predbat.get_arg
    try:
        switch = {"on": True}
        my_predbat.get_arg = lambda name, *args, **kwargs: switch["on"] if name == "octopus_event_baseline" else real_get_arg(name, *args, **kwargs)
        my_predbat.args["octopus_saving_session"] = "event.test_saving_session"
        midnight = my_predbat.midnight_utc
        # Session 17:00-18:00 today; the clock is at 17:30, so the first half hour is over and the second is to come
        start = midnight + timedelta(hours=17)
        my_predbat.now_utc = start + timedelta(minutes=30)
        my_predbat.import_today, my_predbat.export_today = {}, {}
        store = SavingBaseline()
        store.baseline_for = lambda start_local, slots: ([-2.0, -2.0], {"days_used": 10})
        local_start = start.astimezone(my_predbat.local_tz)
        day = store.net.setdefault(local_start.date().isoformat(), [None] * 48)
        day[local_start.hour * 2 + local_start.minute // 30] = -2.5  # recorded: beat the baseline by 0.5 kWh
        my_predbat.saving_baseline = store
        rate = 16.0
        my_predbat.rate_export_max = 15.0
        first = int((start - midnight).total_seconds() // 60)
        # The rates as fetch leaves them: the session rate added to both for the hour
        my_predbat.rate_import = {minute: 30.0 + (rate if first <= minute < first + 60 else 0.0) for minute in range(0, 48 * 60)}
        my_predbat.rate_export = {minute: 15.0 + (rate if first <= minute < first + 60 else 0.0) for minute in range(0, 48 * 60)}
        my_predbat.octopus_saving_slots = [{"start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat(), "rate": rate, "state": True, "event_type": "TURN_DOWN"}]
        my_predbat.saving_plan_unpriced = set()
        # The plan exports 4 kWh in the second half hour: beats the -2.0 baseline by 2 kWh
        end = start + timedelta(hours=1)
        export_series = _plan_series(my_predbat.now_utc, lambda at: (4.0 / 6) if start + timedelta(minutes=30) <= at < end else 0.0, 60)
        import_series = _plan_series(my_predbat.now_utc, lambda at: 0.0, 60)
        rate_import, rate_export = my_predbat.saving_display_rates(import_series, export_series)
        # Recorded half hour: reward 16 x 0.5 = 8p over 2.5 kWh = 3.2p/kWh; planned: 16 x 2 = 32p over 4 kWh = 8p/kWh
        expected = {first: 3.2, first + 29: 3.2, first + 30: 8.0, first + 59: 8.0}
        for minute, adjusted in expected.items():
            failed |= _check(
                rate_import and abs(rate_import[minute] - (30.0 + adjusted)) < 0.001 and abs(rate_export[minute] - (15.0 + adjusted)) < 0.001,
                "minute {}: expected the session rate replaced by {}p, got {} / {}".format(minute, adjusted, rate_import and rate_import[minute], rate_export and rate_export[minute]),
            )
        failed |= _check(rate_import[first - 1] == 30.0 and rate_import[first + 60] == 30.0, "rates outside the session should be unchanged")
        failed |= _check(my_predbat.rate_import[first] == 46.0, "the planner's own rates should not be changed")

        # A plan that doesn't beat the baseline in the half hour to come: the session adds nothing there
        export_series = _plan_series(my_predbat.now_utc, lambda at: (1.5 / 6) if start + timedelta(minutes=30) <= at < end else 0.0, 60)
        rate_import, rate_export = my_predbat.saving_display_rates(import_series, export_series)
        failed |= _check(abs(rate_import[first + 30] - 30.0) < 0.001 and abs(rate_export[first + 30] - 15.0) < 0.001, "missing the baseline should leave the tariff rate, got {}".format(rate_import[first + 30]))

        # A session the plan was made without (stage 2b): the planner added nothing, so only the reward is added
        my_predbat.saving_plan_unpriced = {start}
        my_predbat.rate_import = {minute: 30.0 for minute in range(0, 48 * 60)}
        my_predbat.rate_export = {minute: 15.0 for minute in range(0, 48 * 60)}
        export_series = _plan_series(my_predbat.now_utc, lambda at: (4.0 / 6) if start + timedelta(minutes=30) <= at < end else 0.0, 60)
        rate_import, rate_export = my_predbat.saving_display_rates(import_series, export_series)
        failed |= _check(abs(rate_import[first + 30] - 38.0) < 0.001, "an unpriced session should show only its reward, got {}".format(rate_import[first + 30]))

        # Switched off: nothing published differently
        switch["on"] = False
        failed |= _check(my_predbat.saving_display_rates(import_series, export_series) == (None, None), "switched off, there should be no display rates")
    finally:
        my_predbat.__dict__.pop("get_arg", None)
        for name, value in saved.items():
            setattr(my_predbat, name, value)
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
    return failed


def _test_saving_plan_late_recompute(my_predbat):
    """
    update_pred() runs the saving session comparison after the late recompute of an ageing plan too (#2090).
    choose_saving_session_plan() only compares freshly optimised plans, and in most cycles the late recompute,
    which comes after plan_once(), is the only fresh plan, so without this the comparison would rarely run.
    """
    failed = False
    if my_predbat is None:
        return failed
    calls = []
    stubbed = ("plan_once", "execute_once", "calculate_plan", "save_plan_if_changed", "_post_run_bookkeeping", "update_saving_session_plan")
    saved = {name: my_predbat.__dict__[name] for name in stubbed if name in my_predbat.__dict__}
    saved_state = {name: getattr(my_predbat, name) for name in ("plan_last_updated", "calculate_plan_every", "plan_valid")}
    try:
        my_predbat.plan_once = lambda scheduled=True, plan_at=None: {"recomputed": False}
        my_predbat.execute_once = lambda refetch_inverter=True: ("Idle", "")
        my_predbat.calculate_plan = lambda recompute=True: calls.append(("calculate_plan", recompute)) or recompute
        my_predbat.save_plan_if_changed = lambda: calls.append(("save",))
        my_predbat._post_run_bookkeeping = lambda *args: None
        my_predbat.update_saving_session_plan = lambda recomputed: calls.append(("saving_plan", recomputed))
        my_predbat.plan_valid = True
        my_predbat.calculate_plan_every = 10

        # A fresh plan: no late recompute, so nothing more for the saving sessions
        my_predbat.plan_last_updated = my_predbat.now_utc
        my_predbat.update_pred(scheduled=True)
        failed |= _check(calls == [], "a fresh plan should not be recomputed late, got {}".format(calls))

        # An ageing plan: recomputed, then the saving session comparison sees it before it is saved
        my_predbat.plan_last_updated = my_predbat.now_utc - timedelta(minutes=10)
        result = my_predbat.update_pred(scheduled=True)
        failed |= _check(calls == [("calculate_plan", True), ("saving_plan", True), ("save",)], "the late recompute should be followed by the saving session comparison, got {}".format(calls))
        failed |= _check(result == {"recomputed": True, "executed": True}, "update_pred should report the late recompute, got {}".format(result))
    finally:
        for name in stubbed:
            if name in saved:
                my_predbat.__dict__[name] = saved[name]
            else:
                my_predbat.__dict__.pop(name, None)
        for name, value in saved_state.items():
            setattr(my_predbat, name, value)
    return failed


def _test_saving_session_under_way(my_predbat):
    """
    value_saving_sessions() part way through a session (#2090): the half hour already over uses the recorded net and the one in
    progress adds what has already been exported, so the reward and plan_assumed_pence cover the whole session, while
    plan_assumed_remaining_pence covers only what the plan still has to do, the part its metric includes.
    """
    failed = False
    if my_predbat is None:
        return failed
    saved = {name: getattr(my_predbat, name) for name in ("now_utc", "saving_session_baselines", "saving_baseline", "import_today", "export_today", "rate_export_max")}
    try:
        # An export tariff, so the plan's rates credit the session on export
        my_predbat.rate_export_max = 15.0
        start_utc = datetime(2026, 12, 8, 17, 0, tzinfo=timezone.utc)
        my_predbat.now_utc = start_utc + timedelta(minutes=40)
        my_predbat.saving_session_baselines = [{"start": start_utc.isoformat(), "end": (start_utc + timedelta(hours=1)).isoformat(), "joined": True, "octopoints_per_kwh": 144, "baseline": [-2.0, -2.0]}]
        net = {"2026-12-08": [None] * SLOTS_PER_DAY}
        net["2026-12-08"][34] = -3.6
        my_predbat.saving_baseline = SavingBaseline({"version": 1, "net": net, "session_days": {}, "axle_events": {}})
        # 1.2 kWh exported in the 10 minutes of the 17:30 half hour already gone, nothing imported
        my_predbat.import_today = {minute: 5.0 for minute in range(0, 120)}
        my_predbat.export_today = {minute: 1.2 * max(0, 10 - minute) / 10 + 20.0 for minute in range(0, 120)}
        # The plan exports 2.4 kWh in the remaining 20 minutes
        series_export = _plan_series(my_predbat.now_utc, lambda at: 0.6 if at < start_utc + timedelta(hours=1) else 0.0, 40)
        series_import = _plan_series(my_predbat.now_utc, lambda at: 0.0, 40)
        values = my_predbat.value_saving_sessions(series_import, series_export)
        failed |= _check(len(values) == 1, "expected one session, got {}".format(values))
        value = values[0] if values else {}
        failed |= _check(value.get("predicted_net") == [-3.6, -3.6], "whole-session net should be [-3.6, -3.6], got {}".format(value.get("predicted_net")))
        failed |= _check(value.get("expected_reward_pence") == int(round(3.2 * 18)), "reward should be on the whole session, got {}".format(value.get("expected_reward_pence")))
        failed |= _check(value.get("plan_assumed_pence") == int(round(7.2 * 18)), "plan_assumed_pence should cover the whole session, got {}".format(value.get("plan_assumed_pence")))
        failed |= _check(value.get("plan_assumed_remaining_pence") == int(round(2.4 * 18)), "plan_assumed_remaining_pence should cover only the 20 minutes to come, got {}".format(value.get("plan_assumed_remaining_pence")))
    finally:
        for name, item in saved.items():
            setattr(my_predbat, name, item)
    return failed


def _test_saving_sessions_configured(my_predbat):
    """
    The baseline is only kept when octopus_saving_session points at an entity (#2090). The default apps.yaml sets
    it to a regular expression, which stays as its literal "re:" text when nothing matches, as it does for a
    household without Octopus: then no history is recorded and no sensor published.
    """
    failed = False
    if my_predbat is None:
        return failed
    had_arg = "octopus_saving_session" in my_predbat.args
    old_arg = my_predbat.args.get("octopus_saving_session")
    saved_store = my_predbat.saving_baseline
    sensor = my_predbat.prefix + ".octopus_event_baseline"
    try:
        my_predbat.args.pop("octopus_saving_session", None)
        failed |= _check(not my_predbat.saving_sessions_configured(), "a missing octopus_saving_session should not count as configured")
        for value, expected in (
            ("", False),
            ("re:(event.octopus_energy([0-9a-z_]+|)_(saving_session_events?|power_down_events))", False),
            ("event.octopus_energy_test_octoplus_power_down_events", True),
            ("binary_sensor.predbat_octopus_test_saving_session", True),
        ):
            my_predbat.args["octopus_saving_session"] = value
            failed |= _check(my_predbat.saving_sessions_configured() == expected, "octopus_saving_session {!r} should be configured={}".format(value, expected))
        # An unmatched pattern: nothing loaded, recorded or published
        my_predbat.args["octopus_saving_session"] = "re:(event.octopus_energy([0-9a-z_]+|)_(saving_session_events?|power_down_events))"
        my_predbat.saving_baseline = None
        my_predbat.ha_interface.dummy_items.pop(sensor, None)
        my_predbat.update_saving_session_baseline()
        failed |= _check(my_predbat.saving_baseline is None, "an unmatched pattern should not load or keep a baseline history")
        failed |= _check(sensor not in my_predbat.ha_interface.dummy_items, "an unmatched pattern should not publish {}".format(sensor))
    finally:
        my_predbat.saving_baseline = saved_store
        if had_arg:
            my_predbat.args["octopus_saving_session"] = old_arg
        else:
            my_predbat.args.pop("octopus_saving_session", None)
    return failed


def _test_saving_next_event(my_predbat):
    """
    The sensor's next_event_expected_reward_pence and next_event_joined describe the next event whether or not it is
    joined (#2090), so a dashboard needn't search the events list, while next_expected_reward_pence stays the next
    joined event's.
    """
    failed = False
    if my_predbat is None:
        return failed
    names = ("saving_baseline", "saving_session_baselines", "saving_plan_unpriced", "saving_plan_comparison", "rate_export_max", "import_kwh_time_best", "export_kwh_time_best")
    saved = {name: getattr(my_predbat, name, None) for name in names}
    saved_args = dict(my_predbat.args)
    try:
        base = my_predbat.now_utc.replace(minute=0, second=0, microsecond=0)
        start_a, start_b = base + timedelta(hours=3), base + timedelta(hours=5)

        def session(start, joined):
            """A Power Down at 80 Octopoints per kWh (10p) with a -1 kWh baseline."""
            return {"start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat(), "joined": joined, "event_type": "TURN_DOWN", "octopoints_per_kwh": 80, "baseline": [-1.0, -1.0]}

        def attributes():
            """The published sensor attributes."""
            item = my_predbat.ha_interface.dummy_items.get(my_predbat.prefix + ".octopus_event_baseline")
            return item if isinstance(item, dict) else {}

        my_predbat.args["octopus_saving_session"] = "event.test_saving_session"
        my_predbat.saving_baseline = SavingBaseline()
        my_predbat.saving_plan_unpriced = set()
        my_predbat.rate_export_max = 15.0
        minutes = int((start_b + timedelta(hours=2) - my_predbat.now_utc).total_seconds() // 60)
        # The plan exports 4 kWh in each half hour of the first event only, so it beats that baseline by 3 kWh a half hour
        # (60p over the hour) and does nothing in the second
        my_predbat.import_kwh_time_best = _plan_series(my_predbat.now_utc, lambda at: 0.0, minutes)
        my_predbat.export_kwh_time_best = _plan_series(my_predbat.now_utc, lambda at: (4.0 / 6) if start_a <= at < start_a + timedelta(hours=1) else 0.0, minutes)

        # An unjoined event first, then a joined one: the next event is the unjoined one
        my_predbat.saving_session_baselines = [session(start_a, False), session(start_b, True)]
        my_predbat.update_saving_session_reward()
        attrs = attributes()
        failed |= _check(attrs.get("next_event_joined") is False, "next event is not joined: {}".format(attrs.get("next_event_joined")))
        failed |= _check(attrs.get("next_event_expected_reward_pence") == 60, "next event's reward should be 60p though unjoined, got {}".format(attrs.get("next_event_expected_reward_pence")))
        failed |= _check(attrs.get("next_expected_reward_pence") == 0, "next joined event's reward should be 0p, got {}".format(attrs.get("next_expected_reward_pence")))
        failed |= _check((attrs.get("events") or [{}])[0].get("expected_reward_pence") == 60, "the unjoined event should carry its reward in events: {}".format(attrs.get("events")))

        # Joining it makes both views agree
        my_predbat.saving_session_baselines = [session(start_a, True), session(start_b, True)]
        my_predbat.update_saving_session_reward()
        attrs = attributes()
        failed |= _check(attrs.get("next_event_joined") is True and attrs.get("next_event_expected_reward_pence") == 60 and attrs.get("next_expected_reward_pence") == 60, "joined next event: {}".format(attrs))

        # Only an unjoined event: nothing joined, but the next event still has its reward
        my_predbat.saving_session_baselines = [session(start_a, False)]
        my_predbat.update_saving_session_reward()
        attrs = attributes()
        failed |= _check(attrs.get("next_expected_reward_pence") is None and attrs.get("next_event_expected_reward_pence") == 60 and attrs.get("next_event_joined") is False, "unjoined only: {}".format(attrs))

        # No events: both unset
        my_predbat.saving_session_baselines = []
        my_predbat.publish_saving_session_baseline()
        attrs = attributes()
        failed |= _check(attrs.get("next_event_expected_reward_pence") is None and attrs.get("next_event_joined") is None, "no events: {}".format(attrs))
    finally:
        for name, value in saved.items():
            setattr(my_predbat, name, value)
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
    return failed


def run_saving_baseline_tests(my_predbat):
    """Run the saving session baseline tests; returns True on failure."""
    print("**** Running Octopus saving session baseline tests ****")
    failed = False
    for test in (_test_bank_holidays, _test_working_day_rule, _test_non_working_day_rule, _test_axle_short_notice, _test_record_from_cumulative, _test_save_load_prune, _test_reward, _test_plan_series, _test_real_data):
        if test():
            print("ERROR: {} failed".format(test.__name__))
            failed = True
    for test in (
        _test_predbat_update,
        _test_saving_plan_choice,
        _test_saving_plan_true_cost,
        _test_saving_plan_end_to_end,
        _test_saving_import_only_end_to_end,
        _test_saving_display_rates,
        _test_saving_plan_late_recompute,
        _test_saving_session_under_way,
        _test_saving_sessions_configured,
        _test_saving_review_fixes,
        _test_saving_review_round2,
        _test_saving_review_round3,
        _test_saving_review_round4,
        _test_saving_review_round5,
        _test_saving_next_event,
    ):
        if test(my_predbat):
            print("ERROR: {} failed".format(test.__name__))
            failed = True
    return failed
