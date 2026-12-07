#!/usr/bin/env python3
"""
Fill in the history behind Predbat's Octopus saving session baseline (#2090).

Predbat works out a saving session's baseline from up to 60 days of its own half-hourly net import
history, but it can only record as much as Home Assistant still holds when it starts, usually 7 to
10 days. After a run of sessions that leaves too few eligible days for a baseline. This tool fills
the gap from the half-hourly meter data you can download from your Octopus account.

It needs only Python 3.8 or later - no Predbat files and no extra packages - so it can be
downloaded and run on its own:

    python3 saving_baseline_backfill.py --import import.csv --export export.csv --store octopus_saving_session_baseline.json

    --import    Octopus import meter CSV (half-hourly consumption, from your Octopus account)
    --export    Octopus export meter CSV (leave out if you have no export meter)
    --store     Predbat's octopus_saving_session_baseline.json, from the cache folder next to apps.yaml
    --sessions  optional text file listing past saving sessions (see below)
    --exclude   optional comma-separated dates (YYYY-MM-DD) to keep out of the baseline, such as
                days with a short-notice Axle event
    --dry-run   report what would change without writing anything

Days and half hours Predbat already recorded are kept; only the missing ones are filled in. The
store is backed up first (.bak-<date-time>), and the baselines it now gives are printed.

Octopus leaves every saving session day out of the baseline, joined or not. Predbat records the
sessions it sees from now on, so past ones need listing with --sessions: a text file with one
session start per line (2026-11-24T17:00:00+00:00), or a copy of the attributes of the Octopus
Energy integration's Octoplus Power Down events sensor (its start: lines are used).

Stop Predbat before running this and start it again afterwards: Predbat keeps the store in memory
and would otherwise save its own copy over the new one.
"""

import argparse
import csv
import json
import os
import re
import shutil
import sys
from datetime import date, datetime, timedelta

KEEP_DAYS = 60
SLOTS_PER_DAY = 48
WORKING_DAYS_WANTED = 10
WORKING_DAYS_MIN = 5
NON_WORKING_DAYS_WANTED = 4
STORE_VERSION = 1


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


def first_monday(year, month):
    """Return the first Monday of a month."""
    first = date(year, month, 1)
    return first + timedelta(days=(7 - first.weekday()) % 7)


def last_monday(year, month):
    """Return the last Monday of a month."""
    last = date(year, 12, 31) if month == 12 else date(year, month + 1, 1) - timedelta(days=1)
    return last - timedelta(days=last.weekday())


def uk_bank_holidays(year):
    """Return the England and Wales bank holidays for a year, including substitute days (as Predbat does)."""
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
    holidays.add(first_monday(year, 5))
    holidays.add(last_monday(year, 5))
    holidays.add(last_monday(year, 8))
    christmas, boxing = date(year, 12, 25), date(year, 12, 26)
    if christmas.weekday() == 5:
        christmas, boxing = date(year, 12, 27), date(year, 12, 28)
    elif christmas.weekday() == 6:
        christmas = date(year, 12, 27)
    elif christmas.weekday() == 4:
        boxing = date(year, 12, 28)
    holidays.add(christmas)
    holidays.add(boxing)
    return holidays


def is_non_working_day(day):
    """True for Saturdays, Sundays and England and Wales bank holidays."""
    return day.weekday() >= 5 or day in uk_bank_holidays(day.year)


def parse_time(text):
    """Parse an ISO 8601 time as written, keeping its UK clock time (Octopus writes the offset)."""
    return datetime.fromisoformat(text.strip().replace("Z", "+00:00"))


def read_meter_csv(path):
    """
    Read an Octopus half-hourly meter CSV into {(date ISO, half-hour index): kWh}.

    The columns are found by name (Consumption and Start), so the file's other columns don't matter.
    The half hour is taken from the Start time as written, which is UK clock time.
    """
    readings = {}
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.reader(handle)
        header = [column.strip().lower() for column in next(reader)]
        try:
            kwh_column = next(index for index, name in enumerate(header) if name.startswith("consumption"))
            start_column = header.index("start")
        except (StopIteration, ValueError):
            raise ValueError("{} doesn't look like an Octopus meter CSV: expected Consumption and Start columns, found {}".format(path, header))
        for row in reader:
            if len(row) <= max(kwh_column, start_column):
                continue
            try:
                kwh = float(row[kwh_column])
                start = parse_time(row[start_column])
            except ValueError:
                continue
            readings[(start.date().isoformat(), start.hour * 2 + start.minute // 30)] = kwh
    return readings


def read_session_starts(path):
    """
    Read past saving session start times from a text file.

    Accepts a copy of the Octopus Energy integration's Power Down events sensor attributes (its
    start: lines) or one ISO time per line. Returns the set of UK clock dates (ISO) with a session.
    """
    days = set()
    pattern = re.compile(r"(?:start:\s*)?'?(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)'?")
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            stripped = line.strip().lstrip("- ")
            if stripped.startswith("end:"):
                continue
            match = pattern.search(stripped)
            if not match:
                continue
            try:
                days.add(parse_time(match.group(1)).date().isoformat())
            except ValueError:
                continue
    return days


def load_store(path):
    """Load Predbat's store, or start an empty one if the file doesn't exist yet."""
    if not os.path.exists(path):
        return {"version": STORE_VERSION, "net": {}, "session_days": {}, "axle_events": {}}
    with open(path, encoding="utf-8") as handle:
        store = json.load(handle)
    if store.get("version") != STORE_VERSION:
        raise ValueError("{} has version {}, this tool understands version {}".format(path, store.get("version"), STORE_VERSION))
    store.setdefault("net", {})
    store.setdefault("session_days", {})
    store.setdefault("axle_events", {})
    return store


def merge_meter_data(store, imports, exports):
    """
    Fill the store's missing half hours with net import (import minus export) from the meter data.

    Half hours Predbat already recorded are kept. Without export data, export is taken as zero.
    Returns (days added, half hours filled, comparison) where comparison lists (recorded, meter)
    for half hours both sources have, to check they agree.
    """
    days_added = set()
    filled = 0
    comparison = []
    for key, imported in imports.items():
        if exports and key not in exports:
            continue
        day, index = key
        net = round(imported - (exports.get(key, 0.0) if exports else 0.0), 4)
        values = store["net"].get(day)
        if values is None:
            values = [None] * SLOTS_PER_DAY
            store["net"][day] = values
            days_added.add(day)
        if values[index] is None:
            values[index] = net
            filled += 1
        else:
            comparison.append((values[index], net))
    return days_added, filled, comparison


def add_excluded_days(store, days):
    """Mark days as session days so the baseline leaves them out; returns the days newly added."""
    added = []
    for day in sorted(days):
        if day not in store["session_days"]:
            store["session_days"][day] = {"announced": True, "joined": False}
            added.append(day)
    return added


def prune(store, today):
    """Drop data older than Predbat's 60-day lookback, as Predbat does."""
    cutoff = (today - timedelta(days=KEEP_DAYS + 1)).isoformat()
    for table in (store["net"], store["session_days"]):
        for key in [key for key in table if key < cutoff]:
            del table[key]
    for key in [key for key, event in store["axle_events"].items() if event.get("date", "") < cutoff]:
        del store["axle_events"][key]


def excluded_days(store):
    """Days not eligible for a baseline: session days and short-notice Axle event days."""
    excluded = set(store["session_days"])
    for event in store["axle_events"].values():
        if event.get("short_notice"):
            excluded.add(event.get("date"))
    return excluded


def baseline_for(store, session_day, first_index, slots):
    """
    Work out a session's baseline as Predbat does (NESO P376): the mean of the 10 most recent eligible
    weekdays (at least 5), or for weekends and bank holidays the mean of the middle two of the 4 most
    recent eligible ones. Returns (baseline per half hour or None, days used).
    """
    indexes = [index for index in range(first_index, first_index + slots) if index < SLOTS_PER_DAY]
    non_working = is_non_working_day(session_day)
    wanted = NON_WORKING_DAYS_WANTED if non_working else WORKING_DAYS_WANTED
    minimum = NON_WORKING_DAYS_WANTED if non_working else WORKING_DAYS_MIN
    excluded = excluded_days(store)
    eligible = []
    for days_back in range(1, KEEP_DAYS + 1):
        day = session_day - timedelta(days=days_back)
        key = day.isoformat()
        if is_non_working_day(day) != non_working or key in excluded:
            continue
        values = store["net"].get(key)
        if not values or any(values[index] is None for index in indexes):
            continue
        eligible.append(key)
        if len(eligible) >= wanted:
            break
    if len(eligible) < minimum or not indexes:
        return None, eligible
    baseline = []
    for index in indexes:
        values = [store["net"][key][index] for key in eligible]
        if non_working:
            values = sorted(values)[1:3]
        baseline.append(round(sum(values) / len(values), 4))
    return baseline, eligible


def next_day(today, non_working):
    """The next day from tomorrow on that is (or isn't) a weekend or bank holiday."""
    day = today + timedelta(days=1)
    while is_non_working_day(day) != non_working:
        day += timedelta(days=1)
    return day


def main(argv=None):
    """Run the backfill from the command line; returns the exit status."""
    parser = argparse.ArgumentParser(description="Fill in Predbat's saving session baseline history from Octopus meter CSVs (#2090).")
    parser.add_argument("--import", dest="import_csv", required=True, help="Octopus import meter CSV")
    parser.add_argument("--export", dest="export_csv", help="Octopus export meter CSV (leave out if you have no export meter)")
    parser.add_argument("--store", required=True, help="Predbat's octopus_saving_session_baseline.json from its cache folder")
    parser.add_argument("--sessions", help="text file of past saving session start times, or the Octopus Power Down events sensor attributes")
    parser.add_argument("--exclude", default="", help="comma-separated extra dates (YYYY-MM-DD) to leave out, such as short-notice Axle days")
    parser.add_argument("--session-time", default="17:00", help="start time (HH:MM) of the session to show example baselines for, default 17:00")
    parser.add_argument("--dry-run", action="store_true", help="report what would change without writing anything")
    args = parser.parse_args(argv)

    try:
        store = load_store(args.store)
        imports = read_meter_csv(args.import_csv)
        exports = read_meter_csv(args.export_csv) if args.export_csv else {}
        session_days = read_session_starts(args.sessions) if args.sessions else set()
        extra = {day.strip() for day in args.exclude.split(",") if day.strip()}
        for day in extra:
            date.fromisoformat(day)
        hour, minute = (int(part) for part in args.session_time.split(":"))
    except (OSError, ValueError) as error:
        print("Error: {}".format(error))
        return 1
    if not imports:
        print("Error: no half-hourly readings found in {}".format(args.import_csv))
        return 1

    today = date.today()
    days_added, filled, comparison = merge_meter_data(store, imports, exports)
    cutoff = (today - timedelta(days=KEEP_DAYS + 1)).isoformat()
    sessions_added = add_excluded_days(store, {day for day in session_days | extra if day >= cutoff})
    prune(store, today)

    first, last = min(key[0] for key in imports), max(key[0] for key in imports)
    print("Meter data: {} half hours, {} to {}{}".format(len(imports), first, last, "" if exports else " (no export file, export taken as zero)"))
    print("Filled in {} half hours, including {} days Predbat hadn't recorded".format(filled, len(days_added)))
    if comparison:
        mean = sum(abs(recorded - meter) for recorded, meter in comparison) / len(comparison)
        print("Where Predbat had already recorded a half hour ({} of them) it was kept; it differs from the meter by {:.3f} kWh on average".format(len(comparison), mean))
        if mean > 0.2:
            print("Warning: that's a large difference - check the import and export files aren't swapped, and that they are for this property")
    print("Session days added: {}".format(", ".join(sessions_added) if sessions_added else "none"))
    print("Store now covers {} days, {} to {}".format(len(store["net"]), min(store["net"]) if store["net"] else "-", max(store["net"]) if store["net"] else "-"))

    first_index = hour * 2 + minute // 30
    for label, non_working in (("Next weekday", False), ("Next weekend day", True)):
        day = next_day(today, non_working)
        baseline, days = baseline_for(store, day, first_index, 2)
        if baseline:
            print("{} ({} {}): baseline {} kWh net import, from {} days {} to {}".format(label, day.isoformat(), args.session_time, baseline, len(days), days[-1], days[0]))
        else:
            print("{} ({} {}): no baseline yet, only {} eligible days".format(label, day.isoformat(), args.session_time, len(days)))

    if args.dry_run:
        print("Dry run: nothing written")
        return 0
    if os.path.exists(args.store):
        backup = "{}.bak-{}".format(args.store, datetime.now().strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(args.store, backup)
        print("Backed up the original to {}".format(backup))
    store["net"] = dict(sorted(store["net"].items(), reverse=True))
    store["session_days"] = dict(sorted(store["session_days"].items()))
    with open(args.store, "w", encoding="utf-8") as handle:
        json.dump(store, handle)
    print("Wrote {} - now start Predbat again".format(args.store))
    return 0


if __name__ == "__main__":
    sys.exit(main())
