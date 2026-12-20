# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
"""
Octopus Saving Session (Power Down / Power Up) baseline tracking (issue #2090).

Octopus pays a session's Octopoints on how far each half hour comes in below the customer's
baseline, the average net import (import minus export) for the same half hour on recent days.
The method is NESO's P376 Demand Flexibility Service baseline (DFS procurement guidance,
Appendix 5), which the Octopus Saving Sessions FAQ summarises:

- Working days (Mon-Fri): mean of the 10 most recent eligible working days within D-60..D-1,
  or all of them when only 5-9 are available; fewer than 5 means no baseline.
- Non-working days (Sat, Sun, bank holidays): the 4 most recent eligible non-working days,
  then the mean of the 2 median values; fewer than 4 means no baseline.
- Days with a DFS event are not eligible. Predbat excludes every announced Octopus session day,
  joined or not, and Axle events first seen on the day they run (Axle's short-notice events are
  DFS events, its day-ahead ones are not).
- Half hours are matched by local (UK) clock time, not UTC, so baselines stay right across the
  BST/GMT changes.
- Each half hour is rewarded separately and a half hour that does not beat the baseline earns 0.

Octopus does not publish the baseline in advance, so Predbat records its own half-hourly net
import history (60 days, about 30 KB) from the import_today/export_today history it already reads.
Validated against two households' meter data and awarded Octopoints on issue #2090.
"""

import bisect
from datetime import date, timedelta

from const import TIME_FORMAT
from utils import str2time, strptime_aware

SAVING_BASELINE_MODULE = "octopus"
SAVING_BASELINE_NAME = "event_baseline"
SAVING_BASELINE_VERSION = 1
SAVING_BASELINE_KEEP_DAYS = 60
SLOTS_PER_DAY = 48
WORKING_DAYS_WANTED = 10
WORKING_DAYS_MIN = 5
NON_WORKING_DAYS_WANTED = 4


def easter_sunday(year):
    """Return Easter Sunday for a year (Gregorian calendar, anonymous computus)."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    leap = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * leap) // 451
    month = (h + leap - 7 * m + 114) // 31
    day = ((h + leap - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _first_monday(year, month):
    """Return the first Monday of a month."""
    first = date(year, month, 1)
    return first + timedelta(days=(7 - first.weekday()) % 7)


def _last_monday(year, month):
    """Return the last Monday of a month."""
    if month == 12:
        last = date(year, 12, 31)
    else:
        last = date(year, month + 1, 1) - timedelta(days=1)
    return last - timedelta(days=last.weekday())


def uk_bank_holidays(year):
    """
    Return the England and Wales bank holidays for a year, including substitute days.

    Calculated rather than listed so it never goes out of date; one-off holidays (such as a
    coronation) are not included.
    """
    holidays = set()
    new_year = date(year, 1, 1)
    if new_year.weekday() == 5:
        new_year += timedelta(days=2)
    elif new_year.weekday() == 6:
        new_year += timedelta(days=1)
    holidays.add(new_year)
    easter = easter_sunday(year)
    holidays.add(easter - timedelta(days=2))
    holidays.add(easter + timedelta(days=1))
    holidays.add(_first_monday(year, 5))
    holidays.add(_last_monday(year, 5))
    holidays.add(_last_monday(year, 8))
    christmas = date(year, 12, 25)
    boxing = date(year, 12, 26)
    if christmas.weekday() == 5:  # Saturday: Monday and Tuesday
        christmas, boxing = date(year, 12, 27), date(year, 12, 28)
    elif christmas.weekday() == 6:  # Sunday: Boxing Day Monday, Christmas substitute Tuesday
        christmas = date(year, 12, 27)
    elif christmas.weekday() == 4:  # Friday: Boxing Day falls on Saturday, substitute Monday
        boxing = date(year, 12, 28)
    holidays.add(christmas)
    holidays.add(boxing)
    return holidays


def is_non_working_day(day):
    """True for Saturdays, Sundays and England and Wales bank holidays."""
    return day.weekday() >= 5 or day in uk_bank_holidays(day.year)


def localize(local_tz, naive):
    """Attach a timezone to a naive datetime, for both pytz and zoneinfo timezones."""
    if hasattr(local_tz, "localize"):
        return local_tz.localize(naive)
    return naive.replace(tzinfo=local_tz)


def slot_index(local_time):
    """Half-hour index (0-47) of a local clock time."""
    return local_time.hour * 2 + local_time.minute // 30


def running_total_at(series, when):
    """
    Return a running total at a time from a plan series ({TIME_FORMAT stamp: running total}).

    The plan records its import and export as running totals from the start of the plan every few
    minutes; the value at a time is the one at the latest stamp at or before it (0 before the first).
    """
    total = 0.0
    best = None
    for stamp, value in (series or {}).items():
        try:
            at = strptime_aware(stamp, TIME_FORMAT)
        except (ValueError, TypeError):
            continue
        if at <= when and (best is None or at > best):
            best = at
            total = value
    return total


def predicted_session_net(import_series, export_series, start_utc, slots, now_utc, import_cumulative=None, export_cumulative=None):
    """
    Return the plan's net import (import minus export, kWh) for each half hour of a session, or None for half hours already over.

    import_series/export_series are the plan's running totals. A half hour in progress adds what has
    already been imported and exported since it started, from the backwards cumulative history
    (import_cumulative/export_cumulative, as for SavingBaseline.record_net_from_cumulative).
    """
    result = []
    for slot in range(slots):
        slot_start = start_utc + timedelta(minutes=30 * slot)
        slot_end = slot_start + timedelta(minutes=30)
        if slot_end <= now_utc:
            result.append(None)
            continue
        from_time = max(slot_start, now_utc)
        imported = running_total_at(import_series, slot_end) - running_total_at(import_series, from_time)
        exported = running_total_at(export_series, slot_end) - running_total_at(export_series, from_time)
        if slot_start < now_utc:
            minutes_in = int((now_utc - slot_start).total_seconds() // 60)
            if import_cumulative:
                imported += max(0.0, import_cumulative.get(0, 0.0) - import_cumulative.get(minutes_in, 0.0))
            if export_cumulative:
                exported += max(0.0, export_cumulative.get(0, 0.0) - export_cumulative.get(minutes_in, 0.0))
        result.append(round(imported - exported, 4))
    return result


def session_credit_pence(import_series, export_series, start_utc, slots, now_utc, rate_pence, import_share=None, export_share=None, step_minutes=5):
    """
    The credit the plan's metric gives a session from now on, in whole pence, when the session is priced into the rates.

    The session rate is added to each import and export minute it is in force for, so the plan credits rate_pence per kWh
    exported and charges it per kWh imported. import_share/export_share(block_start_utc, minutes) give the fraction of a
    block's minutes whose rate still carries the session's (a rate override replaces it); None means all of them. With
    every minute carrying it this is assumed_session_value_pence() of the plan's net import from now on.
    """
    if rate_pence is None:
        return 0
    points = {}
    for name, series in (("import", import_series), ("export", export_series)):
        parsed = []
        for stamp, value in (series or {}).items():
            try:
                parsed.append((strptime_aware(stamp, TIME_FORMAT), value))
            except (ValueError, TypeError):
                continue
        parsed.sort(key=lambda point: point[0])
        points[name] = ([at for at, _ in parsed], [value for _, value in parsed])

    def total_at(name, when):
        """The running total at when: the value at the latest stamp at or before it, as running_total_at()."""
        times, values = points[name]
        index = bisect.bisect_right(times, when)
        return values[index - 1] if index else 0.0

    end = start_utc + timedelta(minutes=30 * slots)
    when = max(start_utc, now_utc)
    imported, exported = total_at("import", when), total_at("export", when)
    credit = 0.0
    while when < end:
        block_end = min(when + timedelta(minutes=step_minutes), end)
        minutes = max(1, int((block_end - when).total_seconds() // 60))
        imported_next, exported_next = total_at("import", block_end), total_at("export", block_end)
        share_import = import_share(when, minutes) if import_share else 1.0
        share_export = export_share(when, minutes) if export_share else 1.0
        credit += rate_pence * ((exported_next - exported) * share_export - (imported_next - imported) * share_import)
        imported, exported, when = imported_next, exported_next, block_end
    return int(round(credit))


def assumed_session_value_pence(actual, rate_pence):
    """
    The value Predbat's plan gives a session today: the session rate added to every import and export minute.

    That credits rate_pence per kWh of net export (export minus import) with no baseline, which is what
    the true reward from expected_reward_pence() corrects.
    """
    if not actual or rate_pence is None:
        return 0
    return int(round(sum(-value for value in actual if value is not None) * rate_pence))


def expected_reward_pence(baseline, actual, rate_pence, turn_up=False):
    """
    Return the reward Octopus would pay for a session, in whole pence.

    baseline and actual are per-half-hour net import (kWh, import minus export). A Power Down
    half hour earns rate_pence per kWh below its baseline, a Power Up (turn_up) half hour per kWh
    above it, and a half hour that does not beat its baseline earns nothing. Octopus pays in whole
    pence (8 Octopoints per penny), rounded to the nearest.
    """
    if not baseline or not actual or rate_pence is None:
        return 0
    total_kwh = 0.0
    for slot_baseline, slot_actual in zip(baseline, actual):
        if slot_baseline is None or slot_actual is None:
            continue
        if turn_up:
            total_kwh += max(0.0, slot_actual - slot_baseline)
        else:
            total_kwh += max(0.0, slot_baseline - slot_actual)
    return int(round(total_kwh * rate_pence))


def axle_short_notice(start, first_seen, local_tz=None):
    """
    Classify an Axle event from when Predbat first saw it: True (short notice), False (day ahead) or None (unknown).

    First seen on the day it runs, before it started, means it was announced at short notice (a DFS
    event). First seen on an earlier day means day ahead. First seen only once it had already started
    (for example past events Predbat finds when it is first installed) says nothing about the notice
    given, so it is unknown and the day is not excluded.
    """
    try:
        start_time = str2time(start)
        seen_time = str2time(first_seen)
    except (ValueError, TypeError):
        return None
    if seen_time >= start_time:
        return None
    if local_tz is not None:
        return seen_time.astimezone(local_tz).date() >= start_time.astimezone(local_tz).date()
    return seen_time.date() >= start_time.date()


class SavingBaseline:
    """
    Predbat's own record of half-hourly net import and DFS event days, and the baseline calculation.

    Stored data (JSON):
      net:          {"YYYY-MM-DD": [48 x net import kWh or None]} by local clock half hour
      session_days: {"YYYY-MM-DD": {"announced": bool, "joined": bool}}
      axle_events:  {start_time: {"date": "YYYY-MM-DD", "first_seen": time, "short_notice": bool or None (unknown)}}
    """

    def __init__(self, data=None):
        """Create from previously saved data, discarding anything not in the expected shape."""
        self.net = {}
        self.session_days = {}
        self.axle_events = {}
        # Days of history last reported in the log (not saved), so the log only changes when the history grows
        self.logged_days = None
        if isinstance(data, dict) and data.get("version") == SAVING_BASELINE_VERSION:
            for day, values in (data.get("net") or {}).items():
                if isinstance(values, list) and len(values) == SLOTS_PER_DAY:
                    self.net[day] = [None if value is None else float(value) for value in values]
            for day, flags in (data.get("session_days") or {}).items():
                if isinstance(flags, dict):
                    self.session_days[day] = {"announced": bool(flags.get("announced", True)), "joined": bool(flags.get("joined", False))}
            for start, event in (data.get("axle_events") or {}).items():
                if isinstance(event, dict) and event.get("date"):
                    first_seen = event.get("first_seen")
                    # Keep the classification made live, with Predbat's time zone, as a reload has no time zone and would
                    # judge the dates in UTC. Only an event first seen after it started is corrected (to unknown) on
                    # load, which repairs records saved before that rule; one saved without a classification gets one.
                    recomputed = axle_short_notice(start, first_seen)
                    saved = event.get("short_notice")
                    short_notice = None if recomputed is None else (saved if isinstance(saved, bool) else recomputed)
                    self.axle_events[start] = {"date": event["date"], "first_seen": first_seen, "short_notice": short_notice}

    def to_dict(self):
        """Return the data to save."""
        return {"version": SAVING_BASELINE_VERSION, "net": self.net, "session_days": self.session_days, "axle_events": self.axle_events}

    def record_net(self, day, index, value):
        """Store one half hour's net import; returns True if it changed."""
        key = day.isoformat()
        values = self.net.setdefault(key, [None] * SLOTS_PER_DAY)
        value = round(value, 4)
        if values[index] != value:
            values[index] = value
            return True
        return False

    def record_net_from_cumulative(self, import_cumulative, export_cumulative, now_utc, local_tz, history_minutes):
        """
        Record every completed half hour covered by Predbat's import/export history.

        import_cumulative/export_cumulative are the backwards cumulative minute data Predbat builds
        for import_today/export_today (value at minute m is the running total at now - m minutes).
        Rewriting the whole history window each run means restarts and missed runs leave no gaps,
        and a new install picks up whatever history Home Assistant already holds. A half hour is
        only recorded where the import history has started (a non-zero running total), so the zero
        padding beyond the start of the history is never mistaken for zero usage. Returns the number
        of half hours that changed.
        """
        if not import_cumulative:
            return 0
        changed = 0
        slot_end = now_utc.replace(second=0, microsecond=0)
        slot_end -= timedelta(minutes=slot_end.minute % 30)
        while True:
            minute_end = int((now_utc - slot_end).total_seconds() // 60)
            minute_start = minute_end + 30
            if minute_start >= history_minutes:
                break
            import_start = import_cumulative.get(minute_start, 0.0)
            if import_start > 0:
                import_kwh = max(0.0, import_cumulative.get(minute_end, 0.0) - import_start)
                export_kwh = 0.0
                if export_cumulative:
                    export_kwh = max(0.0, export_cumulative.get(minute_end, 0.0) - export_cumulative.get(minute_start, 0.0))
                slot_start_local = (slot_end - timedelta(minutes=30)).astimezone(local_tz)
                if self.record_net(slot_start_local.date(), slot_index(slot_start_local), import_kwh - export_kwh):
                    changed += 1
            slot_end -= timedelta(minutes=30)
        return changed

    def record_session_day(self, day, joined=False):
        """Mark a day as having an Octopus session; returns True if anything changed."""
        key = day.isoformat()
        flags = self.session_days.get(key)
        if flags is None:
            self.session_days[key] = {"announced": True, "joined": bool(joined)}
            return True
        if joined and not flags["joined"]:
            flags["joined"] = True
            return True
        return False

    def record_session_events(self, events, local_tz, joined=False):
        """
        Mark the local days of Octopus session events (dicts with a start time); returns True if anything changed.

        Weekend Happy Hours are free electricity, not DFS events, so they do not make a day ineligible.
        """
        changed = False
        for event in events or []:
            start = event.get("start") if isinstance(event, dict) else None
            if not start or event.get("event_type") == "WEEKEND_HAPPY_HOUR":
                continue
            try:
                start_time = str2time(start) if isinstance(start, str) else start
            except (ValueError, TypeError):
                continue
            if self.record_session_day(start_time.astimezone(local_tz).date(), joined=joined):
                changed = True
        return changed

    def record_axle_events(self, events, now_utc, local_tz):
        """
        Record when each Axle event was first seen; returns True if anything changed.

        Axle's short-notice events (announced on the day) are DFS events and make the day ineligible;
        its day-ahead events are not DFS. The Axle API does not say when an event was announced, so
        an event first seen on the day it runs is treated as short notice.
        """
        changed = False
        for event in events or []:
            start = event.get("start_time") if isinstance(event, dict) else None
            if not start or start in self.axle_events:
                continue
            try:
                start_time = str2time(start)
            except (ValueError, TypeError):
                continue
            start_day = start_time.astimezone(local_tz).date()
            self.axle_events[start] = {"date": start_day.isoformat(), "first_seen": now_utc.isoformat(), "short_notice": axle_short_notice(start, now_utc.isoformat(), local_tz)}
            changed = True
        return changed

    def excluded_days(self):
        """Days that are not eligible for a baseline: Octopus session days and short-notice Axle event days."""
        excluded = set(self.session_days.keys())
        for event in self.axle_events.values():
            if event.get("short_notice"):
                excluded.add(event["date"])
        return excluded

    def prune(self, today):
        """Drop data older than the 60-day lookback; returns True if anything was removed."""
        cutoff = (today - timedelta(days=SAVING_BASELINE_KEEP_DAYS + 1)).isoformat()
        removed = False
        for table in (self.net, self.session_days):
            for key in [key for key in table if key < cutoff]:
                del table[key]
                removed = True
        for key in [key for key, event in self.axle_events.items() if event["date"] < cutoff]:
            del self.axle_events[key]
            removed = True
        return removed

    def history_days(self):
        """Number of days with any recorded half hours."""
        return len(self.net)

    def baseline_for(self, start_local, slots):
        """
        Calculate the per-half-hour net import baseline for a session.

        start_local is the session start as a timezone-aware local time and slots the number of
        half hours. Returns (baseline, info): baseline is a list of kWh per half hour, or None when
        there are not enough eligible days; info describes the calculation for logging and sensors.
        """
        session_day = start_local.date()
        indexes = []
        for slot in range(slots):
            slot_start = start_local + timedelta(minutes=30 * slot)
            if slot_start.date() != session_day:
                break
            indexes.append(slot_index(slot_start))
        non_working = is_non_working_day(session_day)
        wanted = NON_WORKING_DAYS_WANTED if non_working else WORKING_DAYS_WANTED
        minimum = NON_WORKING_DAYS_WANTED if non_working else WORKING_DAYS_MIN
        excluded = self.excluded_days()

        eligible = []
        for days_back in range(1, SAVING_BASELINE_KEEP_DAYS + 1):
            day = session_day - timedelta(days=days_back)
            key = day.isoformat()
            if is_non_working_day(day) != non_working or key in excluded:
                continue
            values = self.net.get(key)
            if not values or any(values[index] is None for index in indexes):
                continue
            eligible.append(key)
            if len(eligible) >= wanted:
                break

        info = {"day_type": "non-working" if non_working else "working", "days_used": len(eligible), "days": eligible}
        if len(eligible) < minimum or not indexes:
            return None, info

        baseline = []
        for index in indexes:
            values = [self.net[key][index] for key in eligible]
            if non_working:
                values = sorted(values)[1:3]
            baseline.append(round(sum(values) / len(values), 4))
        return baseline, info
