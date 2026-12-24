# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""
Leaves energy sessions and one-off rate overrides out of the load history (issue #1564).

A household uses more electricity in a free session and less in a Power Down one, which says nothing about its load on
other days. Once a session is over there is often nowhere left to read its times from (a manual rate is dropped as its
slot ends, free sessions as Octopus stops listing them), so each one is recorded when it starts. The record is kept
whether or not load_exclude_sessions is on, so that turning it on covers the sessions already in the history.
"""

import math
from datetime import timedelta, timezone

from const import BATTERY_RATE_GRID_LOAD_ATTEMPTS, BATTERY_RATE_GRID_LOAD_WAIT_MINUTES, TIME_FORMAT
from ha import run_async
from utils import str2time

LOAD_SESSION_KEEP_DAYS = 90  # Longer if Load ML keeps more history than this, as its database holds the load as it was
LOAD_SESSION_MAX_OVERRIDE_MINUTES = 2 * 60  # A longer dated override is taken as a tariff correction, which says nothing about the load
LOAD_SESSION_STORE_MODULE = "predbat"
LOAD_SESSION_STORE_NAME = "load_sessions"


def merge_session_windows(windows):
    """Sort (start, end) windows and join those that touch or overlap."""
    merged = []
    for start, end in sorted(windows):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def parse_session_window(start, end):
    """The (start, end) times of a session in UTC, or None if they are missing, cannot be read or are the wrong way round."""
    try:
        start = str2time(start).astimezone(timezone.utc)
        end = str2time(end).astimezone(timezone.utc)
    except (ValueError, TypeError, AttributeError):
        return None
    return (start, end) if end > start else None


class LoadSessions:
    """Records when sessions and one-off rate overrides ran. A mixin of PredBat, whose sessions, rates and storage it uses."""

    def load_sessions_reset(self):
        """Set the starting state, before anything has been recorded."""
        self.load_exclude_sessions = False
        self.load_session_windows = []  # (start, end) times in UTC, oldest first
        self.load_session_minutes = set()  # Minutes back from now to leave out of the load history, empty while the switch is off
        self.load_session_store_loaded = False
        self.load_session_store_failures = 0  # Reads that gave nothing, and when the first was
        self.load_session_store_first_failure = None
        self.load_session_save_pending = False
        self.load_session_count_logged = 0  # The number of sessions last logged as left out
        self.load_session_overrides_skipped = set()  # Overrides logged as too long to be a session, as (start, end) times in UTC
        self.rate_override_windows = []  # Dated rate overrides as (start, end) in minutes from midnight, refilled as the rates are built

    def update_load_sessions(self, save=True):
        """
        Record the sessions and overrides that have started, and work out which minutes to leave out of the load history.

        Runs once the rates are built and before the load forecast. Nothing is recorded with save off, as the tariff
        comparison fetches that way with another tariff's overrides.
        """
        self.load_session_store_load()
        if save:
            self.record_load_sessions(self.started_load_sessions())
            self.load_session_store_save()
        self.load_session_minutes = self.load_session_minutes_at(self.now_utc) if self.load_exclude_sessions else set()
        if save:
            self.log_load_sessions_left_out()

    def log_load_sessions_left_out(self):
        """Log how many sessions are left out of the load history now in use, when that changes. The record goes back further than the history."""
        oldest = self.now_utc - timedelta(days=self.load_minutes_age)
        count = sum(1 for _, end in self.load_session_windows if end > oldest) if self.load_exclude_sessions else 0
        if count != self.load_session_count_logged:
            self.log("Load sessions: leaving {} session(s) and rate override(s) out of the last {} day(s) of load history".format(count, self.load_minutes_age))
            self.load_session_count_logged = count

    def started_load_sessions(self):
        """
        The sessions and one-off overrides that have started, as (start, end) times in UTC.

        Only the sessions Predbat plans for count, so not a Power Down that was never joined. One yet to start is left
        until it does, as it may be cancelled. Overrides without a date apply every day, so are part of the tariff, and
        one longer than LOAD_SESSION_MAX_OVERRIDE_MINUTES would take too much of the load history with it.
        """
        windows = [parse_session_window(slot.get("start"), slot.get("end")) for slot in self.octopus_free_slots + self.octopus_saving_slots]
        windows += [parse_session_window(session.get("start_time"), session.get("end_time")) for session in self.axle_sessions]

        # The rest are in minutes from midnight. Only today's are used: the offset from midnight to an older one can be an hour out after a clock change
        minute_windows = []
        midnight = self.midnight_utc.astimezone(timezone.utc)
        for start, end in self.rate_override_windows:
            if end <= 0:
                continue
            if end - start <= LOAD_SESSION_MAX_OVERRIDE_MINUTES:
                minute_windows.append((start, end))
            elif start <= self.minutes_now:
                self.log_override_skipped(midnight + timedelta(minutes=start), midnight + timedelta(minutes=end))
        if any(slot.get("state") and not (slot.get("start") and slot.get("end")) for slot in self.octopus_saving_slots):
            # A saving session without times, which load_saving_slot() takes as the current half hour
            start = self.minutes_now // 30 * 30
            minute_windows.append((start, start + 30))
        if self.minutes_now in self.manual_import_rates or self.minutes_now in self.manual_export_rates:
            # Later slots are recorded as they are reached
            start = self.minutes_now // self.plan_interval_minutes * self.plan_interval_minutes
            minute_windows.append((start, start + self.plan_interval_minutes))
        windows += [(midnight + timedelta(minutes=start), midnight + timedelta(minutes=end)) for start, end in minute_windows]
        return [window for window in windows if window and window[0] <= self.now_utc]

    def local_window_str(self, start, end):
        """A (start, end) window in local time, for the log."""
        return "{} to {}".format(start.astimezone(self.local_tz).strftime("%a %d/%m %H:%M"), end.astimezone(self.local_tz).strftime("%a %d/%m %H:%M"))

    def log_override_skipped(self, start, end):
        """Log, once, that a dated rate override is too long to be recorded as a session."""
        if (start, end) not in self.load_session_overrides_skipped:
            self.load_session_overrides_skipped.add((start, end))
            self.log("Load sessions: keeping the load during the rate override from {} in the load history, as it is longer than {} hours".format(self.local_window_str(start, end), LOAD_SESSION_MAX_OVERRIDE_MINUTES // 60))

    def record_load_sessions(self, windows):
        """Add windows to the record and drop those too old to matter."""
        oldest = self.now_utc - timedelta(days=max(LOAD_SESSION_KEEP_DAYS, self.get_arg("load_ml_database_days", LOAD_SESSION_KEEP_DAYS)))
        merged = [window for window in merge_session_windows(self.load_session_windows + windows) if window[1] > oldest]
        if merged != self.load_session_windows:
            for start, end in merged:
                if (start, end) not in self.load_session_windows:
                    self.log("Load sessions: recorded a session or rate override from {}".format(self.local_window_str(start, end)))
            self.load_session_windows = merged
            self.load_session_save_pending = True

    def load_session_minutes_at(self, now_utc):
        """
        The recorded sessions as a set of minutes back from now_utc, on the index the load history uses.

        Index m of the history is the load of the minute that ended m minutes ago, see get_from_incrementing().
        """
        minutes = set()
        for start, end in self.load_session_windows:
            first = max(math.floor((now_utc - end).total_seconds() / 60), 0)
            minutes.update(range(first, math.ceil((now_utc - start).total_seconds() / 60)))
        return minutes

    def load_session_excluded(self, indices):
        """Whether any of these minutes back from now is to be left out. A negative index wraps a day, as get_from_incrementing() reads it."""
        if not self.load_session_minutes:
            return False
        return any((index if index >= 0 else index % (24 * 60)) in self.load_session_minutes for index in indices)

    def load_session_store_load(self):
        """
        Read the saved record and add it to this one. A failed read and an empty store both come back as None, so it is
        read again each cycle until it is found or a save goes through.
        """
        storage = self.components.get_component("storage") if self.components else None
        if not storage or self.load_session_store_loaded:
            return
        data = None
        try:
            data = run_async(storage.load(LOAD_SESSION_STORE_MODULE, LOAD_SESSION_STORE_NAME))
        except Exception as e:
            self.log("Warn: Load sessions: failed to load the record of past sessions: {}".format(e))
        if not isinstance(data, dict):
            self.load_session_store_failures += 1
            self.load_session_store_first_failure = self.load_session_store_first_failure or self.now_utc
            return
        stored = data.get("windows")
        windows = [parse_session_window(*window) for window in (stored if isinstance(stored, list) else []) if isinstance(window, list) and len(window) == 2]
        self.load_session_windows = merge_session_windows(self.load_session_windows + [window for window in windows if window])
        self.load_session_store_loaded = True

    def load_session_store_empty(self):
        """Whether to take the store as empty: several reads some minutes apart gave nothing, as for the battery rate grids."""
        return self.load_session_store_failures >= BATTERY_RATE_GRID_LOAD_ATTEMPTS and self.now_utc - self.load_session_store_first_failure >= timedelta(minutes=BATTERY_RATE_GRID_LOAD_WAIT_MINUTES)

    def load_session_store_save(self):
        """Save the record if it has changed, trying again next cycle if that fails."""
        storage = self.components.get_component("storage") if self.components else None
        if not storage or not self.load_session_save_pending:
            return
        if not self.load_session_store_loaded and not self.load_session_store_empty():
            return  # There may be a record that could not be read, which saving now would lose
        try:
            saved = run_async(storage.save(LOAD_SESSION_STORE_MODULE, LOAD_SESSION_STORE_NAME, {"windows": [[start.strftime(TIME_FORMAT), end.strftime(TIME_FORMAT)] for start, end in self.load_session_windows]}, format="json"))
        except Exception as e:
            self.log("Warn: Load sessions: failed to save the record of past sessions: {}".format(e))
            return
        if saved:
            self.load_session_save_pending = False
            self.load_session_store_loaded = True
        else:
            self.log("Warn: Load sessions: failed to save the record of past sessions")
