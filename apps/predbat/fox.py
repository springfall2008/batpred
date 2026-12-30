# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# Fox API Library
# -----------------------------------------------------------------------------


"""Fox ESS Cloud API integration.

Cloud API client for Fox ESS inverters with scheduler-based charge/discharge
control. Manages work mode scheduling (SelfUse, ForceCharge, ForceDischarge,
Feedin), real-time monitoring, and device settings via the Fox ESS Cloud API.
"""

import asyncio
from datetime import datetime, timedelta, timezone
import os
import yaml
import time
import hashlib
import math
from predbat_metrics import record_api_call
import aiohttp
import json
import argparse
import random
import re
from bindings import SITE_SETTINGS, SUMMED_SETTINGS, slot_value
from component_base import ComponentBase, writes, observe_telemetry
from coordinator import inverter_record
from mock_base import MockBase
from oauth_mixin import OAuthMixin
from utils import dp2, load_apps_yaml

# A decimal kW rating in a Fox deviceType, e.g. the 3.7 in H1-3.7-E-G2-WL or the 10.5 in KH10.5 (see FoxAPI.capacity_watts)
FOX_DEVICE_TYPE_KW_RATING = re.compile(r"(\d+\.\d+)")

# The model ranges a Fox deviceType or productType names, for the discovery record's hybrid value: the AC-coupled
# AC1/AC3 range, and the H1/H3/KH hybrids. A range prefix must not run on into another digit (H10 is not H1) or, for
# KH, a letter; any other model (S1 string inverters, AIO all-in-ones, ...) says nothing
FOX_AC_COUPLED_TYPE_PATTERN = re.compile(r"^AC[13](?!\d)", re.IGNORECASE)
FOX_HYBRID_TYPE_PATTERN = re.compile(r"^(?:H[13](?!\d)|KH(?![A-Z]))", re.IGNORECASE)


# inverter_type values (casefolded) of a Fox inverter configured by hand: the Modbus template's and Fox Cloud's own
FOX_INVERTER_TYPES = ("foxess", "foxcloud")

# Settings Fox binds where an apps.yaml value wins (see bindings.desired_args()): a site's export cap is often lower than the inverter's own
FOX_KEEP_USER_SETTINGS = ("export_limit",)


def fox_model_hybrid(detail):
    """The discovery hybrid value a Fox device detail's deviceType and productType state, or None.

    Each field states False for an AC-coupled range, True for a hybrid range, nothing otherwise. The value is the
    one they agree on; a disagreement, or neither naming a known range, gives None - unknown is always safe.
    """
    verdicts = set()
    for field in ("deviceType", "productType"):
        value = str(detail.get(field) or "").strip()
        if FOX_AC_COUPLED_TYPE_PATTERN.match(value):
            verdicts.add(False)
        elif FOX_HYBRID_TYPE_PATTERN.match(value):
            verdicts.add(True)
    return verdicts.pop() if len(verdicts) == 1 else None


# Define TIME_FORMAT_HA locally to avoid dependency issues
TIME_FORMAT_HA = "%Y-%m-%dT%H:%M:%S%z"


def _sample_time(value):
    """Decode Fox's report time only with an explicit, valid UTC offset, else unknown."""
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) ?[A-Za-z]{0,6} ?([+-])(\d{2}):?(\d{2})", value) if isinstance(value, str) else None
    if match is None:
        return None
    local, sign, hours, minutes = match.groups()
    if int(minutes) >= 60 or int(hours) > 14 or (int(hours) == 14 and int(minutes)):
        return None
    offset = timedelta(hours=int(hours), minutes=int(minutes))
    try:
        return datetime.strptime(local, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone(offset if sign == "+" else -offset))
    except ValueError:
        return None


def _combined_soc(values):
    """Return the rounded mean of the positive soc_* battery values and the names that contributed.

    The one definition of Fox's combined SoC, used by publish_data and by the telemetry observer so
    the two cannot drift. A value counts when float() accepts it and it is above zero, so a boolean
    True counts as 1.0 and an infinite value is accepted, exactly as publish_data always has.
    A value float() rejects with ValueError is skipped. Returns (None, set()) when none contribute.
    """
    parts = {}
    for key, item in values.items():
        if key.lower().startswith("soc_"):
            try:
                value = float(item.get("value", None))
            except ValueError:
                continue
            if value > 0:
                parts[key] = value
    return (round(sum(parts.values()) / len(parts), 0), set(parts)) if parts else (None, set())


BASE_TIME = datetime.strptime("00:00", "%H:%M")
OPTIONS_TIME = [((BASE_TIME + timedelta(seconds=minute * 60)).strftime("%H:%M")) for minute in range(0, 24 * 60, 1)]
OPTIONS_TIME_FULL = [((BASE_TIME + timedelta(seconds=minute * 60)).strftime("%H:%M") + ":00") for minute in range(0, 24 * 60, 1)]

FOX_DOMAIN = "https://www.foxesscloud.com"
FOX_LANG = "en"
TIMEOUT = 60
FOX_RETRIES = 10
# How long after our own scheduler write a disagreeing read is treated as stale rather than as
# the truth. The Fox scheduler read is eventually consistent: confirmed live on an EVO 10-5-H
# (2026-09-10 19:42) that a Feedin write returned success, a read 3s later still returned the
# pre-write schedule, and a read 18s later returned Feedin.
#
# This matters because set_scheduler skips a write whose schedule matches the cache. A stale read
# regressed the cache to the pre-write schedule, so the next write back to that schedule looked
# redundant and was skipped - leaving the inverter in the mode we had meant to leave. For a freeze
# export that means stuck in Feed-in First, not charging, for the rest of the day.
#
# Beyond this window a read wins, so a schedule changed in the Fox app is still picked up.
SCHEDULER_READ_STALE_SECONDS = 60
# A settled read that does not show our last write means the device is not applying writes, and
# the component stays unhealthy until a later write is read back. Seen for 38 hours in December
# 2026, when a third-party VPP held the Fox scheduler of several inverters: every write returned
# errno 0, and every read returned the schedule from before the lock. To catch it within minutes
# rather than at the next hourly settings refresh, the scheduler is read back on the first cycle
# after a write has settled - at most once an hour per device, as the Fox API allows about 1440
# calls a day and Predbat can write several times an hour around a charge window.
SCHEDULER_VERIFY_INTERVAL_SECONDS = 60 * 60

FOX_SETTINGS = ["ExportLimit", "MaxSoc", "GridCode", "WorkMode", "MinSoc", "MinSocOnGrid"]
OPTIONS_WORK_MODE = ["SelfUse", "ForceCharge", "ForceDischarge", "Feedin"]

# Fox errno codes meaning "this device does not support this setting" - permanent, not transient,
# so once seen for a given device/key we stop polling and writing that setting entirely
FOX_SETTINGS_UNSUPPORTED_ERRNO = (42015, 44096)

# Fallback values applied when a setting is found to be unsupported, so the rest of Predbat still
# has something sensible to work with instead of a missing entry. Keys not listed here (ExportLimit,
# MinSocOnGrid) are simply left absent - existing callers already treat a missing setting as the
# safe default (e.g. export_limit falls back to unlimited). WorkMode carries an enumList so it
# still publishes as a select entity: automatic_config wires inverter_mode to a hardcoded
# select.*_setting_workmode entity id, and a plain sensor there would leave it unresolvable (None).
FOX_SETTINGS_DEFAULTS = {
    "workmode": {"value": "SelfUse", "enumList": OPTIONS_WORK_MODE},
    "maxsoc": {"value": 100},
    "gridcode": {"value": None},
    "minsoc": {"value": 10},
}

# Bump this whenever the shape/derivation of device_settings entries changes (e.g. adding
# range/unit/precision to schedule-derived settings) so a persisted cache from before that
# change is detected as stale and forces one settings/scheduler refresh regardless of age,
# instead of being reused as-is - potentially forever, since nothing else would ever correct it.
FOX_SETTINGS_CACHE_VERSION = 3

# Storage cache keys for device data persisted between reboots
FOX_CACHE_KEYS = ["device_list", "device_detail", "battery_charging_time", "device_settings", "device_settings_unavailable", "device_settings_version", "scheduler_state", "device_values", "device_production_month"]

# Maximum age (minutes) of cached data before an API refresh is triggered
FOX_REFRESH_STATIC = 24 * 60  # Device list, detail and battery charge times rarely change
FOX_REFRESH_SETTINGS = 60  # Device settings and scheduler
FOX_REFRESH_PRODUCTION = 15  # Monthly production totals
FOX_REFRESH_REALTIME = 5  # Real time monitoring data, default for fox_poll_seconds

# Bounds for fox_poll_seconds, which sets the real time refresh only. ComponentBase.start() calls
# run() every 60 seconds, so the interval is a whole number of minutes; the 30 minute cap matches
# myenergi_poll_seconds and wallbox_poll_seconds.
FOX_POLL_SECONDS_MIN = 60
FOX_POLL_SECONDS_MAX = 30 * 60

# Fox productType codes that must use the v2/v3 scheduler API. Fox's v1 scheduler
# endpoints return errno 41200 permanently for these (EVO series) even though the
# devices fully support the scheduler — verified against EVO 10-5-H units (productType
# "812"); KH-series and others (which work on v1) are deliberately excluded. Detection is
# by productType, not by v1 failure: errno 41200 doubles as a transient rate-limit code, so
# keying off a v1 failure would wrongly reroute a healthy device after a single blip.
# Extend this set as new EVO product types are confirmed.
FOX_V2_SCHEDULER_PRODUCT_TYPES = {"812"}

# Dummy attribute table for testing
fox_attribute_table = {"mode": {}}


def fox_poll_minutes(poll_seconds):
    """Convert fox_poll_seconds to the real time refresh age in whole minutes, rounded to the nearest minute and clamped."""
    try:
        seconds = float(poll_seconds)
    except (TypeError, ValueError, OverflowError):
        return FOX_REFRESH_REALTIME
    if math.isnan(seconds):
        return FOX_REFRESH_REALTIME
    seconds = min(FOX_POLL_SECONDS_MAX, max(FOX_POLL_SECONDS_MIN, seconds))
    return int(round(seconds / 60.0))


def schedules_are_equal(time_now, schedule1, schedule2):
    """
    Docstring for schedules_are_equal

    :param time_now: Datetime object
    :param schedule1: Schedule to compare
    :param schedule2: Schedule to compare
    """
    schedule1 = sort_schedule_by_start_time(schedule1)
    schedule2 = sort_schedule_by_start_time(schedule2)

    same = True
    if len(schedule1) != len(schedule2):
        same = False
    else:
        for i in range(0, len(schedule2)):
            for key in schedule2[i]:
                if schedule2[i][key] != schedule1[i].get(key, None):
                    same = False
                    break
            if not same:
                break
    return same


def schedule_windows_equal(schedule1, schedule2):
    """
    Whether two schedules run the same work modes over the same windows

    Used to judge whether a write was applied, so it ignores the per-group values Fox can report
    back differently from what was written: a ForceCharge group written with minSocOnGrid 100 has
    been read back as 10 with the window and mode intact.
    """

    def windows(schedule):
        return [(group.get("startHour"), group.get("startMinute"), group.get("endHour"), group.get("endMinute"), group.get("workMode")) for group in sort_schedule_by_start_time(schedule)]

    return windows(schedule1) == windows(schedule2)


def print_schedule_diff(label1, schedule1, label2, schedule2):  # pragma: no cover
    """
    Print a per-group, per-key diff between two schedules for debugging a reported mismatch.

    Sorts/strips both schedules the same way schedules_are_equal does, then - unlike
    schedules_are_equal, which stops at the first mismatched key - compares the union of keys
    across every group so a difference caused by a field one side simply doesn't have (e.g.
    exportLimit only appearing in a read-back) is reported clearly instead of read as a generic
    "not equal".
    """
    sorted1 = sort_schedule_by_start_time(schedule1)
    sorted2 = sort_schedule_by_start_time(schedule2)

    if len(sorted1) != len(sorted2):
        print(f"Group count differs: {label1}={len(sorted1)} groups, {label2}={len(sorted2)} groups")

    for i in range(max(len(sorted1), len(sorted2))):
        entry1 = sorted1[i] if i < len(sorted1) else None
        entry2 = sorted2[i] if i < len(sorted2) else None
        if entry1 is None:
            print(f"  [{i}] only in {label2}: {entry2}")
            continue
        if entry2 is None:
            print(f"  [{i}] only in {label1}: {entry1}")
            continue
        diff_keys = [key for key in sorted(set(entry1) | set(entry2)) if entry1.get(key, None) != entry2.get(key, None)]
        if diff_keys:
            print(f"  [{i}] start={entry1.get('startHour')}:{entry1.get('startMinute', 0):02d} mismatched keys: {diff_keys}")
            for key in diff_keys:
                print(f"      {key}: {label1}={entry1.get(key, '<missing>')}  {label2}={entry2.get(key, '<missing>')}")


def end_minute_inclusive_to_exclusive(end_hour, end_minute):
    """
    Adjust end minute that is inclusive to exclusive (add 1 minute).
    Handles overflow to next hour and special case at end of day.

    Args:
        end_hour: Hour value (0-23)
        end_minute: Minute value (0-59)

    Returns:
        Tuple of (adjusted_end_hour, adjusted_end_minute)
    """
    if end_minute != 0:
        end_minute += 1
        if end_minute == 60:
            if end_hour == 23:
                end_minute = 59
            else:
                end_minute = 0
                end_hour += 1
    return end_hour, end_minute


def end_minute_exclusive_to_inclusive(end_hour, end_minute):
    """
    Convert exclusive end time to inclusive format (subtract 1 minute).
    Handles underflow to previous hour and special case at start of day.

    Args:
        end_hour: Hour value (0-23)
        end_minute: Minute value (0-59)

    Returns:
        Tuple of (adjusted_end_hour, adjusted_end_minute)
    """
    if end_minute == 0:
        end_hour -= 1
        end_minute = 59
        if end_hour < 0:
            end_hour = 23
            end_minute = 59
    elif end_minute != 59:
        end_minute -= 1
    return end_hour, end_minute


def minutes_to_schedule_time(start_hour, start_minute):
    start_minutes = start_hour * 60 + start_minute
    return start_minutes


def schedule_strip_disabled(schedule):
    new_schedule = []
    for entry in schedule:
        if entry.get("enable", 0) == 1:
            new_schedule.append(entry)
    return new_schedule


def sort_schedule_by_start_time(schedule):
    schedule = schedule_strip_disabled(schedule)
    schedule = sorted(schedule, key=lambda x: (minutes_to_schedule_time(x["startHour"], x["startMinute"])))
    return schedule


def pad_schedule(schedule, target_count, reserve, fdPwr_max):
    """Pad schedule to target_count with disabled SelfUse zero-time entries."""
    disabled_entry = {"enable": 0, "startHour": 0, "startMinute": 0, "endHour": 0, "endMinute": 0, "workMode": "SelfUse", "fdSoc": reserve, "maxSoc": 100, "fdPwr": fdPwr_max, "minSocOnGrid": reserve}
    while target_count > 0 and len(schedule) < target_count:
        schedule.append(disabled_entry.copy())
    return schedule


def validate_schedule(new_schedule, reserve, fdPwr_max, target_count=0, baseline_work_mode="SelfUse"):
    """
    Fill a schedule out to cover the whole day around Predbat's charge/export windows

    baseline_work_mode is the mode the filled-in periods run in - Self Use normally, or Feedin for
    a freeze export (see apply_battery_schedule). The scheduler is always left enabled and always
    covers 00:00-23:59, so these filler slots are what the inverter actually runs whenever no
    Predbat window is active, and the device's own work-mode setting never gets a look in.

    The padding slots stay Self Use: they are disabled placeholders that only exist to match the
    device's slot count, so their mode is inert.
    """
    # Sort schedule by start time, closest to midnight first
    new_schedule = sort_schedule_by_start_time(new_schedule)
    if not new_schedule:
        # No schedule entries so disable
        result = [{"enable": 1, "startHour": 0, "startMinute": 0, "endHour": 23, "endMinute": 59, "workMode": baseline_work_mode, "fdSoc": reserve, "maxSoc": 100, "fdPwr": fdPwr_max, "minSocOnGrid": reserve}]
        return pad_schedule(result, target_count, reserve, fdPwr_max)

    # Process all schedule entries
    result_schedule = []

    # Adjust end times to be inclusive for all entries
    for entry in new_schedule:
        end_hour = entry["endHour"]
        end_minute = entry["endMinute"]
        end_hour, end_minute = end_minute_exclusive_to_inclusive(end_hour, end_minute)
        entry["endHour"] = end_hour
        entry["endMinute"] = end_minute

    # Add demand mode before first entry if needed
    first_entry = new_schedule[0]
    if first_entry["startHour"] != 0 or first_entry["startMinute"] != 0:
        demand_end_hour, demand_end_minute = end_minute_exclusive_to_inclusive(first_entry["startHour"], first_entry["startMinute"])
        result_schedule.append({"enable": 1, "startHour": 0, "startMinute": 0, "endHour": demand_end_hour, "endMinute": demand_end_minute, "workMode": baseline_work_mode, "fdSoc": reserve, "maxSoc": 100, "fdPwr": fdPwr_max, "minSocOnGrid": reserve})

    # Add schedule entries and fill gaps between them
    for i, entry in enumerate(new_schedule):
        result_schedule.append(entry)

        # Check if there's a gap between this entry and the next
        if i < len(new_schedule) - 1:
            next_entry = new_schedule[i + 1]
            current_end_hour = entry["endHour"]
            current_end_minute = entry["endMinute"]
            next_start_hour = next_entry["startHour"]
            next_start_minute = next_entry["startMinute"]

            # Calculate gap start time (one minute after current entry ends)
            gap_start_hour = current_end_hour
            gap_start_minute = current_end_minute
            if gap_start_minute == 59:
                gap_start_hour += 1
                gap_start_minute = 0
            else:
                gap_start_minute += 1

            # Check if there's actually a gap
            gap_start_minutes = gap_start_hour * 60 + gap_start_minute
            next_start_minutes = next_start_hour * 60 + next_start_minute

            if gap_start_minutes < next_start_minutes:
                # Fill the gap with SelfUse
                gap_end_hour, gap_end_minute = end_minute_exclusive_to_inclusive(next_start_hour, next_start_minute)
                result_schedule.append(
                    {
                        "enable": 1,
                        "startHour": gap_start_hour,
                        "startMinute": gap_start_minute,
                        "endHour": gap_end_hour,
                        "endMinute": gap_end_minute,
                        "workMode": baseline_work_mode,
                        "fdSoc": reserve,
                        "maxSoc": 100,
                        "fdPwr": fdPwr_max,
                        "minSocOnGrid": reserve,
                    }
                )

    # Add demand mode after last entry if needed
    last_entry = new_schedule[-1]
    if last_entry["endHour"] != 23 or last_entry["endMinute"] != 59:
        demand_start_hour = last_entry["endHour"]
        demand_start_minute = last_entry["endMinute"]
        if demand_start_minute == 59:
            demand_start_hour += 1
            demand_start_minute = 0
        else:
            demand_start_minute += 1
        result_schedule.append({"enable": 1, "startHour": demand_start_hour, "startMinute": demand_start_minute, "endHour": 23, "endMinute": 59, "workMode": baseline_work_mode, "fdSoc": reserve, "maxSoc": 100, "fdPwr": fdPwr_max, "minSocOnGrid": reserve})

    # Pad to target_count with disabled SelfUse entries if the device originally had more slots
    return pad_schedule(result_schedule, target_count, reserve, fdPwr_max)


# The behaviour a driven Fox Cloud inverter has, as the discovery record's capabilities - the seven
# coordinator.CAPABILITY_KEYS, with the values INVERTER_DEF["FoxCloud"] (config.py) holds. A literal,
# never read back from the row: the record has to rebuild the row on its own, and reading the row here
# would make that test prove nothing.
FOX_CAPABILITIES = {
    "support_charge_freeze": True,
    "support_discharge_freeze": True,
    "support_feedin_first": True,
    "can_span_midnight": False,
    "charge_discharge_with_rate": False,
    "charge_control_immediate": False,
    "target_soc_used_for_discharge": True,
}

# Group fields that the v3 scheduler API nests inside 'extraParam'
V3_EXTRA_PARAM_KEYS = ["minSocOnGrid", "fdSoc", "fdPwr", "maxSoc", "importLimit", "exportLimit", "pvLimit", "reactivePower"]

# Schedule group field -> FOX device-setting name, for exportLimit/importLimit/pvLimit values
# that a schedule read observes but Predbat's own schedule writes never populate. Carried
# forward on a v3 write (see get_schedule_extra_param) using the max seen across all groups
# (see update_settings_from_schedule) so writing a new schedule does not implicitly clear them.
SCHEDULE_DERIVED_LIMITS = [("exportLimit", "ExportLimit"), ("importLimit", "ImportLimit"), ("pvLimit", "PvLimit")]

# All schedule group fields derived into device_settings on a read, each with the aggregate used
# to combine per-slot values into a single device-level setting. Includes SCHEDULE_DERIVED_LIMITS
# plus maxSoc (max) and minSocOnGrid (min), which are read-only derivations - not carried on
# write since Predbat's schedule groups already set those per-slot from the live plan.
SCHEDULE_DERIVED_SETTINGS = [(group_key, setting_key, max) for group_key, setting_key in SCHEDULE_DERIVED_LIMITS] + [("maxSoc", "MaxSoc", max), ("minSocOnGrid", "MinSocOnGrid", min)]


def groups_to_v3(groups, extra_extra_param=None):
    """
    Convert flat v1 scheduler groups into the nested shape used by the v3 API

    Only enabled groups are carried (v1 uses fixed slots with enable flags while v3
    takes just the active periods) and SOC/power fields move inside 'extraParam',
    matching the request shape the foxesscloud reference library sends.

    extra_extra_param merges additional extraParam fields (exportLimit/importLimit/pvLimit)
    into every group, since Predbat's own schedule groups never populate them and omitting
    them from the write risks Fox resetting them to a default. It must not contain maxSoc or
    minSocOnGrid, which already come from the live plan per-group via V3_EXTRA_PARAM_KEYS.
    """
    v3_groups = []
    for group in groups:
        if not group.get("enable", 1):
            continue
        v3_group = {key: value for key, value in group.items() if key not in V3_EXTRA_PARAM_KEYS and key != "enable"}
        extra_param = {key: group[key] for key in V3_EXTRA_PARAM_KEYS if key in group}
        if extra_extra_param:
            extra_param.update(extra_extra_param)
        if extra_param:
            v3_group["extraParam"] = extra_param
        v3_groups.append(v3_group)
    return v3_groups


class FoxAPI(ComponentBase, OAuthMixin):
    """Fox API client."""

    def initialize(self, key, automatic, automatic_ignore_pv=False, inverter_sn=None, auth_method=None, token_expires_at=None, token_hash=None, poll_seconds=FOX_REFRESH_REALTIME * 60):
        """Initialise the Fox API component"""
        self.key = key
        self.automatic = automatic
        self.automatic_ignore_pv = automatic_ignore_pv
        # One warning when automatic configuration has no coordinator to opt in to
        self.automatic_unavailable_warned = False
        # The options last sent to the coordinator, None until Fox has opted in
        self.automatic_options = None
        # check_automatic_config() lines already logged in this process
        self.automatic_check_logged = set()
        # Maximum age of the real time data before it is re-fetched; settings, production and
        # static data keep their own fixed refresh intervals
        self.realtime_refresh_minutes = fox_poll_minutes(poll_seconds)
        self.failures_total = 0
        self.device_list = []
        self.device_detail = {}
        self.device_power_generation = {}
        self.available_variables = {}
        self.device_values = {}
        self.device_settings = {}
        # {deviceSN: [key_lower, ...]} of settings the device has reported as unsupported (errno
        # 42015/44096), so they are never polled or written to again
        self.device_settings_unavailable = {}
        # Version of the persisted device_settings cache actually on disk; 0 (never matches
        # FOX_SETTINGS_CACHE_VERSION) until load_cached_data() loads a real value, so a fresh
        # install/first-ever poll is treated the same as a stale cache - both force one refresh
        self.device_settings_version = 0
        # Set within request_get_func for the duration of a single request_get() call, so callers
        # can tell an "unsupported" failure (permanent) apart from a transient one
        self.last_unsupported = False
        self.device_production_month = {}
        self.device_production_year = {}
        self.device_battery_charging_time = {}
        self.device_scheduler = {}
        # Our own last scheduler write per device, and when it happened, so an eventually
        # consistent read can be told apart from a real change - see SCHEDULER_READ_STALE_SECONDS
        self.scheduler_written_groups = {}
        self.scheduler_write_time = {}
        # {deviceSN: time.time() first seen} while a settled read does not show our last write, and
        # when each device's scheduler was last read back for that check - see SCHEDULER_VERIFY_INTERVAL_SECONDS
        self.scheduler_unapplied = {}
        self.scheduler_verify_read_time = {}
        self.local_schedule = {}
        self.fdpwr_max = {}
        self.fdsoc_min = {}
        self.maxsoc_min = {}
        self.device_scheduler_count = {}
        # Age (datetime of last update) of each cached data category, used to drive age-based refresh
        self.data_age = {}
        # Rate limiting tracking
        self.requests_today = 0
        self.rate_limit_errors_today = 0
        self.start_time_today = None
        self.last_midnight_utc = None

        # Initialise OAuth support
        self._init_oauth(auth_method, key, token_expires_at, "fox_ess")
        self.token_hash = token_hash or ""

        # Convert inverter_sn to list
        if inverter_sn is None:
            self.inverter_sn_filter = []
        elif isinstance(inverter_sn, str):
            self.inverter_sn_filter = [inverter_sn]
        else:
            self.inverter_sn_filter = inverter_sn

    def should_allow_retry(self):
        """
        Calculate if retries should be allowed based on current API usage rate.
        Returns True if rate is <= 60/hour, False otherwise.
        Uses 30-minute minimum floor to prevent false positives during cold start.
        """
        if not self.start_time_today:
            return True

        elapsed_seconds = max((datetime.now(timezone.utc) - self.start_time_today).total_seconds(), 1800)
        hourly_rate = (self.requests_today * 3600) / elapsed_seconds
        return hourly_rate <= 60

    async def run(self, seconds, first):
        """
        Main run loop
        """
        # Initialise start time on first run
        if first:
            self.start_time_today = datetime.now(timezone.utc)
            self.last_midnight_utc = self.midnight_utc

        # Check for midnight boundary crossing and reset daily counters
        current_midnight = self.midnight_utc
        if self.last_midnight_utc is not None and self.last_midnight_utc != current_midnight:
            # Midnight has passed - reset daily counters
            self.log(f"Fox: Midnight reset - requests_today: {self.requests_today}, " f"rate_limit_errors_today: {self.rate_limit_errors_today}")
            self.requests_today = 0
            self.rate_limit_errors_today = 0
            self.start_time_today = datetime.now(timezone.utc)
            self.last_midnight_utc = current_midnight

        # Log API usage statistics
        if self.start_time_today:
            elapsed_seconds = max((datetime.now(timezone.utc) - self.start_time_today).total_seconds(), 1800)
            elapsed_minutes = elapsed_seconds / 60
            hourly_rate = (self.requests_today * 3600) / elapsed_seconds
            retry_allowed = self.should_allow_retry()
            self.log(f"Fox: API usage: {self.requests_today} requests over {elapsed_minutes:.1f} minutes " f"({hourly_rate:.1f}/hour), retry_allowed={retry_allowed}")

        # On first start, restore cached device data from storage so that a quick reboot can
        # avoid re-polling the Fox cloud API for settings/production/realtime data that is still fresh
        if first:
            await self.load_cached_data()

        # Device list rarely changes - refresh based on the age of the cached data
        if first or self._needs_refresh("device_list", FOX_REFRESH_STATIC):
            prev_sns = {d.get("deviceSN") for d in self.device_list}
            devices = await self.get_device_list()
            self.log("Fox API: Found {} devices".format(len(self.device_list)))
            # Only persist and reset the 24h refresh timer when the poll actually succeeded; on a
            # transient API failure we keep any cached list and retry on the next cycle
            if devices:
                await self._save_cache("device_list", self.device_list)
                # If the set of device serial numbers changed, drop all per-device caches so
                # every category is re-fetched for the new device immediately
                new_sns = {d.get("deviceSN") for d in self.device_list}
                if new_sns != prev_sns:
                    for key in FOX_CACHE_KEYS:
                        if key != "device_list":
                            self.data_age.pop(key, None)

        if not self.device_list:
            self.log("Error: FoxAPI: No devices found, unable to start API")
            return False

        # Device detail and battery charging times rarely change - refresh based on age
        if self._needs_refresh("device_detail", FOX_REFRESH_STATIC):
            detail_updated = False
            battery_updated = False
            for device in self.device_list:
                sn = device.get("deviceSN", None)
                if sn:
                    # get_device_detail returns None on failure, the data (always non-empty) on success
                    if await self.get_device_detail(sn) is not None:
                        detail_updated = True
                    # get_battery_charging_time returns {} on failure or for a non-battery device
                    if await self.get_battery_charging_time(sn) is not None:
                        battery_updated = True
            # Persist each cache once after polling all devices, only when a poll succeeded
            if detail_updated:
                await self._save_cache("device_detail", self.device_detail)
            if battery_updated:
                await self._save_cache("battery_charging_time", self.device_battery_charging_time)

        # Seed device values from history only on a cold start where we have nothing cached
        if first and not self.device_values:
            for device in self.device_list:
                sn = device.get("deviceSN", None)
                if sn:
                    await self.get_device_history(sn)

        # Device settings and scheduler - refresh based on age. Also force a refresh, regardless
        # of age, when the persisted cache predates FOX_SETTINGS_CACHE_VERSION - a one-time
        # self-heal after a code update changes how settings are derived/shaped (e.g. adding
        # range/unit/precision), so a customer isn't stuck reusing a stale-shaped cached value
        # for up to FOX_REFRESH_SETTINGS. Once refreshed, the version is saved and this stops
        # firing - restarts do not otherwise force a refresh, to avoid hammering the API.
        stale_cache_version = self.device_settings_version != FOX_SETTINGS_CACHE_VERSION
        settings_refresh = stale_cache_version or self._needs_refresh("device_settings", FOX_REFRESH_SETTINGS)
        if settings_refresh:
            settings_updated = False
            scheduler_updated = False
            for device in self.device_list:
                sn = device.get("deviceSN", None)
                if sn:
                    # Both return {} on failure or for a non-battery device, the data on success
                    if await self.get_device_settings(sn) is not None:
                        settings_updated = True
                    if await self.get_scheduler(sn) is not None:
                        scheduler_updated = True
            if settings_updated or scheduler_updated:
                # update_settings_from_schedule() (called from get_scheduler()) mutates
                # device_settings too, so this must save on scheduler_updated as well - not
                # just settings_updated - or a schedule-derived upgrade is lost on restart
                await self._save_cache("device_settings", self.device_settings)
            if stale_cache_version and scheduler_updated:
                # Only get_scheduler() -> update_settings_from_schedule() can actually produce
                # the upgraded (range/unit/precision) shape this version tracks, so the version
                # must not be marked current on settings_updated alone
                self.device_settings_version = FOX_SETTINGS_CACHE_VERSION
                await self._save_cache("device_settings_version", FOX_SETTINGS_CACHE_VERSION)
            if self.device_settings_unavailable:
                await self._save_cache("device_settings_unavailable", self.device_settings_unavailable)
            if scheduler_updated:
                await self._save_cache("scheduler_state", self._scheduler_state())
        else:
            # Between settings refreshes, read the scheduler back once a write has settled, so a
            # device that is not applying writes is caught within minutes rather than an hour
            await self.verify_scheduler_writes()

        # Recompute the local schedule (cheap, no API calls) on first start or after a refresh
        if first or settings_refresh:
            for device in self.device_list:
                sn = device.get("deviceSN", None)
                if sn:
                    await self.get_schedule_settings_ha(sn)
                    await self.compute_schedule(sn)

        # Total production metrics - refresh based on age
        production_refresh = self._needs_refresh("device_production_month", FOX_REFRESH_PRODUCTION)
        if production_refresh:
            production_updated = False
            for device in self.device_list:
                sn = device.get("deviceSN", None)
                if sn:
                    # get_device_production_month returns None on failure
                    if await self.get_device_production_month(sn) is not None:
                        production_updated = True
            if production_updated:
                await self._save_cache("device_production_month", self.device_production_month)

        # Real time monitoring data - refresh based on age
        realtime_refresh = self._needs_refresh("device_values", self.realtime_refresh_minutes)
        if realtime_refresh:
            realtime_updated = False
            for device in self.device_list:
                sn = device.get("deviceSN", None)
                if sn:
                    # get_real_time_data returns None on failure
                    if await self.get_real_time_data(sn) is not None:
                        realtime_updated = True
            if realtime_updated:
                await self._save_cache("device_values", self.device_values)

        # Publish to HA whenever we have refreshed data (or on first start to populate entities)
        if first or settings_refresh or production_refresh or realtime_refresh:
            await self.publish_data()

        # Automatic configuration on first run: opt in to the discovery coordinator BEFORE the first report, as
        # GivTCP's run() does, so the coordinator configures the inverters from that report rather than a cycle later.
        # It raises nothing: with no device to drive it warns and stays opted in.
        if first and self.automatic:
            await self.automatic_config()
        elif self.automatic and self.automatic_options is not None:
            # Opted in already: whether PV-only devices count follows the devices this cycle read
            self._sync_automatic_options()

        # Unconditional, once per cycle and outside any one-shot gate, so a transient failure is
        # retried rather than lost - see ComponentBase.refresh_discovery(), which owns the
        # compare/guard loop, and never raises. Placed after the device poll and publish_data()
        # above so it describes what this cycle actually read.
        self.refresh_discovery()

        return True

    async def verify_scheduler_writes(self):
        """
        Read back the scheduler of each device with a settled write not yet read back, at most once an hour per device

        get_scheduler() -> apply_scheduler_read() then judges the write; see SCHEDULER_VERIFY_INTERVAL_SECONDS.
        """
        now = time.time()
        for deviceSN in list(self.scheduler_written_groups):
            if now - self.scheduler_write_time.get(deviceSN, now) < SCHEDULER_READ_STALE_SECONDS:
                continue
            if now - self.scheduler_verify_read_time.get(deviceSN, 0) < SCHEDULER_VERIFY_INTERVAL_SECONDS:
                continue
            self.scheduler_verify_read_time[deviceSN] = now
            await self.get_scheduler(deviceSN)

    def _data_age_minutes(self, key):
        """
        Return the age in minutes of the in-memory data for a cache key, or None if unknown.
        """
        timestamp = self.data_age.get(key, None)
        if timestamp is None:
            return None
        return (datetime.now(timezone.utc) - timestamp).total_seconds() / 60.0

    def _needs_refresh(self, key, max_age_minutes):
        """
        Return True if the data for a cache key is missing or older than max_age_minutes.
        """
        age = self._data_age_minutes(key)
        return age is None or age >= max_age_minutes

    def _scheduler_state(self):
        """
        Bundle the scheduler-derived state into a single object for caching.
        """
        return {
            "scheduler": self.device_scheduler,
            "fdpwr_max": self.fdpwr_max,
            "fdsoc_min": self.fdsoc_min,
            "maxsoc_min": self.maxsoc_min,
            "count": self.device_scheduler_count,
        }

    async def _save_cache(self, key, data):
        """
        Save data to storage under the fox module and record its update time in memory.
        """
        now = datetime.now(timezone.utc)
        self.data_age[key] = now
        if self.storage:
            # Expire after a day so stale data doesn't linger in the cache forever
            await self.storage.save("fox", key, data, format="json", expiry=now + timedelta(days=1))

    async def _load_cache(self, key):
        """
        Load cached data for a key from storage, recording its age. Returns None if absent.
        """
        if not self.storage:
            return None
        data = await self.storage.load("fox", key)
        if data is None:
            return None
        age = await self.storage.age("fox", key)
        if age is None:
            return None
        self.data_age[key] = datetime.now(timezone.utc) - timedelta(minutes=age)
        return data

    async def load_cached_data(self):
        """
        Restore cached device data from storage on startup.

        Loads each category of device data that was previously saved, recording its age so the
        age-based refresh logic can decide whether a fresh API poll is needed. This avoids
        re-polling the Fox cloud API after a quick reboot when the data is still fresh.
        """
        if not self.storage:
            return

        device_list = await self._load_cache("device_list")
        if device_list is not None:
            self.device_list = device_list
            self.update_success_timestamp()

        device_detail = await self._load_cache("device_detail")
        if device_detail is not None:
            self.device_detail = device_detail

        battery_charging_time = await self._load_cache("battery_charging_time")
        if battery_charging_time is not None:
            self.device_battery_charging_time = battery_charging_time

        device_settings = await self._load_cache("device_settings")
        if device_settings is not None:
            self.device_settings = device_settings

        device_settings_unavailable = await self._load_cache("device_settings_unavailable")
        if device_settings_unavailable is not None:
            self.device_settings_unavailable = device_settings_unavailable

        device_settings_version = await self._load_cache("device_settings_version")
        if device_settings_version is not None:
            self.device_settings_version = device_settings_version

        scheduler_state = await self._load_cache("scheduler_state")
        if isinstance(scheduler_state, dict):
            self.device_scheduler = scheduler_state.get("scheduler", {})
            self.fdpwr_max = scheduler_state.get("fdpwr_max", {})
            self.fdsoc_min = scheduler_state.get("fdsoc_min", {})
            self.maxsoc_min = scheduler_state.get("maxsoc_min", {})
            self.device_scheduler_count = scheduler_state.get("count", {})

        device_values = await self._load_cache("device_values")
        if device_values is not None:
            self.device_values = device_values

        device_production_month = await self._load_cache("device_production_month")
        if device_production_month is not None:
            self.device_production_month = device_production_month

        self.log("Fox: Restored cached data from storage for keys {}".format(sorted(self.data_age.keys())))

    async def get_available_variables(self):
        """
        Get available variables for the device

        {
            'todayYield': {'unit': 'kW', 'Grid-tied inverter': True, 'name': 'Today’s power generation', 'Energy-storage inverter': True},
            'pvPower': {'unit': 'kW', 'Grid-tied inverter': True, 'name': 'PVPower', 'Energy-storage inverter': True},
            'pv1Volt': {'unit': 'V', 'Grid-tied inverter': True, 'name': 'PV1Volt', 'Energy-storage inverter': True},
            'pv1Current': {'unit': 'A', 'Grid-tied inverter': True, 'name': 'PV1Current', 'Energy-storage inverter': True},
            'pv1Power': {'unit': 'kW', 'Grid-tied inverter': True, 'name': 'PV1Power', 'Energy-storage inverter': True},
            'pv2Volt': {'unit': 'V', 'Grid-tied inverter': True, 'name': 'PV2Volt', 'Energy-storage inverter': True},
            'pv2Current': {'unit': 'A', 'Grid-tied inverter': True, 'name': 'PV2Current', 'Energy-storage inverter': True},
            'pv2Power': {'unit': 'kW', 'name': 'PV2Power'},
            ..
            'epsPower': {'unit': 'kW', 'Grid-tied inverter': False, 'name': 'EPSPower', 'Energy-storage inverter': True},
            'epsCurrentR': {'unit': 'A', 'Grid-tied inverter': False, 'name': 'EPS-RCurrent', 'Energy-storage inverter': True},
            'epsVoltR': {'unit': 'V', 'Grid-tied inverter': False, 'name': 'EPS-RVolt', 'Energy-storage inverter': True},
            'epsPowerR': {'unit': 'kW', 'Grid-tied inverter': False, 'name': 'EPS-RPower', 'Energy-storage inverter': True},
            'epsCurrentS': {'unit': 'A', 'Grid-tied inverter': False, 'name': 'EPS-SCurrent', 'Energy-storage inverter': True},
            'epsVoltS': {'unit': 'V', 'Grid-tied inverter': False, 'name': 'EPS-SVolt', 'Energy-storage inverter': True},
            'epsPowerS': {'unit': 'kW', 'Grid-tied inverter': False, 'name': 'EPS-SPower', 'Energy-storage inverter': True},
            'epsCurrentT': {'unit': 'A', 'Grid-tied inverter': False, 'name': 'EPS-TCurrent', 'Energy-storage inverter': True},
            'epsVoltT': {'unit': 'V', 'Grid-tied inverter': False, 'name': 'EPS-TVolt', 'Energy-storage inverter': True},
            'epsPowerT': {'unit': 'kW', 'Grid-tied inverter': False, 'name': 'EPS-TPower', 'Energy-storage inverter': True},
            'RCurrent': {'unit': 'A', 'Grid-tied inverter': True, 'name': 'RCurrent', 'Energy-storage inverter': True},
            'RVolt': {'unit': 'V', 'Grid-tied inverter': True, 'name': 'RVolt', 'Energy-storage inverter': True},
            'RFreq': {'unit': 'Hz', 'Grid-tied inverter': True, 'name': 'RFreq', 'Energy-storage inverter': True},
            'RPower': {'unit': 'kW', 'Grid-tied inverter': True, 'name': 'RPower', 'Energy-storage inverter': True},
            'SCurrent': {'unit': 'A', 'Grid-tied inverter': True, 'name': 'SCurrent', 'Energy-storage inverter': True},
            'SVolt': {'unit': 'V', 'Grid-tied inverter': True, 'name': 'SVolt', 'Energy-storage inverter': True},
            'SFreq': {'unit': 'Hz', 'Grid-tied inverter': True, 'name': 'SFreq', 'Energy-storage inverter': True},
            'SPower': {'unit': 'kW', 'Grid-tied inverter': True, 'name': 'SPower', 'Energy-storage inverter': True},
            'TCurrent': {'unit': 'A', 'Grid-tied inverter': True, 'name': 'TCurrent', 'Energy-storage inverter': True},
            'TVolt': {'unit': 'V', 'Grid-tied inverter': True, 'name': 'TVolt', 'Energy-storage inverter': True},
            'TFreq': {'unit': 'Hz', 'Grid-tied inverter': True, 'name': 'TFreq', 'Energy-storage inverter': True},
            'TPower': {'unit': 'kW', 'Grid-tied inverter': True, 'name': 'TPower', 'Energy-storage inverter': True},
            'ambientTemperation': {'unit': '℃', 'Grid-tied inverter': True, 'name': 'AmbientTemperature', 'Energy-storage inverter': True},
            'boostTemperation': {'unit': '℃', 'Grid-tied inverter': True, 'name': 'BoostTemperature', 'Energy-storage inverter': True},
            'invTemperation': {'unit': '℃', 'Grid-tied inverter': True, 'name': 'InvTemperation', 'Energy-storage inverter': True},
            'chargeTemperature': {'unit': '℃', 'Grid-tied inverter': True, 'name': 'ChargeTemperature', 'Energy-storage inverter': True},
            'batTemperature': {'unit': '℃', 'Grid-tied inverter': False, 'name': 'batTemperature', 'Energy-storage inverter': True},
            'dspTemperature': {'unit': '℃', 'Grid-tied inverter': True, 'name': 'DSPTemperature', 'Energy-storage inverter': True},
            'loadsPower': {'unit': 'kW', 'Grid-tied inverter': True, 'name': 'Load Power', 'Energy-storage inverter': True},
            'loadsPowerR': {'unit': 'kW', 'Grid-tied inverter': True, 'name': 'LoadsRPower', 'Energy-storage inverter': True},
            'loadsPowerS': {'unit': 'kW', 'Grid-tied inverter': True, 'name': 'LoadsSPower', 'Energy-storage inverter': True},
            'loadsPowerT': {'unit': 'kW', 'Grid-tied inverter': True, 'name': 'LoadsTPower', 'Energy-storage inverter': True},
            'generationPower': {'unit': 'kW', 'Grid-tied inverter': True, 'name': 'Output Power', 'Energy-storage inverter': True},
            'feedinPower': {'unit': 'kW', 'Grid-tied inverter': True, 'name': 'Feed-in Power', 'Energy-storage inverter': True},
            'gridConsumptionPower': {'unit': 'kW', 'Grid-tied inverter': True, 'name': 'GridConsumption Power', 'Energy-storage inverter': True},
            'invBatVolt': {'unit': 'V', 'Grid-tied inverter': True, 'name': 'InvBatVolt', 'Energy-storage inverter': True},
            'invBatCurrent': {'note': 'Positive Discharge, Negative Charge', 'unit': 'A', 'Grid-tied inverter': False, 'name': 'InvBatCurrent', 'Energy-storage inverter': True},
            'invBatPower': {'note': 'Positive Discharge, Negative Charge', 'unit': 'kW', 'Grid-tied inverter': False, 'name': 'invBatPower', 'Energy-storage inverter': True},
            'batChargePower': {'unit': 'kW', 'Grid-tied inverter': False, 'name': 'Charge Power', 'Energy-storage inverter': True},
            'batDischargePower': {'unit': 'kW', 'Grid-tied inverter': False, 'name': 'Discharge Power', 'Energy-storage inverter': True},
            'batVolt': {'unit': 'V', 'Grid-tied inverter': False, 'name': 'BatVolt', 'Energy-storage inverter': True},
            'batCurrent': {'unit': 'A', 'Grid-tied inverter': False, 'name': 'BatCurrent', 'Energy-storage inverter': True},
            'meterPower': {'unit': 'kW', 'Grid-tied inverter': True, 'name': 'MeterPower', 'Energy-storage inverter': True},
            'meterPower2': {'unit': 'kW', 'Grid-tied inverter': True, 'name': 'Meter2Power', 'Energy-storage inverter': True},
            'meterPowerR': {'unit': 'kW', 'Grid-tied inverter': True, 'name': 'MeterRPower', 'Energy-storage inverter': True},
            'meterPowerS': {'unit': 'kW', 'Grid-tied inverter': True, 'name': 'MeterSPower', 'Energy-storage inverter': True},
            'meterPowerT': {'unit': 'kW', 'Grid-tied inverter': True, 'name': 'MeterTPower', 'Energy-storage inverter': True},
            'SoC': {'unit': '%', 'Grid-tied inverter': False, 'name': 'SoC', 'Energy-storage inverter': True},
            'ReactivePower': {'unit': 'kVar', 'Grid-tied inverter': True, 'name': 'ReactivePower', 'Energy-storage inverter': True},
            'PowerFactor': {'Grid-tied inverter': True, 'name': 'PowerFactor', 'Energy-storage inverter': True},
            'generation': {'unit': 'kWh', 'Grid-tied inverter': True, 'name': 'Cumulative power generation', 'Energy-storage inverter': True},
            'ResidualEnergy': {'unit': '0.01kWh', 'Grid-tied inverter': False, 'name': 'Battery Residual Energy', 'Energy-storage inverter': True},
            'runningState': {'Grid-tied inverter': True, 'name': 'Running State', 'Energy-storage inverter': True, 'enum': {'165': 'fault', '166': 'permanent-fault', '167': 'standby', '168': 'upgrading', '169': 'fct', '170': 'illegal', '160': 'self-test', '161': 'waiting', '162': 'checking', '163': 'on-grid', '164': 'off-grid'}},
            'batStatus': {'Grid-tied inverter': False, 'name': 'Battery Status', 'Energy-storage inverter': True},
            'batStatusV2': {'Grid-tied inverter': False, 'name': 'Battery Status Name', 'Energy-storage inverter': True},
            'currentFault': {'Grid-tied inverter': True, 'name': 'The current error code is reported', 'Energy-storage inverter': True},
            'currentFaultCount': {'Grid-tied inverter': True, 'name': 'The number of errors', 'Energy-storage inverter': True},
            'energyThroughput': {'unit': 'Wh', 'Grid-tied inverter': False, 'name': 'Battery throughput', 'Energy-storage inverter': True},
            'SOH': {'unit': '%', 'Grid-tied inverter': False, 'name': 'SOH', 'Energy-storage inverter': True},
            'gridConsumption': {'unit': 'kWh', 'Grid-tied inverter': True, 'name': 'Total grid electricity consumption', 'Energy-storage inverter': True},
            'loads': {'unit': 'kWh', 'Grid-tied inverter': True, 'name': 'Load power consumption', 'Energy-storage inverter': True},
            'feedin': {'unit': 'kWh', 'Grid-tied inverter': True, 'name': 'The total energy of the feeder', 'Energy-storage inverter': True},
            'chargeEnergyToTal': {'unit': 'kWh', 'Grid-tied inverter': False, 'name': 'Total charge energy', 'Energy-storage inverter': True},
            'dischargeEnergyToTal': {'unit': 'kWh', 'Grid-tied inverter': False, 'name': 'Total discharge energy', 'Energy-storage inverter': True}

        """
        GET_AVAILABLE_VARIABLES = "/op/v0/device/variable/get"
        result = await self.request_get(GET_AVAILABLE_VARIABLES)
        available_data = {}
        if result is not None and isinstance(result, list):
            for variable_item in result:
                for variable_id in variable_item:
                    variable = variable_item.get(variable_id, {})
                    name = variable.get("name", {})
                    name = name.get(FOX_LANG, "")
                    variable["name"] = name
                    available_data[variable_id] = variable
            self.available_variables = available_data

    async def get_real_time_data(self, deviceSN):
        """
        Get real-time data
        [
            {'datas':
                [
                    {'unit': 'kW', 'name': 'PVPower', 'variable': 'pvPower', 'value': 1.8559999999999999},
                    {'unit': 'V', 'name': 'PV1Volt', 'variable': 'pv1Volt', 'value': 372.8},
                    {'unit': 'A', 'name': 'PV1Current', 'variable': 'pv1Current', 'value': 3.0},
                    {'unit': 'kW', 'name': 'PV1Power', 'variable': 'pv1Power', 'value': 1.128},
                    {'unit': 'V', 'name': 'PV2Volt', 'variable': 'pv2Volt', 'value': 236.4},
                    {'unit': 'A', 'name': 'PV2Current', 'variable': 'pv2Current', 'value': 3.0},
                    {'unit': 'kW', 'name': 'PV2Power', 'variable': 'pv2Power', 'value': 0.728},
                    {'unit': 'V', 'name': 'PV3Volt', 'variable': 'pv3Volt', 'value': 3.4},
                    {'unit': 'A', 'name': 'PV3Current', 'variable': 'pv3Current', 'value': 0.0},
                    {'unit': 'kW', 'name': 'PV3Power', 'variable': 'pv3Power', 'value': 0.0},
                    {'unit': 'V', 'name': 'PV4Volt', 'variable': 'pv4Volt', 'value': 0.0},
                    {'unit': 'A', 'name': 'PV4Current', 'variable': 'pv4Current', 'value': 0.0},
                    {'unit': 'kW', 'name': 'PV4Power', 'variable': 'pv4Power', 'value': 0.0},
                    {'unit': 'kW', 'name': 'EPSPower', 'variable': 'epsPower', 'value': 0.0},
                    {'unit': 'A', 'name': 'EPS-RCurrent', 'variable': 'epsCurrentR', 'value': 1.0},
                    {'unit': 'V', 'name': 'EPS-RVolt', 'variable': 'epsVoltR', 'value': 246.4},
                    {'unit': 'kW', 'name': 'EPS-RPower', 'variable': 'epsPowerR', 'value': 0.0},
                    {'unit': 'A', 'name': 'RCurrent', 'variable': 'RCurrent', 'value': 32.3},
                    {'unit': 'V', 'name': 'RVolt', 'variable': 'RVolt', 'value': 247.4},
                    {'unit': 'Hz', 'name': 'RFreq', 'variable': 'RFreq', 'value': 49.97},
                    {'unit': 'kW', 'name': 'RPower', 'variable': 'RPower', 'value': 7.993},
                    {'unit': '℃', 'name': 'AmbientTemperature', 'variable': 'ambientTemperation', 'value': 33.5},
                    {'unit': '℃', 'name': 'InvTemperation', 'variable': 'invTemperation', 'value': 29.7},
                    {'unit': '℃', 'name': 'batTemperature', 'variable': 'batTemperature', 'value': 33.6},
                    {'unit': 'kW', 'name': 'Load Power', 'variable': 'loadsPower', 'value': 17.046},
                    {'unit': 'kW', 'name': 'Output Power', 'variable': 'generationPower', 'value': 7.993},
                    {'unit': 'kW', 'name': 'Feed-in Power', 'variable': 'feedinPower', 'value': 0.0},
                    {'unit': 'kW', 'name': 'GridConsumption Power', 'variable': 'gridConsumptionPower', 'value': 9.053},
                    {'unit': 'V', 'name': 'InvBatVolt', 'variable': 'invBatVolt', 'value': 400.6},
                    {'unit': 'A', 'name': 'InvBatCurrent', 'variable': 'invBatCurrent', 'value': 16.4},
                    {'unit': 'kW', 'name': 'invBatPower', 'variable': 'invBatPower', 'value': 6.604},
                    {'unit': 'kW', 'name': 'Charge Power', 'variable': 'batChargePower', 'value': 0.0},
                    {'unit': 'kW', 'name': 'Discharge Power', 'variable': 'batDischargePower', 'value': 6.604},
                    {'unit': 'V', 'name': 'BatVolt', 'variable': 'batVolt', 'value': 399.1},
                    {'unit': 'A', 'name': 'BatCurrent', 'variable': 'batCurrent', 'value': 3.9},
                    {'unit': 'kW', 'name': 'MeterPower', 'variable': 'meterPower', 'value': 9.053},
                    {'unit': 'kW', 'name': 'Meter2Power', 'variable': 'meterPower2', 'value': 0.0},
                    {'unit': '%', 'name': 'SoC', 'variable': 'SoC', 'value': 26.0},
                    {'unit': 'kWh', 'name': 'Cumulative power generation', 'variable': 'generation', 'value': 6133.3},
                    {'unit': '0.01kWh', 'name': 'Battery Residual Energy', 'variable': 'ResidualEnergy', 'value': 10.34},
                    {'name': 'Running State', 'variable': 'runningState', 'value': '163'},
                    {'name': 'Battery Status', 'variable': 'batStatus', 'value': '1'},
                    {'name': 'Battery Status Name', 'variable': 'batStatusV2', 'value': 'Charge'},
                    {'name': 'The current error code is reported', 'variable': 'currentFault', 'value': ''},
                    {'name': 'The number of errors', 'variable': 'currentFaultCount', 'value': '0'},
                    {'unit': 'kWh', 'name': 'Battery throughput', 'variable': 'energyThroughput', 'value': 2255.872},
                    {'unit': '%', 'name': 'SOH', 'variable': 'SOH', 'value': 99.0},
                    {'unit': 'kWh', 'name': 'Total grid electricity consumption', 'variable': 'gridConsumption', 'value': 1712.7},
                    {'unit': 'kWh', 'name': 'Load power consumption', 'variable': 'loads', 'value': 4012.8},
                    {'unit': 'kWh', 'name': 'The total energy of the feeder', 'variable': 'feedin', 'value': 3730.6},
                    {'unit': 'kWh', 'name': 'Total charge energy', 'variable': 'chargeEnergyToTal', 'value': 1061.0},
                    {'unit': 'kWh', 'name': 'Total discharge energy', 'variable': 'dischargeEnergyToTal', 'value': 1532.6},
                    {'unit': "kWh", "name": "Photovoltaic power generation","variable": "PVEnergyTotal","value": 10291.7}
                ],
                'time': '2025-09-14 18:43:09 BST+0100', 'deviceSN': '60KE8020479C034'}
        ]
        """
        GET_REAL_TIME_DATA = "/op/v1/device/real/query"
        query = {"lang": FOX_LANG, "sns": [deviceSN]}
        result = await self.request_get(GET_REAL_TIME_DATA, post=True, datain=query)
        if result is not None and isinstance(result, list):
            for item in result:
                if "datas" in item:
                    timestamp = item.get("time", "")
                    datas = item["datas"]
                    updated = set()
                    for data_item in datas:
                        unit = data_item.get("unit", "")
                        name = data_item.get("name", "")
                        variable = data_item.get("variable", "")
                        value = data_item.get("value", None)
                        if unit == "℃":
                            unit = "°C"
                        if name and (value is not None):
                            if deviceSN not in self.device_values:
                                self.device_values[deviceSN] = {}
                            self.device_values[deviceSN][variable] = {"timestamp": timestamp, "value": value, "unit": unit, "name": name}
                            updated.add(variable)
                    if updated and len(result) == 1 and item.get("deviceSN", deviceSN) == deviceSN:
                        observe_telemetry(self, lambda: self._observe_real_time(deviceSN, timestamp, updated))
        return result

    def _observe_real_time(self, deviceSN, timestamp, updated):
        """Report the device values accepted from one real-time response."""
        values = {key: entry.get("value") for key, entry in self.device_values[deviceSN].items()}
        soc, inputs = _combined_soc(self.device_values[deviceSN])
        if inputs:
            # The same aggregate publish_data publishes. Never renew an input held from a previous response.
            updated = {key for key in updated if key.lower() != "soc"}
            values = {key: value for key, value in values.items() if key.lower() != "soc"}
            values["SoC"] = soc
            if inputs <= updated:
                updated.add("SoC")
        self.report_telemetry(deviceSN, values, source="real_time", sample_time=_sample_time(timestamp), updated_fields=updated)

    async def get_device_history(self, deviceSN):
        """
        Get device history
        """
        GET_DEVICE_HISTORY = "/op/v0/device/history/query"
        timestamp = round(time.time() * 1000)
        query = {"sn": deviceSN, "begin": timestamp - 1000 * 60 * 60 * 1, "end": timestamp}
        result = await self.request_get(GET_DEVICE_HISTORY, post=True, datain=query)
        if result is not None and isinstance(result, list):
            for item in result:
                if "datas" in item:
                    datas = item["datas"]
                    for data_item in datas:
                        unit = data_item.get("unit", "")
                        name = data_item.get("name", "")
                        variable = data_item.get("variable", "")
                        history = data_item.get("data", [])
                        point = history[-1] if history else {}
                        timestamp = point.get("time", "")
                        value = point.get("value", None)
                        if unit == "℃":
                            unit = "°C"
                        if timestamp and variable and value is not None:
                            if deviceSN not in self.device_values:
                                self.device_values[deviceSN] = {}
                            self.device_values[deviceSN][variable] = {"timestamp": timestamp, "value": value, "unit": unit, "name": name}

    async def get_device_detail(self, deviceSN):
        """
        Get device information

        {
            'deviceType': 'KH8',
            'masterVersion': '1.34',
            'afciVersion': '',
            'hasPV': True,
            'deviceSN':
            '1234567890ABCDE',
            'slaveVersion': '1.01',
            'capacity': 8,
            'hasBattery': True,
            'function': {'scheduler': True},

            'hardwareVersion': '--',
            'managerVersion': '1.28',
            'stationName': 'My Home',
            'moduleSN': '12348020479C034',
            'batteryList':
                [{'batterySN': 'YYYYY', 'model': 'EP11', 'type': 'bcu', 'version': '1.005'},
                 {'batterySN': 'YYYYY', 'model': 'EP11', 'type': 'bmu', 'version': '1.05', 'capacity': 10360},
                 {'batterySN': 'YYYYY', 'model': 'EP11', 'type': 'ivu', 'version': '0.00'}],
            'productType': 'KH',
            'stationID': '23123-213123-231329',
            'status': 1
        }
        """
        GET_DEVICE_INFO = f"/op/v0/device/detail"
        query = {"sn": deviceSN}
        result = await self.request_get(GET_DEVICE_INFO, post=False, datain=query)
        if result is not None:
            self.device_detail[deviceSN] = result
            self.log("Fox: Device detail {}".format(result))
        return result

    @staticmethod
    def capacity_watts(detail):
        """
        Return the device's rated capacity in watts, correcting for Fox reporting the
        device/detail 'capacity' field as a truncated integer on fractional-kW models: a
        10.5kW KH10.5 reports capacity=10, and a 3.7kW H1-3.7-E-G2-WL reports capacity=3
        (GH#5938). When the raw capacity is a whole number of kW and deviceType carries a
        decimal kW rating with that whole part, use the rating from deviceType.
        """
        capacity = detail.get("capacity", 0) * 1000.0
        if capacity and capacity % 1000 == 0:
            for rating in FOX_DEVICE_TYPE_KW_RATING.findall(str(detail.get("deviceType", ""))):
                rating_kw = float(rating)
                if int(rating_kw) * 1000 == capacity:
                    capacity = float(round(rating_kw * 1000.0))
                    break
        return capacity

    @staticmethod
    def battery_capacity_wh(detail):
        """
        Return the device's battery capacity in Wh from its device/detail batteryList.

        Normally the sum of every entry's capacity. Some devices (GH#4919, an AIO ESS with one
        10.24 kWh pack) report the same pack as several bmu entries that all carry the same
        batterySN and each claim the whole pack, so the plain sum is a multiple of the truth.
        When a batterySN repeats among the entries carrying a capacity, Fox's own
        batteryDesignCapacity (kWh) is used if it is a positive number, otherwise each serial
        is counted once. Lists without a repeated serial are summed exactly as before.
        """
        battery_list = detail.get("batteryList", []) or []
        total = 0
        deduplicated = 0
        seen_serials = set()
        repeated = False
        for battery in battery_list:
            capacity = battery.get("capacity", 0)
            total += capacity
            serial = battery.get("batterySN")
            if serial and "capacity" in battery:
                if serial in seen_serials:
                    repeated = True
                    continue
                seen_serials.add(serial)
            deduplicated += capacity
        if not repeated:
            return total
        design_capacity = detail.get("batteryDesignCapacity")
        if not isinstance(design_capacity, bool):
            try:
                design_capacity = float(design_capacity)
            except (TypeError, ValueError):
                design_capacity = 0
            if design_capacity > 0:
                return design_capacity * 1000.0
        return deduplicated

    async def get_device_settings(self, deviceSN, checkBattery=True):
        """
        Get device settings

        Returns non-None once every key has been settled (read successfully or marked
        unavailable), even if none of them are actually supported by this device - otherwise a
        device where every setting is unsupported would never persist a cache age, and the
        scheduler poll sharing the same refresh gate would run every cycle instead of hourly.
        """
        # Check if device has battery
        if checkBattery and not self.device_detail.get(deviceSN, {}).get("hasBattery", False):
            # These controls don't exist for non-battery devices
            return {}
        settled = True
        for key in FOX_SETTINGS:
            if await self.get_device_setting(deviceSN, key) is None and not self.is_setting_unavailable(deviceSN, key):
                settled = False
        if not settled:
            return None
        else:
            return self.device_settings.get(deviceSN, {})

    def is_setting_unavailable(self, deviceSN, key):
        """
        Return True if this device has already reported the setting as unsupported.
        """
        return key.lower() in self.device_settings_unavailable.get(deviceSN, [])

    def mark_setting_unavailable(self, deviceSN, key):
        """
        Record that a Fox device does not support a setting (errno 42015/44096) so it is never
        polled or written to again, applying a safe fallback value where one is defined.
        """
        key_lower = key.lower()
        unavailable = self.device_settings_unavailable.setdefault(deviceSN, [])
        if key_lower not in unavailable:
            unavailable.append(key_lower)
        self.log(f"Info: Fox: Setting {key} is not supported by device {deviceSN}, will not read or write it again")
        if key_lower in FOX_SETTINGS_DEFAULTS:
            self.device_settings.setdefault(deviceSN, {})[key] = dict(FOX_SETTINGS_DEFAULTS[key_lower])

    async def get_device_setting(self, deviceSN, key):
        """
        Get device setting
        {'enumList': ['PeakShaving', 'Feedin', 'SelfUse'], 'unit': '', 'precision': 1.0, 'value': 'SelfUse'}
        """
        if self.is_setting_unavailable(deviceSN, key):
            return self.device_settings.get(deviceSN, {}).get(key, None)

        GET_DEVICE_SETTING = "/op/v0/device/setting/get"
        result = await self.request_get(GET_DEVICE_SETTING, datain={"sn": deviceSN, "key": key}, post=True)
        if result is not None:
            if deviceSN not in self.device_settings:
                self.device_settings[deviceSN] = {}
            self.device_settings[deviceSN][key] = result
            return result
        elif self.last_unsupported:
            self.mark_setting_unavailable(deviceSN, key)
        else:
            self.log(f"Fox: Warn: Failed to get device setting for {deviceSN} key {key}")
        return None

    @writes
    async def set_device_setting(self, deviceSN, key, value):
        """
        Set device setting
        """
        if self.is_setting_unavailable(deviceSN, key):
            self.log(f"Info: Fox: Ignoring write to unsupported setting {key} for device {deviceSN}")
            return True

        SET_DEVICE_SETTING = "/op/v0/device/setting/set"
        result = await self.request_get(SET_DEVICE_SETTING, datain={"sn": deviceSN, "key": key, "value": value, "lang": FOX_LANG}, post=True)
        if result is None:
            if self.last_unsupported:
                self.mark_setting_unavailable(deviceSN, key)
                return True
            if self.device_settings.get(deviceSN, {}).get(key, None) is None:
                # Failed to write setting after failure to read, assume it doesn't exist
                self.log(f"Fox: Warn: Failed to set device setting for {deviceSN} key {key} value {value}, assuming not supported")
                return True
            return False
        return True

    @writes
    async def set_battery_charging_time(self, deviceSN, setting):
        """
        Set battery charging time
        """
        SET_BATTERY_CHARGING_TIME = "/op/v0/device/battery/forceChargeTime/set"
        datain = {"sn": deviceSN}
        datain.update(setting)
        result = await self.request_get(SET_BATTERY_CHARGING_TIME, datain=datain, post=True)
        if result is None:
            return False
        return True

    async def get_battery_charging_time(self, deviceSN):
        """
        {
            'enable2': True,
            'endTime1': {'hour': 23, 'minute': 59},
            'enable1': True,
            'endTime2': {'hour': 5, 'minute': 30},
            'startTime2': {'hour': 0, 'minute': 0},
            'startTime1': {'hour': 23, 'minute': 30}
        }

        """
        GET_BATTERY_CHARGING_TIME = "/op/v0/device/battery/forceChargeTime/get"
        # Check if we have a battery
        if not self.device_detail.get(deviceSN, {}).get("hasBattery", False):
            # These controls don't exist for non-battery devices
            return {}
        result = await self.request_get(GET_BATTERY_CHARGING_TIME, datain={"sn": deviceSN}, post=False)
        if result is not None:
            self.device_battery_charging_time[deviceSN] = result
            return result
        return None

    async def compute_schedule(self, deviceSN):
        """
        Work out the current schedule by looking at battery charging times or scheduler settings
        """
        battery_times = self.device_battery_charging_time.get(deviceSN, {})
        scheduler_times = self.device_scheduler.get(deviceSN, {}).get("groups", [])
        device_scheduler_enabled = self.device_scheduler.get(deviceSN, {}).get("enable", False)
        fdPwr_max = self.fdpwr_max.get(deviceSN, 8000)

        # First convert battery times into the same format as scheduler times
        # Create an array of 0 - 2 slots containing the battery charge times

        fdsoc_min = self.fdsoc_min.get(deviceSN, 10)
        reserve = self.local_schedule.get(deviceSN, {}).get("reserve", fdsoc_min)
        reserve = max(reserve, fdsoc_min)

        battery_slots = []
        for i in range(0, 8):
            if i < len(scheduler_times):
                battery_slots.append(scheduler_times[i].copy())
            else:
                battery_slots.append(
                    {
                        "startHour": 0,
                        "startMinute": 0,
                        "endHour": 0,
                        "endMinute": 0,
                        "enable": 0,
                        "fdPwr": fdPwr_max,
                        "workMode": "SelfUse",
                        "fdSoc": 100,
                        "minSocOnGrid": reserve,
                        "maxSoc": 100,
                    }
                )

        if not device_scheduler_enabled:
            for i in [1, 2]:
                start_time = battery_times.get(f"startTime{i}", {})
                end_time = battery_times.get(f"endTime{i}", {})
                enable = battery_times.get(f"enable{i}", False)
                if start_time and end_time and enable:
                    battery_slots[i - 1] = {
                        "startHour": start_time.get("hour", 0),
                        "startMinute": start_time.get("minute", 0),
                        "endHour": end_time.get("hour", 0),
                        "endMinute": end_time.get("minute", 0),
                        "enable": 1,
                        "fdPwr": fdPwr_max,
                        "workMode": "ForceCharge",
                        "fdSoc": 100,
                        "minSocOnGrid": reserve,
                        "maxSoc": 100,
                    }
        # Sort the groups so that group 0 is the first charge slot and group 1 is the first discharge slot
        # For multiple slots pick the enabled one first
        charge_group = {}
        discharge_group = {}
        groups = battery_slots
        # Charge slot 0 if enabled
        for group in groups[:]:
            if group.get("enable", 0) and (group.get("workMode", "") in ["ForceCharge"]):
                charge_group = group
                break
        # For force discharge enabled
        for group in groups[:]:
            if group.get("enable", 0) and (group.get("workMode", "") in ["ForceDischarge"]):
                discharge_group = group
                break

        if deviceSN not in self.local_schedule:
            self.local_schedule[deviceSN] = {}

        if charge_group:
            end_hour = charge_group.get("endHour", 0)
            end_minute = charge_group.get("endMinute", 0)
            end_hour, end_minute = end_minute_inclusive_to_exclusive(end_hour, end_minute)

            self.local_schedule[deviceSN]["charge"] = {}
            self.local_schedule[deviceSN]["charge"]["start_time"] = "{:02d}:{:02d}:00".format(charge_group.get("startHour", 0), charge_group.get("startMinute", 0))
            self.local_schedule[deviceSN]["charge"]["end_time"] = "{:02d}:{:02d}:00".format(end_hour, end_minute)
            # maxSoc is floored at the device's maxsoc minimum on write (#6543), so a target below it reads back as that minimum.
            # That is intended: don't switch this read to fdSoc, groups written from the Fox app use fdSoc and maxSoc for different things.
            self.local_schedule[deviceSN]["charge"]["soc"] = charge_group.get("maxSoc", 100)
            self.local_schedule[deviceSN]["charge"]["power"] = int(charge_group.get("fdPwr", fdPwr_max))
            self.local_schedule[deviceSN]["charge"]["enable"] = 1 if charge_group.get("enable", 0) else 0
        if discharge_group:
            end_hour = discharge_group.get("endHour", 0)
            end_minute = discharge_group.get("endMinute", 0)
            end_hour, end_minute = end_minute_inclusive_to_exclusive(end_hour, end_minute)
            self.local_schedule[deviceSN]["discharge"] = {}
            self.local_schedule[deviceSN]["discharge"]["start_time"] = "{:02d}:{:02d}:00".format(discharge_group.get("startHour", 0), discharge_group.get("startMinute", 0))
            self.local_schedule[deviceSN]["discharge"]["end_time"] = "{:02d}:{:02d}:00".format(end_hour, end_minute)
            self.local_schedule[deviceSN]["discharge"]["soc"] = discharge_group.get("fdSoc", 100)
            self.local_schedule[deviceSN]["discharge"]["power"] = int(discharge_group.get("fdPwr", fdPwr_max))
            self.local_schedule[deviceSN]["discharge"]["enable"] = 1 if discharge_group.get("enable", 0) else 0
        return self.local_schedule

    async def get_device_production_year(self, deviceSN):
        """
        [
            {'unit': 'kWh', 'values': [0.0, 0.0, 0.0, 0.0, 151.5999999999999, 1079.1000000000004, 979.8999999999996, 871.3999999999987, 0.0, 0.0, 0.0, 0.0], 'variable': 'generation'},
            {'unit': 'kWh', 'values': [0.0, 0.0, 0.0, 0.0, 68.59999999999991, 685.2, 584.0, 534.3000000000002, 0.0, 0.0, 0.0, 0.0], 'variable': 'feedin'},
            {'unit': 'kWh', 'values': [0.0, 0.0, 0.0, 0.0, 52.700000000000045, 300.0999999999999, 295.2999999999997, 174.89999999999986, 0.0, 0.0, 0.0, 0.0], 'variable': 'gridConsumption'},
            {'unit': 'kWh', 'values': [0.0, 0.0, 0.0, 0.0, 36.30000000000007, 149.0, 170.0, 142.39999999999998, 0.0, 0.0, 0.0, 0.0], 'variable': 'chargeEnergyToTal'},
            {'unit': 'kWh', 'values': [0.0, 0.0, 0.0, 0.0, 52.600000000000136, 219.30000000000018, 253.1999999999997, 225.20000000000027, 0.0, 0.0, 0.0, 0.0], 'variable': 'dischargeEnergyToTal'}
        ]
        """
        GET_DEVICE_PRODUCTION = "/op/v0/device/report/query"
        year = datetime.now(self.local_tz).year
        variables = ["generation", "feedin", "gridConsumption", "chargeEnergyToTal", "dischargeEnergyToTal"]
        result = await self.request_get(GET_DEVICE_PRODUCTION, datain={"sn": deviceSN, "year": year, "dimension": "year", "variables": variables}, post=True)
        if result is not None:
            self.device_production_year[deviceSN] = result

    async def get_device_production_month(self, deviceSN):
        """
        [
            {"unit":"kWh","values":[0.0,0.0,0.0,0.0,0.0,0.1000000000003638,0.3999999999996362,0.5,0.3999999999996362,0.3999999999996362,0.3000000000010914,1.1000000000003638,1.5,1.2999999999992724,0.7000000000007276,0.5,0.4000000000014552,0.5,2.600000000000364,0.5,0.7999999999992724,0.7000000000007276,0.5,0.0],"variable":"generation"},
            {"unit":"kWh","values":[0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.8999999999996362,1.199999999999818,0.6999999999998181,0.3000000000001819,0.0,0.0,0.0,1.800000000000182,0.0,0.0,0.0,0.0,0.0],"variable":"feedin"},
            {"unit":"kWh","values":[11.399999999999636,1.3000000000010914,5.100000000000364,6.800000000001091,6.799999999999272,1.6000000000003638,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.09999999999854481,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.2000000000007276],"variable":"gridConsumption"},
            {"unit":"kWh","values":[4.800000000000182,0.8999999999996362,0.0,0.1000000000003638,0.0,0.0,0.0,0.0,0.0,0.1999999999998181,1.0,0.5,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0],"variable":"chargeEnergyToTal"},
            {"unit":"kWh","values":[0.0,0.0,0.0,0.0,0.0,0.1999999999998181,0.3999999999996362,0.6000000000003638,0.3999999999996362,0.2000000000007276,0.0,0.0,0.0,0.0999999999994543,0.0,0.3000000000001819,0.5,0.5,2.699999999999818,0.5,0.7999999999992724,0.8000000000001819,0.5,0.1000000000003638],"variable":"dischargeEnergyToTal"},
            {"unit":"kWh","values":[0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.3999999999996362,1.3999999999996362,1.6999999999989086,1.6000000000003638,1.2999999999992724,0.7999999999992724,0.2000000000007276,0.1000000000003638,0.0,0.0,0.0,0.0,0.0,0.0,0.0],"variable":"PVEnergyTotal"}
        ]
        """
        GET_DEVICE_PRODUCTION = "/op/v0/device/report/query"
        year = datetime.now(self.local_tz).year
        month = datetime.now(self.local_tz).month
        variables = ["generation", "feedin", "gridConsumption", "chargeEnergyToTal", "dischargeEnergyToTal", "PVEnergyTotal"]
        result = await self.request_get(GET_DEVICE_PRODUCTION, datain={"sn": deviceSN, "year": year, "month": month, "dimension": "month", "variables": variables}, post=True)
        if result is not None:
            self.device_production_month[deviceSN] = result
        return result

    async def get_device_power_generation(self, deviceSN):
        """
        {'month': 867.5999999999995, 'today': 17.699999999999818, 'cumulative': 5765.7}
        """
        GET_DEVICE_POWER = "/op/v0/device/generation"
        result = await self.request_get(GET_DEVICE_POWER, datain={"sn": deviceSN})
        if result is not None:
            self.device_power_generation[deviceSN] = result
        return result

    def uses_v2_scheduler(self, deviceSN):
        """
        Return True if this device must use the v2/v3 scheduler API instead of v1

        Detection is by productType (EVO series fail the v1 scheduler endpoints
        permanently) so a device is classified deterministically, never as a side
        effect of a transient v1 error. Falls back to v1 for any device whose detail
        is not yet cached or whose productType is unknown.
        """
        product_type = self.device_detail.get(deviceSN, {}).get("productType")
        return product_type in FOX_V2_SCHEDULER_PRODUCT_TYPES

    def get_schedule_extra_param(self, deviceSN):
        """
        Build the exportLimit/importLimit/pvLimit values to carry into a v3 scheduler write
        from stored device settings, so writing a new schedule does not implicitly clear them.

        maxSoc and minSocOnGrid are deliberately excluded - Predbat's own schedule groups
        already set those per-slot from the live plan, and overwriting them here with a
        historical aggregate would corrupt the write. reactivePower is never sent - there is
        no stored value to carry forward for it.
        """
        extra_param = {}
        for group_key, setting_key in SCHEDULE_DERIVED_LIMITS:
            value = self.device_settings.get(deviceSN, {}).get(setting_key, {}).get("value")
            if value is not None:
                extra_param[group_key] = value
        return extra_param

    def update_settings_from_schedule(self, deviceSN, groups, properties):
        """
        Derive settings from a live schedule read that the settings/get endpoint may not
        support (e.g. errno 42015) or that are not part of FOX_SETTINGS at all (ImportLimit,
        PvLimit). exportLimit/importLimit/maxSoc/pvLimit use the max seen across all groups;
        minSocOnGrid uses the min. A setting that already has a working register-backed entry
        is left untouched so its range/precision metadata is not clobbered by a bare value.

        properties supplies the real range/unit/precision Fox reports for each field, so the
        derived setting publishes as a proper editable number entity - without it, automatic_
        config still wires a hardcoded number.*_setting_xxx entity id (e.g. for export_limit)
        that a bare {"value": ...} stub, having no range, would never actually publish as (it
        would end up a sensor instead, leaving the number entity unresolvable). Required rather
        than defaulted so a caller can't silently omit it and reintroduce that bug - pass {} if
        a read genuinely has none.
        """
        for group_key, setting_key, aggregate in SCHEDULE_DERIVED_SETTINGS:
            values = [group[group_key] for group in groups if group_key in group]
            if not values:
                continue
            if setting_key not in self.device_settings.get(deviceSN, {}) or self.is_setting_unavailable(deviceSN, setting_key):
                entry = {"value": aggregate(values)}
                prop = properties.get(group_key.lower(), {})
                if "range" in prop:
                    entry["range"] = prop["range"]
                if "unit" in prop:
                    entry["unit"] = prop["unit"]
                if "precision" in prop:
                    entry["precision"] = prop["precision"]
                self.device_settings.setdefault(deviceSN, {})[setting_key] = entry

    @writes
    async def set_scheduler_enabled(self, deviceSN, enabled):
        """
        Set scheduler enabled/disabled

        Note: only reached via set_scheduler with an empty schedule, which
        apply_battery_schedule never produces (validate_schedule always returns at
        least one all-day slot). Left on the v1 flag endpoint as it is unreachable in
        production; there is no v2/v3 flag endpoint (EVO disables via a written schedule).
        """
        enabled_value = 1 if enabled else 0

        # Do change enable if not already modified
        if self.device_scheduler.get(deviceSN, {}).get("enable", None) == enabled_value:
            self.log("Fox: Debug: Scheduler for {} already set to enabled {}".format(deviceSN, enabled))
            return False

        self.log("Fox: Debug: Setting scheduler enabled={} was {} for {}".format(enabled, self.device_scheduler.get(deviceSN, {}).get("enable", None), deviceSN))

        SET_SCHEDULER_ENABLED = "/op/v1/device/scheduler/set/flag"
        result = await self.request_get(SET_SCHEDULER_ENABLED, datain={"deviceSN": deviceSN, "enable": enabled_value}, post=True)
        if result is not None:
            if deviceSN not in self.device_scheduler:
                self.device_scheduler[deviceSN] = {}
            self.device_scheduler[deviceSN]["enable"] = enabled_value
            return True
        return False

    def note_scheduler_write(self, deviceSN, groups):
        """
        Remember a scheduler write so an eventually consistent read can be recognised as stale

        See SCHEDULER_READ_STALE_SECONDS for why, and apply_scheduler_read for the other half.
        """
        self.scheduler_written_groups[deviceSN] = [dict(group) for group in groups]
        self.scheduler_write_time[deviceSN] = time.time()
        if deviceSN not in self.device_scheduler:
            self.device_scheduler[deviceSN] = {}
        self.device_scheduler[deviceSN]["enable"] = True
        self.device_scheduler[deviceSN]["groups"] = groups

    def apply_scheduler_read(self, deviceSN, result):
        """
        Cache a scheduler read, keeping our own recent write when the read still lags behind it

        The read is left untouched for the caller - only what gets cached is corrected, since the
        cache is what set_scheduler compares against to decide whether a write is needed.
        """
        groups = result.get("groups", [])
        written = self.scheduler_written_groups.get(deviceSN)
        write_age = time.time() - self.scheduler_write_time.get(deviceSN, 0)
        if written is not None and write_age < SCHEDULER_READ_STALE_SECONDS and not schedules_are_equal(datetime.now(), groups, written):
            self.log("Fox: Scheduler read for {} disagrees with our write {:.0f}s ago - treating the read as stale and keeping the written schedule".format(deviceSN, write_age))
            groups = written
        else:
            # Either the read has caught up or it is a settled change, so stop second-guessing it
            if written is not None:
                self.judge_scheduler_write(deviceSN, groups, written)
            self.scheduler_written_groups.pop(deviceSN, None)
            self.scheduler_write_time.pop(deviceSN, None)
        self.device_scheduler[deviceSN] = dict(result, groups=groups)
        return groups

    def judge_scheduler_write(self, deviceSN, read_groups, written_groups):
        """
        Record whether a settled scheduler read shows our last write, which is_alive() reports on

        A read that disagrees is taken as the device not applying writes rather than as someone
        changing the schedule in the Fox app: such an edit is overwritten by our next write, and that
        write is judged in turn, so only a device that keeps ignoring writes stays flagged.
        """
        if schedule_windows_equal(read_groups, written_groups):
            if self.scheduler_unapplied.pop(deviceSN, None) is not None:
                self.log("Info: Fox: Scheduler for {} is applying writes again".format(deviceSN))
        elif deviceSN not in self.scheduler_unapplied:
            self.scheduler_unapplied[deviceSN] = time.time()
            self.log("Warn: Fox: Scheduler for {} has not applied our write - read back {} instead of {}".format(deviceSN, read_groups, written_groups))

    def is_alive(self):
        """
        Check the API is alive, and that every device is applying the scheduler writes Predbat sends
        """
        return self.api_started and self.device_list and not self.scheduler_unapplied

    def health_message(self):
        """Name the devices whose scheduler is not applying writes, so the run status says why Fox is unhealthy"""
        unapplied = dict(self.scheduler_unapplied)
        if not unapplied:
            return None
        return "; ".join(
            "inverter {} has not applied Predbat's schedule since {} - check Work Mode in the Fox app, another VPP may be controlling it".format(deviceSN, datetime.fromtimestamp(since, timezone.utc).astimezone(self.local_tz).strftime("%d %b %H:%M"))
            for deviceSN, since in sorted(unapplied.items())
        )

    @writes
    async def set_scheduler(self, deviceSN, groups):
        """
        Set scheduler groups, also disables scheduler if no groups provided
        """
        SET_SCHEDULER = "/op/v1/device/scheduler/enable"
        SET_SCHEDULER_V3 = "/op/v3/device/scheduler/enable"
        current_enable = self.device_scheduler.get(deviceSN, {}).get("enable", None)
        current_groups = self.device_scheduler.get(deviceSN, {}).get("groups", [])
        if not groups:
            if current_enable:
                # Disable scheduler if enabled and no groups
                return await self.set_scheduler_enabled(deviceSN, False)
        else:
            # Compare old and new schedule to see if it needs setting
            same = schedules_are_equal(datetime.now(), current_groups, groups)
            self.log("Fox: Debug: Setting scheduler for {} same={} current_enable={} current_groups={} new_groups={}".format(deviceSN, same, current_enable, current_groups, groups))
            if not same:
                # EVO-series devices use the v3 write endpoint (v1 fails permanently for
                # them); every other device stays on v1, which it supports.
                if self.uses_v2_scheduler(deviceSN):
                    extra_extra_param = self.get_schedule_extra_param(deviceSN)
                    result = await self.request_get(SET_SCHEDULER_V3, datain={"deviceSN": deviceSN, "groups": groups_to_v3(groups, extra_extra_param)}, post=True)
                else:
                    result = await self.request_get(SET_SCHEDULER, datain={"deviceSN": deviceSN, "groups": groups}, post=True)
                if result is not None:
                    self.note_scheduler_write(deviceSN, groups)
                    return True
        return False

    async def publish_schedule_settings_ha(self, deviceSN):
        """
        Publish the schedule settings to HA
        """
        # Device must have battery to publish settings
        if not self.device_detail.get(deviceSN, {}).get("hasBattery", False):
            return

        fdsoc_min = self.fdsoc_min.get(deviceSN, 10)
        local_schedule = self.local_schedule.get(deviceSN, {})

        # Global schedule control
        for attribute in ["reserve"]:
            entity_id_number = f"number.{self.prefix}_fox_{deviceSN.lower()}_battery_schedule_{attribute}"
            value = local_schedule.get(attribute, 0)
            if attribute == "reserve":
                self.dashboard_item(
                    entity_id_number,
                    state=value,
                    attributes={"min": fdsoc_min, "max": 100, "step": 1, "unit_of_measurement": "%", "friendly_name": "Fox {} Battery Schedule {}".format(deviceSN, attribute.replace("_", " ").capitalize()), "icon": "mdi:gauge"},
                    app="fox",
                )

        # Per direction schedule control
        for direction in ["charge", "discharge"]:
            for attribute in ["start_time", "end_time", "soc", "enable", "power", "write"]:
                entity_id_select = f"select.{self.prefix}_fox_{deviceSN.lower()}_battery_schedule_{direction}_{attribute}"
                entity_id_number = f"number.{self.prefix}_fox_{deviceSN.lower()}_battery_schedule_{direction}_{attribute}"
                entity_id_switch = f"switch.{self.prefix}_fox_{deviceSN.lower()}_battery_schedule_{direction}_{attribute}"

                if attribute in ["start_time", "end_time"]:
                    value = local_schedule.get(direction, {}).get(attribute, "00:00:00")
                    if value not in OPTIONS_TIME_FULL:
                        value = "00:00:00"
                    self.dashboard_item(
                        entity_id_select,
                        state=value,
                        attributes={"options": OPTIONS_TIME_FULL, "friendly_name": "Fox {} Battery Schedule {} {}".format(deviceSN, direction.capitalize(), attribute.replace("_", " ").capitalize()), "icon": "mdi:clock-outline"},
                        app="fox",
                    )
                elif attribute in ["soc", "power"]:
                    value = local_schedule.get(direction, {}).get(attribute, 0)
                    try:
                        value = int(float(value))
                    except ValueError:
                        value = 0
                    if attribute == "soc":
                        self.dashboard_item(
                            entity_id_number,
                            state=value,
                            attributes={
                                "min": fdsoc_min,
                                "max": 100,
                                "step": 1,
                                "unit_of_measurement": "%",
                                "friendly_name": "Fox {} Battery Schedule {} {}".format(deviceSN, direction.capitalize(), attribute.replace("_", " ").capitalize()),
                                "icon": "mdi:gauge",
                            },
                            app="fox",
                        )
                    elif attribute == "power":
                        max_power = self.fdpwr_max.get(deviceSN, 8000)
                        self.dashboard_item(
                            entity_id_number,
                            state=value,
                            attributes={
                                "min": 0,
                                "max": max_power,
                                "step": 100,
                                "unit_of_measurement": "W",
                                "friendly_name": "Fox {} Battery Schedule {} {}".format(deviceSN, direction.capitalize(), attribute.replace("_", " ").capitalize()),
                                "icon": "mdi:flash",
                            },
                            app="fox",
                        )
                elif attribute == "enable":
                    value = local_schedule.get(direction, {}).get(attribute, 0)
                    self.dashboard_item(
                        entity_id_switch,
                        state="on" if value else "off",
                        attributes={"friendly_name": "Fox {} Battery Schedule {} {}".format(deviceSN, direction.capitalize(), attribute.replace("_", " ").capitalize()), "icon": "mdi:check-circle-outline"},
                        app="fox",
                    )
                elif attribute == "write":
                    # Write button - always off
                    value = False
                    self.dashboard_item(
                        entity_id_switch,
                        state="on" if value else "off",
                        attributes={"friendly_name": "Fox {} Battery Schedule {} {}".format(deviceSN, direction.capitalize(), attribute.replace("_", " ").capitalize()), "icon": "mdi:check-circle-outline"},
                        app="fox",
                    )

    async def get_schedule_settings_ha(self, deviceSN):
        """
        Get the current schedule from HA database
        """
        fdsoc_min = self.fdsoc_min.get(deviceSN, 10)
        if deviceSN not in self.local_schedule:
            self.local_schedule[deviceSN] = {}
        for attribute in ["reserve"]:
            entity_id_number = f"number.{self.prefix}_fox_{deviceSN.lower()}_battery_schedule_{attribute}"
            value = self.get_state_wrapper(entity_id_number, default=0)
            try:
                value = int(float(value))
            except ValueError:
                value = fdsoc_min
            value = max(value, fdsoc_min)
            self.local_schedule[deviceSN][attribute] = value

        for direction in ["charge", "discharge"]:
            if direction not in self.local_schedule[deviceSN]:
                self.local_schedule[deviceSN][direction] = {}
            for attribute in ["start_time", "end_time", "soc", "enable", "power"]:
                entity_id_select = f"select.{self.prefix}_fox_{deviceSN.lower()}_battery_schedule_{direction}_{attribute}"
                entity_id_number = f"number.{self.prefix}_fox_{deviceSN.lower()}_battery_schedule_{direction}_{attribute}"
                entity_id_switch = f"switch.{self.prefix}_fox_{deviceSN.lower()}_battery_schedule_{direction}_{attribute}"

                if attribute in ["start_time", "end_time"]:
                    value = self.get_state_wrapper(entity_id_select, default="00:00:00")
                    self.local_schedule[deviceSN][direction][attribute] = value
                elif attribute in ["soc", "power"]:
                    default_value = 0
                    if attribute == "soc" and direction == "charge":
                        default_value = 100
                    elif attribute == "soc" and direction == "discharge":
                        default_value = self.fdsoc_min.get(deviceSN, 10)
                    elif attribute == "power":
                        default_value = self.fdpwr_max.get(deviceSN, 8000)
                    value = self.get_state_wrapper(entity_id_number, default=default_value)
                    try:
                        value = int(float(value))
                    except ValueError:
                        value = 0
                    self.local_schedule[deviceSN][direction][attribute] = value
                elif attribute == "enable":
                    value = self.get_state_wrapper(entity_id_switch, default="off")
                    self.local_schedule[deviceSN][direction][attribute] = 1 if value == "on" else 0

    async def get_scheduler(self, deviceSN, checkBattery=True):
        """
        Get device scheduler
        {
            'enable': 0,
            'groups':
                [
                    {'endHour': 0, 'fdPwr': 0, 'minSocOnGrid': 10, 'workMode': 'Invalid', 'fdSoc': 10, 'enable': 0, 'startHour': 0, 'maxSoc': 100, 'startMinute': 0, 'endMinute': 0},
                    {'endHour': 0, 'fdPwr': 0, 'minSocOnGrid': 10, 'workMode': 'Invalid', 'fdSoc': 10, 'enable': 0, 'startHour': 0, 'maxSoc': 100, 'startMinute': 0, 'endMinute': 0},
                    {'endHour': 0, 'fdPwr': 0, 'minSocOnGrid': 10, 'workMode': 'Invalid', 'fdSoc': 10, 'enable': 0, 'startHour': 0, 'maxSoc': 100, 'startMinute': 0, 'endMinute': 0},
                    {'endHour': 0, 'fdPwr': 0, 'minSocOnGrid': 10, 'workMode': 'Invalid', 'fdSoc': 10, 'enable': 0, 'startHour': 0, 'maxSoc': 100, 'startMinute': 0, 'endMinute': 0},
                    {'endHour': 0, 'fdPwr': 0, 'minSocOnGrid': 10, 'workMode': 'Invalid', 'fdSoc': 10, 'enable': 0, 'startHour': 0, 'maxSoc': 100, 'startMinute': 0, 'endMinute': 0},
                    {'endHour': 0, 'fdPwr': 0, 'minSocOnGrid': 10, 'workMode': 'Invalid', 'fdSoc': 10, 'enable': 0, 'startHour': 0, 'maxSoc': 100, 'startMinute': 0, 'endMinute': 0},
                    {'endHour': 0, 'fdPwr': 0, 'minSocOnGrid': 10, 'workMode': 'Invalid', 'fdSoc': 10, 'enable': 0, 'startHour': 0, 'maxSoc': 100, 'startMinute': 0, 'endMinute': 0},
                    {'endHour': 0, 'fdPwr': 0, 'minSocOnGrid': 10, 'workMode': 'Invalid', 'fdSoc': 10, 'enable': 0, 'startHour': 0, 'maxSoc': 100, 'startMinute': 0, 'endMinute': 0}
                ],
            'properties':
                {
                    'startminute': {'unit': '', 'precision': 1.0, 'range': {'min': 0.0, 'max': 59.0}},
                    'fdpwr': {'unit': 'W', 'precision': 1.0, 'range': {'min': 0.0, 'max': 10500.0}},
                    'endhour': {'unit': '', 'precision': 1.0, 'range': {'min': 0.0, 'max': 23.0}},
                    'endminute': {'unit': '', 'precision': 1.0, 'range': {'min': 0.0, 'max': 59.0}},
                    'fdsoc': {'unit': '%', 'precision': 1.0, 'range': {'min': 10.0, 'max': 100.0}},
                    'starthour': {'unit': '', 'precision': 1.0, 'range': {'min': 0.0, 'max': 23.0}},
                    'workmode': {'enumList': ['ForceDischarge', 'Feedin', 'SelfUse', 'ForceCharge'], 'unit': '', 'precision': 1.0},
                    'minsocongrid': {'unit': '%', 'precision': 1.0, 'range': {'min': 10.0, 'max': 100.0}},
                    'maxsoc': {'unit': '%', 'precision': 1.0, 'range': {'min': 10.0, 'max': 100.0}}
                }
        }
        """
        GET_SCHEDULER = "/op/v1/device/scheduler/get"

        # Only for battery devices
        if checkBattery and not self.device_detail.get(deviceSN, {}).get("hasBattery", False):
            return {}

        detail = self.device_detail.get(deviceSN, {})
        inverter_capacity = self.capacity_watts(detail)

        # EVO-series devices fail the v1 scheduler API permanently (errno 41200); route
        # them to v2 by productType. Every other device stays on v1, which it supports.
        if self.uses_v2_scheduler(deviceSN):
            result = await self.get_scheduler_v2(deviceSN)
        else:
            result = await self.request_get(GET_SCHEDULER, datain={"deviceSN": deviceSN}, post=True)
            self.log("Fetch scheduler V1 returned {}".format(result))

        if result is not None:
            self.fdpwr_max[deviceSN] = result.get("properties", {}).get("fdpwr", {}).get("range", {}).get("max", 8000)
            # XXX: Fox seems to be have an issue with FD Power max value being too high, cap it at the inverter capacity
            # (inverter_capacity is already corrected for fractional-kW deviceTypes by capacity_watts())
            if inverter_capacity:
                self.fdpwr_max[deviceSN] = min(inverter_capacity, self.fdpwr_max[deviceSN])

            # Min SOC On grid can change as Predbat writes reserve so this must be the real min
            self.fdsoc_min[deviceSN] = result.get("properties", {}).get("fdsoc", {}).get("range", {}).get("min", 10)
            # maxSoc has its own range, which can sit above the fdSoc one (EVO reports fdsoc 5, maxsoc 10).
            # Fox accepts a write carrying a maxSoc below it but the device then drops the whole schedule (#6543)
            self.maxsoc_min[deviceSN] = result.get("properties", {}).get("maxsoc", {}).get("range", {}).get("min", 10)
            self.device_scheduler_count[deviceSN] = len(result.get("groups", []))
            groups = self.apply_scheduler_read(deviceSN, result)
            self.update_settings_from_schedule(deviceSN, groups, result.get("properties", {}))
            return result
        return None

    async def get_scheduler_v2(self, deviceSN):
        """
        Get the device scheduler via the v2 API, normalised to the v1 response shape

        Fox's v1 scheduler endpoints return errno 41200 permanently for EVO-series
        inverters (productType 812) even though those devices fully support the
        scheduler. The v2 response nests each group's SOC/power fields inside
        'extraParam'; flatten them back into the group so the rest of the code can
        treat v1 and v2 results identically. v2 does return a 'properties' block (unlike
        earlier assumed) with real per-field ranges/units, so it is passed through unchanged
        for get_scheduler() and update_settings_from_schedule() to use, exactly like v1.

        {'enable': 1, 'groups':
            [
                {'endHour': 23, 'workMode': 'SelfUse', 'enable': 1, 'startHour': 0, 'extraParam': {'fdPwr': 5000.0, 'minSocOnGrid': 10.0, 'pvLimit': 16000.0, 'reactivePower': 0.0, 'exportLimit': 12000.0, 'fdSoc': 10.0, 'importLimit': 12000.0, 'maxSoc': 100.0}, 'startMinute': 0, 'endMinute': 59},
                {'endHour': 20, 'workMode': 'ForceDischarge', 'enable': 0, 'startHour': 20, 'extraParam': {'fdPwr': 0.0, 'minSocOnGrid': 10.0, 'pvLimit': 16000.0, 'reactivePower': 0.0, 'exportLimit': 12000.0, 'fdSoc': 36.0, 'importLimit': 12000.0, 'maxSoc': 10.0}, 'startMinute': 0, 'endMinute': 29},
                {'endHour': 23, 'workMode': 'SelfUse', 'enable': 0, 'startHour': 20, 'extraParam': {'fdPwr': 5000.0, 'minSocOnGrid': 10.0, 'pvLimit': 16000.0, 'reactivePower': 0.0, 'exportLimit': 12000.0, 'fdSoc': 10.0, 'importLimit': 12000.0, 'maxSoc': 100.0}, 'startMinute': 30, 'endMinute': 59},
                {'endHour': 23, 'workMode': 'SelfUse', 'enable': 0, 'startHour': 20, 'extraParam': {'fdPwr': 5000.0, 'minSocOnGrid': 10.0, 'pvLimit': 16000.0, 'reactivePower': 0.0, 'exportLimit': 12000.0, 'fdSoc': 10.0, 'importLimit': 12000.0, 'maxSoc': 100.0}, 'startMinute': 30, 'endMinute': 59},
                {'endHour': 23, 'workMode': 'SelfUse', 'enable': 0, 'startHour': 0, 'extraParam': {'fdPwr': 0.0, 'minSocOnGrid': 5.0, 'pvLimit': 16000.0, 'reactivePower': 0.0, 'exportLimit': 12000.0, 'fdSoc': 10.0, 'importLimit': 12000.0, 'maxSoc': 100.0}, 'startMinute': 0, 'endMinute': 59},
                {'endHour': 0, 'workMode': 'SelfUse', 'enable': 0, 'startHour': 0, 'extraParam': {'fdPwr': 5000.0, 'minSocOnGrid': 10.0, 'pvLimit': 16000.0, 'reactivePower': 0.0, 'exportLimit': 12000.0, 'fdSoc': 10.0, 'importLimit': 12000.0, 'maxSoc': 100.0}, 'startMinute': 0, 'endMinute': 0},
                {'endHour': 0, 'workMode': 'SelfUse', 'enable': 0, 'startHour': 0, 'extraParam': {'fdPwr': 5000.0, 'minSocOnGrid': 10.0, 'pvLimit': 16000.0, 'reactivePower': 0.0, 'exportLimit': 12000.0, 'fdSoc': 10.0, 'importLimit': 12000.0, 'maxSoc': 100.0}, 'startMinute': 0, 'endMinute': 0},
                {'endHour': 0, 'workMode': 'ForceDischarge', 'enable': 0, 'startHour': 0, 'extraParam': {'fdPwr': 0.0, 'minSocOnGrid': 10.0, 'pvLimit': 16000.0, 'reactivePower': 0.0, 'exportLimit': 12000.0, 'fdSoc': 10.0, 'importLimit': 12000.0, 'maxSoc': 100.0}, 'startMinute': 0, 'endMinute': 0}
            ],
        'properties':
            {'fdpwr': {'unit': 'W', 'precision': 1.0, 'range': {'min': 0.0, 'max': 12000.0}},
                'endhour': {'unit': '', 'precision': 1.0, 'range': {'min': 0.0, 'max': 23.0}},
                'endminute': {'unit': '', 'precision': 1.0, 'range': {'min': 0.0, 'max': 59.0}},
                'fdsoc': {'unit': '%', 'precision': 1.0, 'range': {'min': 5.0, 'max': 100.0}},
                'workmode': {'enumList': ['ForceDischarge', 'Feedin', 'ForceCharge(BAT)', 'ForceDischarge(BAT)', 'Backup', 'SelfUse', 'ForceCharge'], 'unit': '', 'precision': 1.0},
                'minsocongrid': {'unit': '%', 'precision': 1.0, 'range': {'min': 5.0, 'max': 100.0}},
                'maxsoc': {'unit': '%', 'precision': 1.0, 'range': {'min': 10.0, 'max': 100.0}},
                'pvlimit': {'unit': 'W', 'precision': 1.0, 'range': {'min': 0.0, 'max': 24000.0}},
                'startminute': {'unit': '', 'precision': 1.0, 'range': {'min': 0.0, 'max': 59.0}},
                'exportlimit': {'unit': 'W', 'precision': 1.0, 'range': {'min': 0.0, 'max': 100000.0}},
                'importlimit': {'unit': 'W', 'precision': 1.0, 'range': {'min': 0.0, 'max': 100000.0}},
                'starthour': {'unit': '', 'precision': 1.0, 'range': {'min': 0.0, 'max': 23.0}},
                'reactivepower': {'unit': 'Var', 'precision': 1.0, 'range': {'min': -6000.0, 'max': 6000.0}}
            }
        }
        """
        GET_SCHEDULER_V2 = "/op/v2/device/scheduler/get"

        result = await self.request_get(GET_SCHEDULER_V2, datain={"deviceSN": deviceSN}, post=True)
        if result is None:
            return None

        self.log("Fetch scheduler V2 returned {}".format(result))

        groups = []
        # `or []` guards a present-but-null groups value (dict.get's default only applies
        # when the key is absent)
        for group in result.get("groups") or []:
            flat_group = {key: value for key, value in group.items() if key != "extraParam"}
            flat_group.update(group.get("extraParam", {}) or {})
            # v2 active periods may omit `enable`; default to enabled so downstream
            # schedule_strip_disabled does not discard them
            flat_group.setdefault("enable", 1)
            groups.append(flat_group)
        # Default enable to 1 when the key is absent: v2 returned groups, so the scheduler
        # is active (compute_schedule treats a falsy enable as "scheduler disabled")
        return {"enable": result.get("enable", 1), "groups": groups, "properties": result.get("properties", {})}

    async def get_device_list(self):
        """
        [
            {
            'deviceType': 'KH8',
            'hasBattery': True,
            'hasPV': True,
            'stationName':
            '2 Dona Fold',
            'moduleSN': '609W6EUF46MB519',
            'deviceSN': '60KE8020479C034',
            'productType': 'KH',
            'stationID': '2958ff16-13a5-4ab9-957a-79e938f86a19',
            'status': 1
            }
        ]
        """
        GET_DEVICE_LIST = "/op/v0/device/list"
        query = {"pageSize": 100, "currentPage": 1}
        result = await self.request_get(GET_DEVICE_LIST, post=True, datain=query)
        # Return None on API failure so callers can distinguish a failed poll (keep cached
        # data) from a successful poll that genuinely returned no devices
        if result is None:
            return None
        devices = result.get("data", [])
        # If self.inverter_sn_filter is set, keep only devices whose deviceSN is in that filter
        if self.inverter_sn_filter:
            devices = [device for device in devices if device.get("deviceSN", "") in self.inverter_sn_filter]
        self.device_list = devices
        return devices

    def get_headers(self, path):
        timestamp = str(round(time.time() * 1000))

        if self.auth_method == "oauth":
            # OAuth requires BOTH Bearer header AND MD5 signature (using access_token as the key)
            signature = rf"{path}\r\n{self.access_token}\r\n{timestamp}"
            return {
                "Authorization": f"Bearer {self.access_token}",
                "Content-Type": "application/json",
                "lang": FOX_LANG,
                "timestamp": timestamp,
                "signature": hashlib.md5(signature.encode("UTF-8")).hexdigest(),
            }

        # API key auth: MD5 signature
        headers = {}
        token = self.key
        lang = FOX_LANG
        headers["token"] = token
        headers["lang"] = lang
        headers["timestamp"] = timestamp
        signature = rf"{path}\r\n{token}\r\n{timestamp}"
        headers["signature"] = hashlib.md5(signature.encode("UTF-8")).hexdigest()
        return headers

    async def request_get(self, path, post=False, datain=None):
        """
        Retry wrapper
        """
        retries = 0
        attempts = 0
        self.last_unsupported = False
        self.log("Fox: API Requesting {} {} - data {}".format("POST" if post else "GET", path, datain))

        while retries < FOX_RETRIES:
            attempts += 1
            result, allow_retry = await self.request_get_func(path, post=post, datain=datain)
            if result is not None:
                return result
            if not allow_retry:
                break

            # Check if rate limiting prevents retry
            if not self.should_allow_retry():
                self.log("Fox: Retries disabled due to rate limiting (>60/hour average)")
                break

            retries += 1
            await asyncio.sleep(retries * random.random())
        self.log("Fox: API Response failed after {} attempts for {}".format(attempts, path))
        return result

    async def request_get_func(self, path, post=False, datain=None, _retry_after_refresh=False):
        # Check and refresh OAuth token before making request
        if self.auth_method == "oauth" and not _retry_after_refresh:
            token_ok = await self.check_and_refresh_oauth_token()
            if not token_ok:
                self.log("Warn: Fox: OAuth token refresh failed, skipping API call")
                return None, False

        # Track API request
        self.requests_today += 1

        headers = self.get_headers(path)
        url = FOX_DOMAIN + path
        self.log("Fox: API Request: path {} post {} datain {}".format(path, post, datain))

        timeout = aiohttp.ClientTimeout(total=TIMEOUT)
        try:
            async with self.http_session(timeout=timeout) as session:
                if post:
                    if datain:
                        async with session.post(url, headers=headers, json=datain) as response:
                            status_code = response.status
                            try:
                                data = await response.json()
                            except (aiohttp.ContentTypeError, json.JSONDecodeError):
                                self.log("Warn: Fox: Failed to decode response from {} code {}".format(url, status_code))
                                data = None
                    else:
                        async with session.post(url, headers=headers) as response:
                            status_code = response.status
                            try:
                                data = await response.json()
                            except (aiohttp.ContentTypeError, json.JSONDecodeError):
                                self.log("Warn: Fox: Failed to decode response from {} code {}".format(url, status_code))
                                data = None
                else:
                    async with session.get(url, headers=headers, params=datain) as response:
                        status_code = response.status
                        try:
                            data = await response.json()
                        except (aiohttp.ContentTypeError, json.JSONDecodeError):
                            self.log("Warn: Fox: Failed to decode response from {} code {}".format(url, status_code))
                            data = None
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            self.log(f"Warn: Fox: Exception during request to {url}: {e}")
            self.failures_total += 1
            record_api_call("fox", False, "connection_error")
            return None, False

        if status_code in [400, 401, 402, 403]:
            # On 401 with OAuth: attempt one token refresh and retry
            if status_code == 401 and self.auth_method == "oauth" and not _retry_after_refresh:
                refreshed = await self.handle_oauth_401()
                if refreshed:
                    return await self.request_get_func(path, post=post, datain=datain, _retry_after_refresh=True)
            self.log("Warn: Fox: Authentication error with status code {} from {}".format(status_code, url))
            self.failures_total += 1
            record_api_call("fox", False, "auth_error")
            return None, False

        if status_code in [200, 201]:
            if data is None:
                data = {}
            errno = data.get("errno", 0)
            msg = data.get("msg", "")
            if errno != 0:
                self.failures_total += 1
                if errno in [40400, 41200, 41201, 41202, 41203, 41935, 44098]:
                    # Rate limiting detected
                    self.rate_limit_errors_today += 1
                    self.log(f"Info: Fox: Rate limiting or comms issue detected {msg}:{errno}, waiting...")
                    record_api_call("fox", False, "rate_limit")
                    await asyncio.sleep(random.random() * 30 + 1)
                    return None, True
                elif errno in [40402]:
                    # Out of API calls for today
                    self.log(f"Warn: Fox: Has run out of API calls for today {msg}:{errno}, sleeping...")
                    await asyncio.sleep(5 * 60)
                    return None, False
                elif errno in FOX_SETTINGS_UNSUPPORTED_ERRNO:
                    # Unsupported function code - expected for a setting a model lacks, where the caller
                    # caches it via mark_setting_unavailable() and never asks again (#3880)
                    self.last_unsupported = True
                    level = "Info" if "/device/setting/" in url else "Warn"
                    self.log(f"{level}: Fox: Unsupported function code {msg}:{errno} from {url}")
                    return None, False
                elif errno in [40257]:
                    # Invalid parameter
                    self.log(f"Warn: Fox: Invalid parameter {msg}:{errno} from {url}")
                    return None, False
                else:
                    self.log("Warn: Fox: Error {} from {} message {}".format(errno, url, msg))
                return None, False

            if "result" in data:
                data = data["result"]
                if data is None:
                    data = {}

            self.update_success_timestamp()
            record_api_call("fox")
            return data, False
        else:
            self.failures_total += 1
            if status_code == 429:
                # Rate limiting so wait up to 30 seconds
                self.log("Info: Fox: Rate limiting detected, waiting...")
                record_api_call("fox", False, "rate_limit")
                await asyncio.sleep(random.random() * 30 + 1)
                return None, True
            record_api_call("fox", False, "server_error")
        return None, False

    async def publish_data(self):
        """
        Publish data to HA using dashboard_item
        """

        # Create entity name prefix
        entity_name_sensor = f"sensor.{self.prefix}_fox"
        entity_name_number = f"number.{self.prefix}_fox"
        entity_name_select = f"select.{self.prefix}_fox"
        for device in self.device_list:
            sn = device.get("deviceSN", None)
            detail = self.device_detail.get(sn, {})
            hasPV = detail.get("hasPV", False)
            hasBattery = detail.get("hasBattery", False)
            capacity = self.capacity_watts(detail)
            hasScheduler = detail.get("function", {}).get("scheduler", False)
            deviceType = detail.get("deviceType", "Unknown")
            stationName = detail.get("stationName", "Unknown")
            battery_capacity = self.battery_capacity_wh(detail)

            self.dashboard_item(
                entity_name_sensor + "_" + sn.lower() + "_info",
                state=stationName,
                attributes={"friendly_name": f"Fox {sn} Info", "hasPV": hasPV, "hasBattery": hasBattery, "inverterCapacity": capacity, "batteryCapacity": battery_capacity, "hasScheduler": hasScheduler, "deviceType": deviceType, "stationName": stationName},
                app="fox",
            )
            if not hasBattery:
                capacity = 0
            self.dashboard_item(entity_name_sensor + "_" + sn.lower() + "_inverter_capacity", state=capacity, attributes={"friendly_name": f"Fox {sn} Inverter Capacity", "unit_of_measurement": "W"}, app="fox")
            self.dashboard_item(entity_name_sensor + "_" + sn.lower() + "_battery_capacity", state=battery_capacity / 1000.0, attributes={"friendly_name": f"Fox {sn} Battery Capacity", "unit_of_measurement": "kWh"}, app="fox")

            battery_rate_max = int(self.fdpwr_max.get(sn, 8000))
            self.dashboard_item(entity_name_sensor + "_" + sn.lower() + "_battery_rate_max", state=battery_rate_max, attributes={"friendly_name": f"Fox {sn} Battery Max Rate", "unit_of_measurement": "W"}, app="fox")

            reserve_min = int(self.fdsoc_min.get(sn, 10))
            self.dashboard_item(entity_name_sensor + "_" + sn.lower() + "_battery_reserve_min", state=reserve_min, attributes={"friendly_name": f"Fox {sn} Battery Reserve Min", "unit_of_measurement": "%"}, app="fox")

            soh_raw = self.device_values.get(sn, {}).get("SOH", {}).get("value", 100.0)
            try:
                soh_fraction = round(float(soh_raw) / 100.0, 4)
            except (ValueError, TypeError):
                soh_fraction = None
            self.dashboard_item(
                entity_name_sensor + "_" + sn.lower() + "_battery_soh",
                state=soh_fraction,
                attributes={"friendly_name": f"Fox {sn} Battery State of Health", "unit_of_measurement": "*", "state_class": "measurement", "icon": "mdi:battery-heart"},
                app="fox",
            )

        # If we have soc_x sensors then sum them for total soc and store as _soc so that Predbat gets a single SOC value
        for sn in self.device_values:
            soc_total, soc_inputs = _combined_soc(self.device_values[sn])
            if soc_inputs:
                # Remove the SOC dictionary key (any case) otherwise we might create a duplicate (different case)
                for key in list(self.device_values[sn].keys()):
                    if key.lower() == "soc":
                        del self.device_values[sn][key]
                # Add total SOC
                self.device_values[sn]["SoC"] = {"name": "State of Charge Total", "unit": "%", "value": soc_total}

        # Publish device values
        for sn in self.device_values:
            for item_name in self.device_values[sn]:
                item = self.device_values[sn][item_name]
                state = item.get("value", None)
                name = item.get("name", item_name)
                units = item.get("unit", "")
                entity_id = entity_name_sensor + "_" + sn.lower() + "_" + item_name.lower()
                attributes = {
                    "unit_of_measurement": units,
                    "friendly_name": f"Fox {sn} {name}",
                }
                # Set device and state class
                if units in ["kWh", "Wh"]:
                    attributes["device_class"] = "energy"
                if units in ["kW"]:
                    attributes["device_class"] = "power"
                if units in ["V"]:
                    attributes["device_class"] = "voltage"
                if units in ["A"]:
                    attributes["device_class"] = "current"
                if units in ["kW", "W", "V", "A"]:
                    attributes["state_class"] = "measurement"
                if item_name.lower() in ["generation", "energythroughput", "gridconsumption", "loads", "feedin", "chargeenergytotal", "dischargeenergytotal", "pvenergytotal"]:
                    attributes["state_class"] = "total"
                self.dashboard_item(entity_id, state=state, attributes=attributes, app="fox")

            # Publish battery flow sensor
            charge_power = self.device_values.get(sn, {}).get("batChargePower", {}).get("value", 0)
            discharge_power = self.device_values.get(sn, {}).get("batDischargePower", {}).get("value", 0)

            try:
                charge_power = float(charge_power) if charge_power is not None else 0.0
                discharge_power = float(discharge_power) if discharge_power is not None else 0.0
            except (ValueError, TypeError):
                charge_power = 0.0
                discharge_power = 0.0

            # Calculate battery flow: positive = discharge, negative = charge
            battery_flow = discharge_power - charge_power

            self.dashboard_item(
                entity_name_sensor + "_" + sn.lower() + "_battery_flow",
                state=battery_flow,
                attributes={"friendly_name": f"Fox {sn} Battery Flow", "unit_of_measurement": "kW", "device_class": "power", "state_class": "measurement", "icon": "mdi:battery-arrow-up-down"},
                app="fox",
            )

            # Publish schedule settings
            await self.publish_schedule_settings_ha(sn)

        for sn in self.device_settings:
            # Device must have battery to publish settings
            if not self.device_detail.get(sn, {}).get("hasBattery", False):
                continue

            for setting in self.device_settings[sn]:
                item = self.device_settings[sn][setting]
                state = item.get("value", None)
                unit = item.get("unit", "")
                value_range = item.get("range", {})
                precision = item.get("precision", 1)
                enumList = item.get("enumList", [])

                name = setting
                attributes = {
                    "unit_of_measurement": unit,
                    "friendly_name": f"Fox {sn} {name}",
                }
                if enumList:
                    # Selector
                    attributes["options"] = enumList
                    entity_id = entity_name_select + "_" + sn.lower() + "_" + "setting_" + setting.lower()
                elif value_range:
                    # Number
                    attributes["min"] = value_range.get("min", 0)
                    attributes["max"] = value_range.get("max", 100)
                    attributes["step"] = precision
                    entity_id = entity_name_number + "_" + sn.lower() + "_" + "setting_" + setting.lower()
                else:
                    # Sensor
                    entity_id = entity_name_sensor + "_" + sn.lower() + "_" + "setting_" + setting.lower()
                self.dashboard_item(entity_id, state=state, attributes=attributes, app="fox")

        # Publish month and today totals
        for sn in self.device_production_month:
            today = datetime.now(self.local_tz).day

            for item in self.device_production_month[sn]:
                units = item.get("unit", "")
                variable = item.get("variable", "")
                values = item.get("values", [])

                # Month Total Sensor
                item_name = variable + " (Month)"
                entity_id = entity_name_sensor + "_" + sn.lower() + "_" + variable.lower() + "_month"
                state = dp2(sum(values))
                attributes = {"unit_of_measurement": units, "friendly_name": f"Fox {sn} {item_name}", "values": values}
                if units in ["kWh", "Wh"]:
                    attributes["device_class"] = "energy"
                if variable.lower() in ["generation", "feedin", "gridconsumption", "chargeenergytotal", "dischargeenergytotal", "pvenergytotal"]:
                    attributes["state_class"] = "total"

                self.dashboard_item(entity_id, state=state, attributes=attributes, app="fox")

                # Today Total Sensor
                item_name = variable + " (Today)"
                entity_id = entity_name_sensor + "_" + sn.lower() + "_" + variable.lower() + "_today"
                state = dp2(values[today - 1]) if len(values) >= today else 0

                attributes = {
                    "unit_of_measurement": units,
                    "friendly_name": f"Fox {sn} {item_name}",
                }
                if units in ["kWh", "Wh"]:
                    attributes["device_class"] = "energy"
                if variable.lower() in ["generation", "feedin", "feedin2", "gridconsumption", "chargeenergytotal", "dischargeenergytotal", "pvenergytotal"]:
                    attributes["state_class"] = "total"

                self.dashboard_item(entity_id, state=state, attributes=attributes, app="fox")

    @writes
    async def write_setting_from_event(self, entity_id, value, is_number=False):
        """
        Handle write events
        """
        entity_id = entity_id.replace(f"number.{self.prefix}_fox_", "")
        entity_id = entity_id.replace(f"select.{self.prefix}_fox_", "")
        entity_id = entity_id.replace(f"switch.{self.prefix}_fox_", "")
        entity_id = entity_id.replace("setting_", "")
        sn = entity_id.split("_")[0]
        register_lower = entity_id.split("_")[1]
        fox_settings_lower = [s.lower() for s in FOX_SETTINGS]
        serial = None
        for s in self.device_settings:
            if s.lower() == sn.lower():
                serial = s
                break
        if not serial:
            self.log("Warn: Fox: Event, unknown serial number for {}: {}".format(entity_id, sn))
            return
        if register_lower in fox_settings_lower:
            register = FOX_SETTINGS[fox_settings_lower.index(register_lower)]
            if is_number:
                step = self.device_settings[serial][register].get("precision", None)
                if step and step == 1:
                    try:
                        value = int(value)
                    except ValueError:
                        self.log("Warn: Fox: Invalid integer value for {}: {}".format(entity_id, value))
                        return
                else:
                    try:
                        value = float(value)
                    except ValueError:
                        self.log("Warn: Fox: Invalid number value for {}: {}".format(entity_id, value))
                        return
            if self.device_settings[serial].get(register, {}).get("value", None) != value:
                # Only write if value has changed
                if await self.set_device_setting(sn, register, value):
                    self.device_settings[serial][register]["value"] = value
        else:
            self.log("Warn: Fox: Unknown write event event for {} value {}".format(entity_id, value))
        await self.publish_data()

    @writes
    async def select_event(self, entity_id, value):
        """
        Handle select events
        """
        if "_setting_" in entity_id:
            await self.write_setting_from_event(entity_id, value)
        elif "_battery_schedule_" in entity_id:
            await self.write_battery_schedule_event(entity_id, value)

    @writes
    async def number_event(self, entity_id, value):
        if "_setting_" in entity_id:
            await self.write_setting_from_event(entity_id, value, is_number=True)
        elif "_battery_schedule_" in entity_id:
            await self.write_battery_schedule_event(entity_id, value)

    @writes
    async def switch_event(self, entity_id, service):
        if "_battery_schedule_" in entity_id:
            await self.write_battery_schedule_event(entity_id, service)

    def apply_service_to_toggle(self, current_value, service):
        """
        Apply a toggle service to the current value.
        """
        if service == "turn_on":
            current_value = True
        elif service == "turn_off":
            current_value = False
        elif service == "toggle":
            current_value = not current_value
        return current_value

    def time_string_to_hour_minute(self, value, orig_hour, orig_minute):
        """
        Convert a time string in the format HH:MM to hour and minute integers.
        """
        split_up = value.split(":")
        if len(split_up) < 2:
            return orig_hour, orig_minute

        hour = split_up[0]
        minute = split_up[1]
        try:
            hour = int(hour)
            minute = int(minute)
        except ValueError:
            hour = orig_hour
            minute = orig_minute
        if hour < 0 or hour > 23:
            hour = orig_hour
        if minute < 0 or minute > 59:
            minute = orig_minute
        return hour, minute

    @writes
    async def write_battery_schedule_event(self, entity_id, value):
        """
        Handle battery schedule events
        """

        entity_id = entity_id.replace(f"switch.{self.prefix}_fox_", "")
        entity_id = entity_id.replace(f"select.{self.prefix}_fox_", "")
        entity_id = entity_id.replace(f"number.{self.prefix}_fox_", "")
        sn = entity_id.split("_")[0]
        serial = None
        for s in self.device_detail:
            if s.lower() == sn.lower():
                serial = s
                break

        if not serial:
            self.log("Warn: Fox: Event, unknown serial number for {}: {}".format(entity_id, sn))
            return

        if serial not in self.local_schedule:
            self.local_schedule[serial] = {}

        direction = ""
        direction = "charge" if "_charge_" in entity_id else direction
        direction = "discharge" if "_discharge_" in entity_id else direction

        # non-directional settings
        if "_reserve" in entity_id:
            try:
                value = int(value)
            except ValueError:
                value = self.fdsoc_min.get(serial, 10)
            value = max(value, self.fdsoc_min.get(serial, 10))
            self.local_schedule[serial]["reserve"] = value
            await self.publish_schedule_settings_ha(serial)
            # Changing reserve impacts idle slots so re-apply full schedule
            await self.apply_battery_schedule(serial)
            return

        if not direction:
            self.log("Warn: Fox: Event, unknown direction for {}: {}".format(entity_id, sn))
            return

        if direction not in self.local_schedule[serial]:
            self.local_schedule[serial][direction] = {}

        if "_soc" in entity_id:
            try:
                value = int(value)
            except ValueError:
                value = 100 if direction == "charge" else self.fdsoc_min.get(serial, 10)
            self.local_schedule[serial][direction]["soc"] = value
        elif "_power" in entity_id:
            try:
                value = int(value)
            except ValueError:
                value = self.fdpwr_max.get(serial, 8000)
            self.local_schedule[serial][direction]["power"] = value
            # A rate change is the only thing a freeze export writes, and press_and_poll_button
            # only fires from adjust_charge_window when the times or the enable flag change - so
            # nothing used to carry a freeze (or the restore to full rate afterwards) through to
            # the inverter. set_scheduler compares against the live schedule before writing, so a
            # re-apply that changes nothing costs no API call.
            await self.apply_battery_schedule(serial)
        elif "_start_time" in entity_id:
            if value not in OPTIONS_TIME_FULL:
                value = "00:00:00"
            self.local_schedule[serial][direction]["start_time"] = value
        elif "_end_time" in entity_id:
            if value not in OPTIONS_TIME_FULL:
                value = "00:00:00"
            self.local_schedule[serial][direction]["end_time"] = value
        elif "_enable" in entity_id:
            enable = True if self.local_schedule[serial][direction].get("enable", 0) else False
            new_enable = 1 if self.apply_service_to_toggle(enable, value) else 0
            self.local_schedule[serial][direction]["enable"] = new_enable
        elif "_write" in entity_id:
            await self.apply_battery_schedule(serial)
        else:
            self.log("Warn: Fox: Event, unknown attribute for {}: {}".format(entity_id, serial))
            return

        await self.publish_schedule_settings_ha(serial)

    def freeze_export_requested(self, serial):
        """
        Work out whether Predbat is asking for a freeze export, from the rates it has written

        Predbat expresses Freeze Export as "demand mode, but with charging disabled". FoxCloud
        declares has_timed_pause False and charge_discharge_with_rate False, so the only lever
        execute.py has left for it is adjust_charge_rate(0) - which lands on the per-window
        battery_schedule_charge_power. With no charge window running, that zero used to mean
        nothing at all: the schedule came out identical to plain demand and the surplus PV a
        freeze exists to export charged the battery instead (#5022, reported in #5015).

        A zero charge rate always means "do not charge the battery" - the same call backs
        set_freeze_export_during_demand and the cross-charging guards - so it is honoured here.
        It is only read as a freeze while the export rate is non-zero, which makes the signal
        "charging disabled, discharging still allowed" rather than just "zero". That also keeps a
        system whose rates were never derived (both entities still at their published 0) out of a
        permanent freeze: all-zero is an absence of a plan, not a plan, and demand is the right
        thing to fall back to.

        This is the same inference sunsynk.py and deye.py make from the same entities, for the
        same reason - see their derive_control_state.
        """
        schedule = self.local_schedule.get(serial, {})
        fdPwr_max = self.fdpwr_max.get(serial, 8000)
        try:
            charge_power = int(schedule.get("charge", {}).get("power", fdPwr_max))
            discharge_power = int(schedule.get("discharge", {}).get("power", fdPwr_max))
        except (TypeError, ValueError):
            return False
        return charge_power == 0 and discharge_power > 0

    @writes
    async def apply_battery_schedule(self, serial):
        new_schedule = []
        fdPwr_max = self.fdpwr_max.get(serial, 8000)
        fdsoc_min = self.fdsoc_min.get(serial, 10)
        reserve = self.local_schedule.get(serial, {}).get("reserve", fdsoc_min)
        reserve = max(reserve, fdsoc_min)
        # maxSoc must stay inside its own device range, which is not the fdSoc/minSocOnGrid one (#6543)
        maxsoc_min = self.maxsoc_min.get(serial, 10)

        # Feed-in First is what holds the battery during a freeze export: it sends the surplus PV
        # to the grid rather than into the battery, while still letting the battery serve the
        # house down to the reserve. It is not an exact SoC hold - PV above the export limit is
        # still clipped into the battery on this hardware, which is why support_feedin_first
        # exists in config.py for prediction.py to model.
        baseline_work_mode = "Feedin" if self.freeze_export_requested(serial) else "SelfUse"

        for direction in ["charge", "discharge"]:
            enable = self.local_schedule[serial].get(direction, {}).get("enable", 0)
            if enable:
                start_time = self.local_schedule[serial].get(direction, {}).get("start_time", "00:00:00")
                end_time = self.local_schedule[serial].get(direction, {}).get("end_time", "00:00:00")
                soc = self.local_schedule[serial].get(direction, {}).get("soc", 100 if direction == "charge" else self.fdsoc_min.get(serial, 10))
                power = self.local_schedule[serial].get(direction, {}).get("power", fdPwr_max)

                start_hour, start_minute = self.time_string_to_hour_minute(start_time, 0, 0)
                end_hour, end_minute = self.time_string_to_hour_minute(end_time, 0, 0)

                if direction == "charge":
                    # Fox Cloud treats fdSoc as the force charge target even on the Scheduler v1 call,
                    # charging on past maxSoc towards it, so it must carry the target too (#3398)
                    new_schedule.append(
                        {
                            "enable": 1,
                            "startHour": start_hour,
                            "startMinute": start_minute,
                            "endHour": end_hour,
                            "endMinute": end_minute,
                            "workMode": "ForceCharge",
                            "fdSoc": max(soc, reserve),
                            "maxSoc": max(soc, reserve, maxsoc_min),
                            "fdPwr": power,
                            "minSocOnGrid": max(soc, reserve),
                        }
                    )
                elif direction == "discharge":
                    new_schedule.append(
                        {
                            "enable": 1,
                            "startHour": start_hour,
                            "startMinute": start_minute,
                            "endHour": end_hour,
                            "endMinute": end_minute,
                            "workMode": "ForceDischarge",
                            "fdSoc": max(soc, reserve),
                            "maxSoc": max(reserve, maxsoc_min),
                            "fdPwr": power,
                            "minSocOnGrid": reserve,
                        }
                    )
        new_schedule = validate_schedule(new_schedule, reserve, fdPwr_max, self.device_scheduler_count.get(serial, 0), baseline_work_mode=baseline_work_mode)
        self.log("Fox: New schedule for {} (baseline {}): {}".format(serial, baseline_work_mode, new_schedule))
        await self.set_scheduler(serial, new_schedule)
        await self.publish_data()

    async def automatic_config(self):
        """
        Hand this component's inverters to the discovery coordinator, which configures them from build_discovery()'s records.

        Fox never writes an inverter binding itself any more: it opts in to the coordinator, which binds the entities each
        record names (and its extra_entities, a metered third-party generator), and check_automatic_config() compares that
        with _legacy_bindings(). Only export_limit in apps.yaml wins over the record (FOX_KEEP_USER_SETTINGS), so a grid
        connection capped below the inverter can be told to Predbat; fox_automatic_ignore_pv leaves pv_today and pv_power
        to apps.yaml; PV-only devices count as _include_pv_only() says.

        When no device is one Predbat can drive it warns and raises nothing: it stays opted in, so a device whose detail
        arrives later is configured from that report, and Predbat itself stops only when no source configures any inverter.
        With no coordinator (a bare base) it logs one warning and configures nothing.
        """
        if not self.automatic:
            return
        if not self._driven_serials():
            solar = [serial for serial in self._device_serials() if (self.device_detail.get(serial) or {}).get("hasPV", False) and not (self.device_detail.get(serial) or {}).get("hasBattery", False)]
            if solar and len(solar) == len(self._device_serials()):
                # Fox solar beside another make's battery: supported, and its PV is counted (_include_pv_only())
                self.log("Info: Fox API: Fox reports solar only ({} PV device{}, no battery inverter) - its PV is added to pv_today and pv_power beside your battery inverter".format(len(solar), "" if len(solar) == 1 else "s"))
            else:
                self.log("Warn: Fox API: no device is a battery inverter Predbat can drive (it needs a battery, the scheduler and a capacity) - Fox configures no inverter")
        options = self._automatic_options()
        if self.allow_automatic_config(**options):
            self.automatic_options = options
            self.log("Fox API: discovery configures the inverters from this component's report")
            # The coordinator configures args when it has this component's report; file it now rather than at the next cycle
            self.refresh_discovery()
        elif not self.automatic_unavailable_warned:
            self.automatic_unavailable_warned = True
            self.log("Warn: Fox API: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured")

    def _include_pv_only(self):
        """
        Whether Fox's PV-only devices count in pv_today and pv_power: while some battery inverter Fox drives has no PV of
        its own, or when Fox drives none.

        The first is the previous automatic configuration's rule (#2943): a battery inverter that sees its PV already
        counts it, and on such a site a Fox PV inverter is typically AC coupled and metered on the hybrid's CT2, so
        counting it too would count that generation twice. The second keeps a Fox solar inverter counted beside another
        manufacturer's battery, where Fox drives no battery and there is nothing to count it twice against, whether
        discovery or apps.yaml configures that battery.
        """
        driven = self._driven_serials()
        with_pv = [serial for serial in driven if (self.device_detail.get(serial) or {}).get("hasPV", False)]
        return not driven or len(with_pv) < len(driven)

    def _automatic_options(self):
        """The options Fox opts in to the discovery coordinator with, as allow_automatic_config() keywords."""
        return {"skip_settings": ("pv_today", "pv_power") if self.automatic_ignore_pv else (), "keep_user_settings": FOX_KEEP_USER_SETTINGS, "include_pv_only": self._include_pv_only()}

    def _sync_automatic_options(self):
        """Re-send the opt-in options when they have changed since they were last sent: the device mix can change whether PV-only devices count."""
        options = self._automatic_options()
        if options != self.automatic_options and self.allow_automatic_config(**options):
            self.automatic_options = options

    def _legacy_bindings(self):
        """
        What the previous automatic configuration bound: {setting: value}, the value it wrote for each key. Pure - writes
        nothing, logs nothing.

        Kept only so check_automatic_config() can compare against it, as GE Cloud and GivTCP keep theirs; to be removed
        once discovery is trusted. The body is the one automatic_config() ran before discovery configured Fox, each
        set_arg(key, value) now bound[key] = value. {} where it raised ValueError: no device is a battery inverter it drives.
        """
        bound = {}

        batteries = []
        pvs = []
        third_party = []
        hasExportLimit = {}
        for device in self.device_list:
            sn = device.get("deviceSN", None)
            detail = self.device_detail.get(sn, {})
            hasPV = detail.get("hasPV", False)
            hasBattery = detail.get("hasBattery", False)
            thirdPartyGen = detail.get("thirdPartyGen", False)
            capacity = detail.get("capacity", 0) * 1000.0
            hasScheduler = detail.get("function", {}).get("scheduler", False)

            if hasBattery and hasScheduler and capacity > 0:
                batteries.append(sn.lower())
                # Check if this battery inverter also has PV
                if hasPV:
                    pvs.append(sn.lower())
                if thirdPartyGen:
                    third_party.append(sn.lower())

        for sn in self.device_settings:
            for setting in self.device_settings[sn]:
                if setting.lower() == "exportlimit":
                    hasExportLimit[sn.lower()] = True

        # Find any PV inverters without batteries when the battery doesn't see the PV
        if len(pvs) < len(batteries):
            for device in self.device_list:
                sn = device.get("deviceSN", None)
                detail = self.device_detail.get(sn, {})
                hasPV = detail.get("hasPV", False)
                hasBattery = detail.get("hasBattery", False)
                if hasPV and not hasBattery:
                    pvs.append(sn.lower())

        num_inverters = len(batteries)
        if not num_inverters:
            return {}

        bound["inverter_type"] = ["FoxCloud" for _ in range(num_inverters)]
        bound["num_inverters"] = num_inverters
        # inverter_mode is deliberately not wired: the work mode is set per-slot inside the
        # scheduler apply_battery_schedule writes, and that scheduler always covers the whole day,
        # so the device-level work-mode setting never takes effect while Predbat is running.
        # Pointing inverter_mode at it just gave the setting two writers, with adjust_inverter_mode
        # pinning it to SelfUse every cycle (#5022). The select entity is still published, so it
        # stays visible and manually settable. The modbus path is unaffected - it drives the work
        # mode through the service templates in templates/fox.yaml, which never set inverter_mode.
        bound["load_today"] = [f"sensor.{self.prefix}_fox_{device}_loads" for device in batteries]
        bound["import_today"] = [f"sensor.{self.prefix}_fox_{device}_gridconsumption" for device in batteries]
        bound["export_today"] = [f"sensor.{self.prefix}_fox_{device}_feedin" for device in batteries]
        if not self.automatic_ignore_pv:
            if not pvs and not third_party:
                bound["pv_today"] = [0]
            else:
                bound["pv_today"] = [f"sensor.{self.prefix}_fox_{device}_pvenergytotal_today" for device in pvs] + [f"sensor.{self.prefix}_fox_{device}_feedin2" for device in third_party]
        bound["battery_rate_max"] = [f"sensor.{self.prefix}_fox_{device}_battery_rate_max" for device in batteries]
        bound["battery_power"] = [f"sensor.{self.prefix}_fox_{device}_invbatpower" for device in batteries]
        bound["grid_power"] = [f"sensor.{self.prefix}_fox_{device}_meterpower" for device in batteries]
        bound["grid_power_invert"] = [True for device in batteries]
        if not self.automatic_ignore_pv:
            if not pvs and not third_party:
                bound["pv_power"] = [0]
            else:
                bound["pv_power"] = [f"sensor.{self.prefix}_fox_{device}_pvpower" for device in pvs] + [f"sensor.{self.prefix}_fox_{device}_meterpower2" for device in third_party]
        bound["load_power"] = [f"sensor.{self.prefix}_fox_{device}_loadspower" for device in batteries]
        bound["soc_percent"] = [f"sensor.{self.prefix}_fox_{device}_soc" for device in batteries]
        bound["soc_max"] = [f"sensor.{self.prefix}_fox_{device}_battery_capacity" for device in batteries]
        bound["reserve"] = [f"number.{self.prefix}_fox_{device}_battery_schedule_reserve" for device in batteries]
        bound["battery_min_soc"] = [f"sensor.{self.prefix}_fox_{device}_battery_reserve_min" for device in batteries]
        bound["charge_start_time"] = [f"select.{self.prefix}_fox_{device}_battery_schedule_charge_start_time" for device in batteries]
        bound["charge_end_time"] = [f"select.{self.prefix}_fox_{device}_battery_schedule_charge_end_time" for device in batteries]
        bound["charge_limit"] = [f"number.{self.prefix}_fox_{device}_battery_schedule_charge_soc" for device in batteries]
        bound["scheduled_charge_enable"] = [f"switch.{self.prefix}_fox_{device}_battery_schedule_charge_enable" for device in batteries]
        bound["charge_rate"] = [f"number.{self.prefix}_fox_{device}_battery_schedule_charge_power" for device in batteries]
        bound["scheduled_discharge_enable"] = [f"switch.{self.prefix}_fox_{device}_battery_schedule_discharge_enable" for device in batteries]
        bound["discharge_target_soc"] = [f"number.{self.prefix}_fox_{device}_battery_schedule_discharge_soc" for device in batteries]
        bound["discharge_start_time"] = [f"select.{self.prefix}_fox_{device}_battery_schedule_discharge_start_time" for device in batteries]
        bound["discharge_end_time"] = [f"select.{self.prefix}_fox_{device}_battery_schedule_discharge_end_time" for device in batteries]
        bound["discharge_rate"] = [f"number.{self.prefix}_fox_{device}_battery_schedule_discharge_power" for device in batteries]
        bound["battery_temperature"] = [f"sensor.{self.prefix}_fox_{device}_battemperature" for device in batteries]
        bound["inverter_limit"] = [f"sensor.{self.prefix}_fox_{device}_inverter_capacity" for device in batteries]
        bound["battery_scaling"] = [f"sensor.{self.prefix}_fox_{device}_battery_soh" for device in batteries]
        bound["schedule_write_button"] = [f"switch.{self.prefix}_fox_{device}_battery_schedule_charge_write" for device in batteries]
        bound["export_limit"] = [f"number.{self.prefix}_fox_{device}_setting_exportlimit" if hasExportLimit.get(device, False) else 99999 for device in batteries]

        if len(batteries):
            bound["battery_temperature_history"] = f"sensor.{self.prefix}_fox_{batteries[0]}_battemperature"
        return bound

    def check_automatic_config(self, slots):
        """
        Compare _legacy_bindings() with live args for the slots discovery gave Fox's inverters; log and return one line per difference.

        Called by the coordinator after a configure pass that wrote one of this component's slots. Legacy entry i is the
        device _driven_serials()[i], found in discovery_slot_map() by its device_id (slots, the coordinator's per-record
        list, is accepted for the interface and not needed). A device with no slot that is not on standby is one Warn line.
        Per-inverter settings are compared at that slot; SITE_SETTINGS and scalars directly; num_inverters not at all, nor
        pv_today and pv_power when fox_automatic_ignore_pv leaves them to apps.yaml. A summed setting is compared by content,
        since order does not change a sum: each entity the legacy list counts must be in the live list, zero stand-ins
        ignored, and one the live list holds twice is counted twice. Further live entries - the user's extras, another
        source's inverters, PV-only devices the previous rule left out - are not differences. With no Warn it logs once
        that the two match. An export_limit apps.yaml gives a slot is the user's (FOX_KEEP_USER_SETTINGS), so while args
        hold a value there it is one Info line giving that value, rather than a Warn.

        Threading contract, as GE Cloud's and GivTCP's: synchronous, no I/O, takes no lock of its own, never calls
        refresh_discovery() or allow_automatic_config(), changes no configuration and no health, and never raises - a
        failure is one Info line and gives []. Each distinct line is logged once per process.
        """
        try:
            return self._check_automatic_config()
        except Exception as e:
            self._log_check_once("Info: Fox API: could not compare the discovery configuration with the previous automatic configuration: {}".format(e))
            return []

    def _log_check_once(self, line):
        """Log one check_automatic_config() line the first time it is seen in this process."""
        if line not in self.automatic_check_logged:
            self.automatic_check_logged.add(line)
            self.log(line)

    def _warn_check(self, warnings, line):
        """Keep and log (once) one check_automatic_config() Warn line."""
        warnings.append(line)
        self._log_check_once(line)

    def _check_manual_fox_slots(self, warnings, slot_of, slots, args):
        """
        Warn about each slot configured by hand as a Fox inverter beside the Fox Cloud inverters discovery configures.

        A slot left over from the Fox Modbus template (inverter_type FoxESS) is kept as a manual slot, and its entities
        never name the serial, so discovery cannot tell it is the same inverter; the previous automatic configuration
        overwrote it. Counted twice and driven twice, it needs removing from apps.yaml. Keep this warning when the rest of
        the checker is retired.
        """
        if not slots:
            return
        discovered = set(slot_of.values())
        types = args.get("inverter_type")
        for slot, inverter_type in enumerate(types if isinstance(types, (list, tuple)) else [types]):
            if slot not in discovered and isinstance(inverter_type, str) and inverter_type.strip().lower() in FOX_INVERTER_TYPES:
                self._warn_check(
                    warnings,
                    "Warn: Fox API: inverter slot {} is configured by hand as {} beside the Fox Cloud inverter(s) discovery configures - if it is the same inverter, remove that slot from apps.yaml, or it is counted and driven twice".format(
                        slot, inverter_type
                    ),
                )

    def _check_automatic_config(self):
        """The body of check_automatic_config(), which catches anything it raises."""
        legacy = self._legacy_bindings()
        if not legacy:
            return []
        slot_of = self.discovery_slot_map()
        standby = {entry.get("device_id") for entry in self.discovery_standby()}
        skipped = {"num_inverters"} | ({"pv_today", "pv_power"} if self.automatic_ignore_pv else set())
        args = self.base.args
        warnings = []
        slots = {}
        for index, serial in enumerate(self._driven_serials()):
            device_id = "fox:{}".format(serial)
            if device_id in slot_of:
                slots[index] = slot_of[device_id]
            elif device_id not in standby:
                self._warn_check(warnings, "Warn: Fox API: discovery gave inverter {} no slot, the previous automatic configuration would configure it".format(serial))

        self._check_manual_fox_slots(warnings, slot_of, slots, args)

        for setting, value in legacy.items():
            if setting in skipped:
                continue
            live = args.get(setting)
            if setting in SUMMED_SETTINGS:
                live_list = list(live) if isinstance(live, (list, tuple)) else ([] if live is None else [live])
                counted = [entry for entry in (value if isinstance(value, list) else [value]) if isinstance(entry, str)]
                missing = [entry for entry in counted if entry not in live_list]
                if missing:
                    self._warn_check(warnings, "Warn: Fox API: discovery set {} to {}, the previous automatic configuration would also count {}".format(setting, live_list, missing))
                for entry in sorted({entry for entry in counted if live_list.count(entry) > 1}):
                    self._warn_check(warnings, "Warn: Fox API: discovery lists {} {} times in {} - counted twice".format(entry, live_list.count(entry), setting))
            elif setting in SITE_SETTINGS or not isinstance(value, list):
                if live != value:
                    self._warn_check(warnings, "Warn: Fox API: discovery set {} to {}, the previous automatic configuration would set {}".format(setting, live, value))
            else:
                for index, slot in sorted(slots.items()):
                    if setting in FOX_KEEP_USER_SETTINGS:
                        user_value = self.apps_yaml_value(setting)
                        # A single value is the user's for every inverter, a list is per slot
                        user = user_value if user_value is not None and not isinstance(user_value, (list, tuple)) else slot_value(user_value, slot)
                        # The value in force at this slot: a single one left whole in args counts for every slot, one that has gone is compared like any other setting
                        kept = live if live is not None and not isinstance(live, (list, tuple)) else slot_value(live, slot)
                        if user is not None and kept is not None:
                            self._log_check_once("Info: Fox API: {}[{}] keeps your apps.yaml value {}".format(setting, slot, kept))
                            continue
                    expected = slot_value(value, index)
                    actual = slot_value(live, slot)
                    if actual != expected:
                        self._warn_check(warnings, "Warn: Fox API: discovery set {}[{}] to {}, the previous automatic configuration would set {}".format(setting, slot, actual, expected))

        if not warnings:
            self._log_check_once("Fox API: discovery configuration matches the previous automatic configuration")
        return warnings

    @staticmethod
    def _device_setting(settings, name):
        """
        The device's setting entry called name, or None. Matched case-insensitively, as
        _legacy_bindings() matches ExportLimit when it sets hasExportLimit.
        """
        for key, entry in settings.items():
            if str(key).lower() == name.lower():
                return entry if isinstance(entry, dict) else {}
        return None

    @staticmethod
    def _setting_number(entry):
        """A setting entry's value when it is a number of watts Fox reports (not negative, not a bool), else None."""
        value = (entry or {}).get("value")
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
            return value
        return None

    def _fox_entity(self, serial, entity_domain, suffix, access="r", **extra):
        """
        One discovery descriptor for an entity Fox publishes for this device, its id formed exactly as
        _legacy_bindings() forms its per-device list element (f"<domain>.{self.prefix}_fox_{sn.lower()}_<suffix>").
        extra holds descriptor fields (domain, format, unit, invert).
        """
        return dict({"entity_id": f"{entity_domain}.{self.prefix}_fox_{serial.lower()}_{suffix}", "access": access}, **extra)

    def _discovery_pv_entities(self, serial, has_pv, third_party):
        """
        pv_today and pv_power for one device, as _legacy_bindings() binds them for it: the device's own
        PV sensors when it has PV, otherwise a metered third-party generator's, otherwise 0 - the [0]
        stand-in _legacy_bindings() sets when nothing on the site has PV.

        fox_automatic_ignore_pv is the user's opt-out, not a fact about the device, so it does not
        remove them (spec D11); the coordinator applies it.
        """
        if has_pv:
            return {"pv_today": self._fox_entity(serial, "sensor", "pvenergytotal_today"), "pv_power": self._fox_entity(serial, "sensor", "pvpower")}
        if third_party:
            return {"pv_today": self._fox_entity(serial, "sensor", "feedin2"), "pv_power": self._fox_entity(serial, "sensor", "meterpower2")}
        return {"pv_today": {"value": 0, "access": "r"}, "pv_power": {"value": 0, "access": "r"}}

    def _discovery_extra_entities(self, serial, has_pv, third_party):
        """
        The record's extra_entities for one driven device: its metered third-party generator's pv_today and pv_power when
        the device also has PV of its own, else None.

        _legacy_bindings() sums both for such a device - its own PV and the generator - but a record binds one entity per
        setting, and entities holds the device's own PV (_discovery_pv_entities()). The generator goes here, and the
        coordinator adds it to the summed lists wherever the device has a slot. A device whose only generation is the
        third-party one already has it in entities.
        """
        if not (has_pv and third_party):
            return None
        return {"pv_today": [self._fox_entity(serial, "sensor", "feedin2")], "pv_power": [self._fox_entity(serial, "sensor", "meterpower2")]}

    def _discovery_entities(self, serial, has_pv, third_party, has_export_limit, first):
        """
        The discovery record's entities for one inverter Fox drives: one descriptor per setting
        _legacy_bindings() binds for it, each entity id formed as _legacy_bindings() forms it (see
        _fox_entity()), so the agreement tests that compare the record with _legacy_bindings() pin the two together.

        access is "rw" for the settings Predbat writes (the schedule, reserve and the write
        button) and "r" for what it only reads. grid_power_invert becomes invert on grid_power.
        export_limit is _legacy_bindings()'s 99999 ("no cap") stand-in when the device has no
        ExportLimit setting. PV is _discovery_pv_entities().

        battery_temperature_history is a single site-wide entity _legacy_bindings() binds to the
        first driven device's sensor, so only that device's record (first) carries it (spec D15).
        """
        time_select = {"domain": "select", "format": "HH:MM:SS"}
        entities = {
            "load_today": self._fox_entity(serial, "sensor", "loads"),
            "import_today": self._fox_entity(serial, "sensor", "gridconsumption"),
            "export_today": self._fox_entity(serial, "sensor", "feedin"),
            "battery_rate_max": self._fox_entity(serial, "sensor", "battery_rate_max"),
            "battery_power": self._fox_entity(serial, "sensor", "invbatpower"),
            "grid_power": self._fox_entity(serial, "sensor", "meterpower", invert=True),
            "load_power": self._fox_entity(serial, "sensor", "loadspower"),
            "soc_percent": self._fox_entity(serial, "sensor", "soc", unit="%"),
            "soc_max": self._fox_entity(serial, "sensor", "battery_capacity"),
            "reserve": self._fox_entity(serial, "number", "battery_schedule_reserve", "rw"),
            "battery_min_soc": self._fox_entity(serial, "sensor", "battery_reserve_min"),
            "charge_start_time": self._fox_entity(serial, "select", "battery_schedule_charge_start_time", "rw", **time_select),
            "charge_end_time": self._fox_entity(serial, "select", "battery_schedule_charge_end_time", "rw", **time_select),
            "charge_limit": self._fox_entity(serial, "number", "battery_schedule_charge_soc", "rw"),
            "scheduled_charge_enable": self._fox_entity(serial, "switch", "battery_schedule_charge_enable", "rw"),
            "charge_rate": self._fox_entity(serial, "number", "battery_schedule_charge_power", "rw", unit="W"),
            "scheduled_discharge_enable": self._fox_entity(serial, "switch", "battery_schedule_discharge_enable", "rw"),
            "discharge_target_soc": self._fox_entity(serial, "number", "battery_schedule_discharge_soc", "rw"),
            "discharge_start_time": self._fox_entity(serial, "select", "battery_schedule_discharge_start_time", "rw", **time_select),
            "discharge_end_time": self._fox_entity(serial, "select", "battery_schedule_discharge_end_time", "rw", **time_select),
            "discharge_rate": self._fox_entity(serial, "number", "battery_schedule_discharge_power", "rw", unit="W"),
            "battery_temperature": self._fox_entity(serial, "sensor", "battemperature"),
            "inverter_limit": self._fox_entity(serial, "sensor", "inverter_capacity"),
            "battery_scaling": self._fox_entity(serial, "sensor", "battery_soh"),
            "schedule_write_button": self._fox_entity(serial, "switch", "battery_schedule_charge_write", "rw"),
            "export_limit": self._fox_entity(serial, "number", "setting_exportlimit") if has_export_limit else {"value": 99999, "access": "r"},
        }
        entities.update(self._discovery_pv_entities(serial, has_pv, third_party))
        if first:
            entities["battery_temperature_history"] = self._fox_entity(serial, "sensor", "battemperature")
        return entities

    @staticmethod
    def _drives(detail):
        """Whether Predbat drives a device with this detail: hasBattery, function.scheduler and a positive numeric capacity - the devices the previous automatic configuration counted as inverters."""
        detail = detail or {}
        capacity = detail.get("capacity", 0)
        return bool(detail.get("hasBattery", False)) and bool((detail.get("function") or {}).get("scheduler", False)) and isinstance(capacity, (int, float)) and capacity > 0

    def _device_serials(self):
        """Every device serial in device_list, in order."""
        return [device["deviceSN"] for device in self.device_list if device.get("deviceSN")]

    def _driven_serials(self):
        """The serials of the devices Predbat drives, as device_list gives them, in device_list order: those build_discovery() reports with inverter_type FoxCloud."""
        return [device["deviceSN"] for device in self.device_list if device.get("deviceSN") and self._drives(self.device_detail.get(device["deviceSN"]))]

    def build_discovery(self):
        """
        Describe the discovered Fox devices for the discovery catalogue.

        Reads only what Fox's run() already gathers - self.device_list, self.device_detail
        and self.device_settings - so this adds no API calls and cannot change what Fox does.
        Reporting is independent of self.automatic: the catalogue records what hardware is there,
        not whether this component wired apps.yaml to it, which is what the report's own
        "automatic" flag is for.

        functions says what a device physically has ("solar", "battery"); inverter_type says
        whether Predbat would drive it. inverter_type is "FoxCloud" - the INVERTER_DEF key
        _legacy_bindings() itself binds - on exactly the devices _legacy_bindings() counts as
        inverters: hasBattery AND function.scheduler AND a positive capacity. Any other device,
        a PV-only one or a battery _legacy_bindings() refuses (no scheduler, say), carries no
        inverter_type but still shows its battery in functions, which is precisely what a dump
        from an install whose auto-config fails needs to show. That predicate is _drives(), shared
        with _driven_serials(); a test pins it to the previous automatic configuration's own
        (_legacy_bindings()).

        Only a driven device carries capabilities (FOX_CAPABILITIES, the FoxCloud row's behaviour)
        and its full entities (what _legacy_bindings() binds for it - see _discovery_entities()).
        _legacy_bindings() builds its per-device lists over the driven devices in device_list
        order, so the Nth driven record here is index N of those lists. A PV-only device (hasPV,
        no battery - the devices _legacy_bindings() takes as PV sources) carries just its
        pv_power and pv_today (spec D12), so its generation is not lost when the coordinator
        configures from records. Any other device - a battery _legacy_bindings() refuses, or one
        whose detail has not been read yet - claims no entities.

        A third-party generator this inverter meters is topology, not something the inverter can
        do, so it is a flag. On a driven device that also has PV of its own, the generator's entities
        are its extra_entities (_discovery_extra_entities()), so they are still counted.

        hybrid comes from the device detail's deviceType and productType (fox_model_hybrid()): False
        for the AC-coupled AC1/AC3 range, True for the H1/H3/KH hybrids, left out otherwise or when
        the two disagree. Both are static device detail, kept through a failed detail read, so the
        value does not move between polls. The discovery coordinator sets inverter_hybrid from it.

        ratings are figures the device reports, keyed by Predbat setting name. inverter_limit goes
        through capacity_watts(), never capacity * 1000: Fox reports a fractional-kW model's capacity
        truncated (a KH10.5 says 10, an H1-3.7 says 3), and capacity_watts() is what restores the fraction. For a
        battery device that is also the value of the _inverter_capacity sensor publish_data()
        publishes; for a PV-only device publish_data() sets that sensor to 0, while the catalogue
        still reports the device's own rating. export_limit and import_limit are the ExportLimit
        and ImportLimit settings' configured values in W, when the device has the setting and it
        holds a number.

        stationName, stationID and moduleSN are deliberately not reported. stationName is
        user-authored free text that can hold a street address (get_device_list()'s own sample
        holds one), and the info container's guards - a length cap and no "@" - would let an
        address straight into a debug dump users post publicly. Neither identifier describes the
        hardware; a station ID, if one is ever wanted, belongs in account_ids, the container for
        account and site identifiers.

        No battery capacity is reported. A real batteryList mixes control units that carry no
        capacity (bcu, ivu) with bmu entries carrying one in Wh, and the per-entry figures cannot
        be trusted on their own (GH#4919): an AIO ESS reports its one pack as four bmu entries,
        each claiming the whole pack and all carrying the inverter's own serial, so their sum is
        4x the truth. battery_capacity_wh() corrects for that signature when publishing soc_max.
        Two ratings are reported instead, named for what the API returned rather than as the
        spec's "modules", since the vendor figures are known to be wrong:
        battery_capacity_entries, how many entries carry a capacity, and
        battery_capacity_serials, how many distinct batterySN those entries carry. A healthy
        four-module stack reports four and four; four entries against one serial is the GH#4919
        signature. Neither len(batteryList) nor the entry count alone can tell them apart - each
        reads the same for the bug as for that healthy stack. Deliberately not gated on hasBattery:
        a battery list on a device that says it has no battery is itself worth seeing.

        Returns None when nothing has been discovered yet, which refresh_discovery() treats as
        "nothing to report, ask again next cycle".
        """
        if not self.device_list:
            return None

        inverters = []
        driven_count = 0
        for device in self.device_list:
            serial = device.get("deviceSN")
            if not serial:
                continue
            detail = self.device_detail.get(serial, {}) or {}
            has_battery = bool(detail.get("hasBattery", False))
            has_pv = bool(detail.get("hasPV", False))
            third_party = bool(detail.get("thirdPartyGen", False))

            functions = []
            if has_pv:
                functions.append("solar")
            if has_battery:
                functions.append("battery")

            flags = []
            if third_party:
                flags.append("third_party_gen")

            info = {}
            device_type = detail.get("deviceType")
            if device_type:
                info["model"] = str(device_type)
            product_type = detail.get("productType")
            if product_type:
                info["product_type"] = str(product_type)
            # Fox reports a firmware version per board; info takes only strings, so they are
            # flattened into one, board names in sorted order - as GE Cloud's
            # _device_info_and_ratings() does with its firmware_version dict
            boards = [(board, detail.get(board + "Version")) for board in ("manager", "master", "slave")]
            firmware = " ".join("{} {}".format(board, version.strip()) for board, version in boards if isinstance(version, str) and version.strip())
            if firmware:
                info["firmware"] = firmware

            # capacity_watts() multiplies the raw field, so only a positive number reaches it -
            # the same test drives_it applies below. Anything else drops the rating, not the report.
            capacity = detail.get("capacity", 0)
            capacity_is_rating = isinstance(capacity, (int, float)) and capacity > 0
            ratings = {}
            if capacity_is_rating:
                ratings["inverter_limit"] = self.capacity_watts(detail)
            settings = self.device_settings.get(serial, {}) or {}
            export_setting = self._device_setting(settings, "ExportLimit")
            for rating, entry in (("export_limit", export_setting), ("import_limit", self._device_setting(settings, "ImportLimit"))):
                value = self._setting_number(entry)
                if value is not None:
                    ratings[rating] = value
            battery_list = detail.get("batteryList") or []
            summed = [entry for entry in battery_list if isinstance(entry, dict) and "capacity" in entry] if isinstance(battery_list, list) else []
            if summed:
                ratings["battery_capacity_entries"] = len(summed)
                ratings["battery_capacity_serials"] = len({entry.get("batterySN") for entry in summed if entry.get("batterySN")})

            # _drives() is the one test of which devices are inverters Predbat drives, shared with
            # _driven_serials(); test_fox_build_discovery_sets_inverter_type_only_where_automatic_config_would
            # keeps it in step with the previous automatic configuration's own (_legacy_bindings())
            drives_it = self._drives(detail)
            entities = None
            extra_entities = None
            if drives_it:
                entities = self._discovery_entities(serial, has_pv, third_party, export_setting is not None, driven_count == 0)
                extra_entities = self._discovery_extra_entities(serial, has_pv, third_party)
                driven_count += 1
            elif has_pv and not has_battery:
                entities = self._discovery_pv_entities(serial, has_pv, third_party)

            inverters.append(
                inverter_record(
                    "fox:{}".format(serial),
                    connection="cloud",
                    inverter_type="FoxCloud" if drives_it else None,
                    composition="direct",
                    hybrid=fox_model_hybrid(detail),
                    functions=functions,
                    capabilities=FOX_CAPABILITIES if drives_it else None,
                    flags=flags,
                    hardware_ids={"serial": serial},
                    info=info,
                    ratings=ratings,
                    entities=entities,
                    extra_entities=extra_entities,
                )
            )

        return {"automatic": self.automatic, "inverters": inverters}


async def test_write_schedule(sn, api_key, token_hash, token_expires, supabase_url, supabase_key, user_id):  # pragma: no cover
    """
    Write a hardcoded test schedule to the Fox API and read it back to verify
    """
    if supabase_url:
        os.environ["SUPABASE_URL"] = supabase_url
    if supabase_key:
        os.environ["SUPABASE_KEY"] = supabase_key

    schedule = [
        {"endHour": 20, "fdPwr": 7000, "minSocOnGrid": 10, "workMode": "ForceDischarge", "fdSoc": 10, "enable": 1, "startHour": 20, "maxSoc": 100, "startMinute": 16, "endMinute": 30},  # 20:16 - 20:30
    ]

    mock_base = MockBase()
    if user_id:
        mock_base.args["user_id"] = user_id

    arg_dict = {"key": api_key or "", "automatic": False}
    if token_hash or supabase_url:
        arg_dict["auth_method"] = "oauth"
        arg_dict["token_hash"] = token_hash
        arg_dict["token_expires_at"] = token_expires
    fox_api = FoxAPI(mock_base, **arg_dict)

    # Discover devices if no SN provided
    devices = await fox_api.get_device_list()
    if not devices:
        print("No devices found")
        return
    serial = sn if sn else devices[0].get("deviceSN")
    print(f"Using device SN: {serial}")

    # Fetch device detail so hasBattery check passes
    await fox_api.get_device_detail(serial)

    # Initial read back to check connectivity
    read_back_original = await fox_api.get_scheduler(serial, checkBattery=False) or {}

    # Write the schedule
    print(f"Writing schedule:\n{json.dumps(schedule, indent=2)}")
    schedule = validate_schedule(schedule, 10, 7000, fox_api.device_scheduler_count.get(serial, 0))
    write_ok = await fox_api.set_scheduler(serial, schedule)
    print(f"Write result: {write_ok}")

    # Read back and print
    print("Reading back schedule...")
    read_back = await fox_api.get_scheduler(serial, checkBattery=False) or {}
    read_back_groups = read_back.get("groups", [])
    print(f"Read back schedule:\n{json.dumps(read_back, indent=2)}")

    # Compare written schedule against read-back groups. Argument order matters:
    # schedules_are_equal only walks schedule2's keys, so read_back_groups (which carries the
    # extra exportLimit/importLimit/pvLimit/reactivePower fields a read adds) must be schedule1
    # here - matching how set_scheduler() itself calls it - or those extra fields falsely report
    # a mismatch just because "schedule" (Predbat's own canonical group shape) never carries them.
    from datetime import datetime as _dt

    match = schedules_are_equal(_dt.now(), read_back_groups, schedule)
    print(f"Schedule match: {match}")
    if not match:
        print("WARNING: Written schedule does not match read-back schedule")
        print_schedule_diff("written", schedule, "read-back", read_back_groups)

    # Final put back original
    await fox_api.set_scheduler(serial, read_back_original.get("groups", []))

    print("Done")


async def test_fox_api(sn, api_key, token_hash, token_expires, supabase_url, supabase_key, user_id):  # pragma: no cover
    """
    Run a test
    """
    # Set supabase env vars before constructing FoxAPI so OAuthMixin can find them
    if supabase_url:
        os.environ["SUPABASE_URL"] = supabase_url
    if supabase_key:
        os.environ["SUPABASE_KEY"] = supabase_key

    if api_key:
        print(f"Testing Fox API with api-key: {api_key[:10]}...")
    else:
        print("Testing Fox API with OAuth token-hash...")

    # Create a mock base object
    mock_base = MockBase()
    if user_id:
        mock_base.args["user_id"] = user_id

    arg_dict = {"key": api_key or "", "automatic": True}
    if token_hash or supabase_url:
        arg_dict["auth_method"] = "oauth"
        arg_dict["token_hash"] = token_hash
        arg_dict["token_expires_at"] = token_expires
    fox_api = FoxAPI(mock_base, **arg_dict)

    # Call run() once
    print("Calling run() once...")
    await fox_api.run(seconds=0, first=True)
    print("Run completed successfully")


# Fox credentials as they appear in apps.yaml, mapped to the command line fields they stand in
# for, so --config can supply them instead. Written out by hand rather than read from
# COMPONENT_LIST: components.py pulls predbat in behind it, and fox.py is imported by components
# itself. test_fox_cli_credential_keys_match_component keeps this in step with what the component
# actually declares.
FOX_CLI_CREDENTIAL_KEYS = {
    "api_key": "fox_key",
    "token_hash": "fox_token_hash",
    "token_expires": "fox_token_expires_at",
    "serial": "fox_inverter_sn",
}

# The OAuth refresh settings, which are not Fox component args: oauth_mixin reads
# SUPABASE_URL/SUPABASE_KEY from the environment and user_id from base.args. Without them an
# OAuth run cannot refresh its token and every request comes back 401, so --config reads them
# too rather than making the caller export environment variables alongside the file.
FOX_CLI_OAUTH_KEYS = {
    "user_id": "user_id",
    "supabase_url": "supabase_url",
    "supabase_key": "supabase_key",
}


def merge_fox_credentials(cli, config, report=False):
    """
    Fill in any Fox credential not given on the command line from an apps.yaml-format config

    An explicit command line value always wins, so a one-off run against a different key or
    inverter does not mean editing apps.yaml.

    A config carrying both an API key and an OAuth token hash is ambiguous, so fox_auth_method
    decides - the same field the component itself uses to pick between them. With neither
    declared, whatever is present is used, preferring the key (the component's own default).

    With report=True, returns (merged, used) where used lists the config keys actually taken, so
    the caller can show them - a key the CLI does not look for otherwise fails silently, with a
    401 several lines later as its only symptom.
    """
    merged = dict(cli)
    used = []

    auth_method = config.get("fox_auth_method")
    skip = set()
    if auth_method == "oauth":
        skip.add("api_key")
    elif auth_method == "api_key":
        skip.add("token_hash")
        skip.add("token_expires")
    elif config.get("fox_key") and config.get("fox_token_hash"):
        skip.add("token_hash")
        skip.add("token_expires")

    for mapping in (FOX_CLI_CREDENTIAL_KEYS, FOX_CLI_OAUTH_KEYS):
        for cli_name, config_key in mapping.items():
            if merged.get(cli_name) or cli_name in skip:
                continue
            value = config.get(config_key)
            # fox_inverter_sn is "string|string_list" in APPS_SCHEMA, but the CLI drives one device
            if isinstance(value, list):
                value = value[0] if value else None
            if value:
                merged[cli_name] = value
                used.append(config_key)

    if report:
        return merged, used
    return merged


async def _await_schedule(fox_api, serial, expected, timeout=90, interval=5):  # pragma: no cover
    """
    Read the scheduler back until it agrees with expected, or the timeout runs out

    The Fox scheduler read is eventually consistent - see SCHEDULER_READ_STALE_SECONDS. Reading
    once, straight after a write, reported a Feedin write as rejected when it had in fact landed:
    the read 3s after the write still returned the old schedule, and 18s after it returned Feedin.

    Returns (groups, matched, seconds_waited). Argument order into schedules_are_equal matters: it
    only walks schedule2's keys, so the read-back - which carries the extra
    exportLimit/importLimit/pvLimit/reactivePower fields a read adds - must be schedule1, the same
    way set_scheduler calls it.
    """
    started = time.time()
    groups = []
    while True:
        read_back = await fox_api.get_scheduler(serial, checkBattery=False) or {}
        groups = read_back.get("groups", [])
        waited = int(time.time() - started)
        if schedules_are_equal(datetime.now(), groups, expected):
            return groups, True, waited
        if waited >= timeout:
            return groups, False, waited
        print(f"  ...read has not caught up after {waited}s, retrying in {interval}s")
        await asyncio.sleep(interval)


async def test_feedin_schedule(sn, api_key, token_hash, token_expires, supabase_url, supabase_key, user_id, hold_seconds=180):  # pragma: no cover
    """
    Live-test the Feed-in First (freeze export) schedule against a real inverter

    Reads the current schedule, writes the schedule a freeze export produces, reads it back to
    confirm the inverter really accepted the Feedin work mode, holds it long enough to watch what
    the battery does, then puts the original schedule back.

    The read-back is the point: OPTIONS_WORK_MODE listing "Feedin" only says the enum knows the
    value, not that the scheduler endpoint accepts it in a written slot (#5022). The hold is the
    other half - Feed-in First is not an exact SoC hold on this hardware, PV above the export
    limit still charges the battery, so what to look for is invBatPower near zero while the
    feed-in power tracks PV minus load, not a dead flat battery.

    The original schedule is restored in a finally block, so a failure part way through - or
    Ctrl-C during the hold - still puts the inverter back as it was.
    """
    if supabase_url:
        os.environ["SUPABASE_URL"] = supabase_url
    if supabase_key:
        os.environ["SUPABASE_KEY"] = supabase_key

    mock_base = MockBase()
    if user_id:
        mock_base.args["user_id"] = user_id

    arg_dict = {"key": api_key or "", "automatic": False}
    if token_hash or supabase_url:
        arg_dict["auth_method"] = "oauth"
        arg_dict["token_hash"] = token_hash
        arg_dict["token_expires_at"] = token_expires
    fox_api = FoxAPI(mock_base, **arg_dict)

    devices = await fox_api.get_device_list()
    if not devices:
        print("No devices found")
        return
    serial = sn if sn else devices[0].get("deviceSN")
    print(f"Using device SN: {serial}")

    await fox_api.get_device_detail(serial)

    # Reading the scheduler is also what populates fdpwr_max/fdsoc_min/device_scheduler_count,
    # so the schedule below is built from the device's real limits rather than guesses
    original = await fox_api.get_scheduler(serial, checkBattery=False) or {}
    original_groups = original.get("groups", [])
    print(f"Original schedule ({len(original_groups)} groups):\n{json.dumps(original_groups, indent=2)}")
    if not original_groups:
        print("WARNING: no original schedule read back - restore will disable the scheduler instead")

    fdPwr_max = fox_api.fdpwr_max.get(serial, 8000)
    reserve = fox_api.fdsoc_min.get(serial, 10)
    slot_count = fox_api.device_scheduler_count.get(serial, 0)
    print(f"Device limits: fdPwr_max={fdPwr_max} fdsoc_min={reserve} slots={slot_count}")

    # Drive the real inference rather than hand-building a Feedin payload: this is exactly the
    # state Predbat leaves behind for a freeze export - charge rate held at 0 by execute.py while
    # the export rate is reset to maximum - so a failure here is a failure of the shipped path.
    fox_api.local_schedule[serial] = {
        "reserve": reserve,
        "charge": {"enable": 0, "start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "power": 0},
        "discharge": {"enable": 0, "start_time": "00:00:00", "end_time": "00:00:00", "soc": reserve, "power": fdPwr_max},
    }
    freeze = fox_api.freeze_export_requested(serial)
    print(f"freeze_export_requested -> {freeze}")
    if not freeze:
        print("ERROR: the freeze export signature was not recognised - aborting without writing anything")
        return

    schedule = validate_schedule([], reserve, fdPwr_max, slot_count, baseline_work_mode="Feedin")
    print(f"Writing Feed-in First schedule:\n{json.dumps(schedule, indent=2)}")

    try:
        write_ok = await fox_api.set_scheduler(serial, schedule)
        print(f"Write result: {write_ok}")

        read_back_groups, match, waited = await _await_schedule(fox_api, serial, schedule)
        print(f"Read back schedule after {waited}s:\n{json.dumps(read_back_groups, indent=2)}")
        print(f"Schedule match: {match}")
        if not match:
            print("WARNING: written schedule does not match read-back schedule")
            print_schedule_diff("written", schedule, "read-back", read_back_groups)

        # The mode surviving the round trip is the claim being tested - an inverter that quietly
        # substituted SelfUse would look like a working write everywhere else
        modes = [group.get("workMode") for group in read_back_groups if group.get("enable", 1)]
        if "Feedin" in modes:
            print(f"PASS: the inverter accepted Feedin - enabled slot modes are {modes}")
        else:
            print(f"FAIL: Feedin did not survive the write - enabled slot modes are {modes}")

        if hold_seconds > 0:
            print(f"\nHolding Feed-in First for {hold_seconds}s - watch invBatPower (want it near zero) against pvPower and feedinPower")
            print("Press Ctrl-C to restore the original schedule early\n")
            deadline = time.time() + hold_seconds
            while time.time() < deadline:
                await fox_api.get_real_time_data(serial)
                values = fox_api.device_values.get(serial, {})

                def reading(name):
                    """Look a real-time variable up regardless of the casing the API returned."""
                    for key, item in values.items():
                        if key.lower() == name.lower():
                            return "{}{}".format(item.get("value"), item.get("unit", ""))
                    return "?"

                print(
                    "  {}  SoC={}  battery={}  pv={}  feed-in={}  meter={}".format(
                        datetime.now().strftime("%H:%M:%S"),
                        reading("SoC"),
                        reading("invBatPower"),
                        reading("pvPower"),
                        reading("feedinPower"),
                        reading("meterPower"),
                    )
                )
                await asyncio.sleep(min(30, max(1, deadline - time.time())))
    except KeyboardInterrupt:
        print("\nInterrupted - restoring the original schedule")
    finally:
        print("\nRestoring original schedule...")
        # set_scheduler skips a write whose schedule matches its cache, and the cache can hold
        # anything by now - including a stale read of the pre-write schedule, which is exactly
        # what silently skipped the restore and left an inverter in Feedin. A restore must always
        # write, so drop what the cache believes first.
        fox_api.device_scheduler.pop(serial, None)
        fox_api.scheduler_written_groups.pop(serial, None)
        fox_api.scheduler_write_time.pop(serial, None)
        restore_ok = await fox_api.set_scheduler(serial, original_groups)
        restored_groups, back, waited = await _await_schedule(fox_api, serial, original_groups)
        print(f"Restore write result: {restore_ok}, schedule back to original after {waited}s: {back}")
        if not back:
            print("WARNING: the original schedule was NOT restored - check the inverter")
            print_schedule_diff("original", original_groups, "now", restored_groups)

    print("Done")


async def restore_selfuse_schedule(sn, api_key, token_hash, token_expires, supabase_url, supabase_key, user_id):  # pragma: no cover
    """
    Write a plain all-day Self Use schedule, to get an inverter out of a mode left behind by a test

    Recovery for the case the live test used to leave behind: a Feed-in First write that landed
    while a stale read convinced the restore it had nothing to do. Predbat rewrites the schedule
    on its next cycle anyway, so this is only needed when Predbat is not running against the
    inverter, or to put it back straight away.
    """
    if supabase_url:
        os.environ["SUPABASE_URL"] = supabase_url
    if supabase_key:
        os.environ["SUPABASE_KEY"] = supabase_key

    mock_base = MockBase()
    if user_id:
        mock_base.args["user_id"] = user_id

    arg_dict = {"key": api_key or "", "automatic": False}
    if token_hash or supabase_url:
        arg_dict["auth_method"] = "oauth"
        arg_dict["token_hash"] = token_hash
        arg_dict["token_expires_at"] = token_expires
    fox_api = FoxAPI(mock_base, **arg_dict)

    devices = await fox_api.get_device_list()
    if not devices:
        print("No devices found")
        return
    serial = sn if sn else devices[0].get("deviceSN")
    print(f"Using device SN: {serial}")

    await fox_api.get_device_detail(serial)
    current = await fox_api.get_scheduler(serial, checkBattery=False) or {}
    modes = [group.get("workMode") for group in current.get("groups", []) if group.get("enable", 1)]
    print(f"Current enabled slot modes: {modes}")

    fdPwr_max = fox_api.fdpwr_max.get(serial, 8000)
    reserve = fox_api.fdsoc_min.get(serial, 10)
    schedule = validate_schedule([], reserve, fdPwr_max, fox_api.device_scheduler_count.get(serial, 0))
    print(f"Writing Self Use schedule:\n{json.dumps(schedule, indent=2)}")

    # A restore must always write, whatever the cache believes
    fox_api.device_scheduler.pop(serial, None)
    fox_api.scheduler_written_groups.pop(serial, None)
    fox_api.scheduler_write_time.pop(serial, None)
    write_ok = await fox_api.set_scheduler(serial, schedule)
    groups, match, waited = await _await_schedule(fox_api, serial, schedule)
    modes = [group.get("workMode") for group in groups if group.get("enable", 1)]
    print(f"Write result: {write_ok}, confirmed after {waited}s: {match}, enabled slot modes now {modes}")
    if not match:
        print_schedule_diff("written", schedule, "read-back", groups)
    print("Done")


def main():  # pragma: no cover
    """
    Main function for command line execution
    """
    parser = argparse.ArgumentParser(description="Test Fox API")
    parser.add_argument("--serial", action="store", default=None, help="Fox API serial number")
    auth_group = parser.add_mutually_exclusive_group()
    auth_group.add_argument("--api-key", help="Fox API key")
    auth_group.add_argument("--token-hash", action="store", help="Fox API OAuth token hash")
    parser.add_argument(
        "--config",
        action="store",
        help="Load credentials from an apps.yaml-format file instead of passing them here, resolving !secret as Predbat does. Reads fox_key, fox_auth_method, fox_token_hash, fox_token_expires_at, fox_inverter_sn, and for an OAuth refresh supabase_url, supabase_key and user_id. Anything also given on the command line wins",
    )
    parser.add_argument("--token-expires", action="store", help="Fox API OAuth token expiry timestamp")
    parser.add_argument("--supabase-url", action="store", help="Supabase URL for OAuth token refresh")
    parser.add_argument("--supabase-key", action="store", help="Supabase anon key for OAuth token refresh")
    parser.add_argument("--user-id", action="store", help="Supabase user ID for OAuth token refresh")
    parser.add_argument("--write-schedule", action="store_true", help="Write a test schedule and read it back instead of running a full test")
    parser.add_argument("--feedin-schedule", action="store_true", help="Live-test freeze export: write the Feed-in First schedule, read it back, hold it, then restore the original")
    parser.add_argument("--restore-selfuse", action="store_true", help="Write a plain all-day Self Use schedule, to recover an inverter left in another work mode by a test")
    parser.add_argument("--hold-seconds", action="store", type=int, default=180, help="How long --feedin-schedule holds Feed-in First while reporting live power, before restoring (default 180, 0 to skip)")

    args = parser.parse_args()
    serial = args.serial
    api_key = args.api_key
    token_hash = args.token_hash
    token_expires = args.token_expires
    supabase_url = args.supabase_url
    supabase_key = args.supabase_key
    user_id = args.user_id

    if args.config:
        try:
            config, _ = load_apps_yaml(args.config)
        except (yaml.YAMLError, KeyError, OSError) as exc:
            parser.error(f"could not read Fox credentials from {args.config}: {exc}")
        cli_values = {"api_key": api_key, "token_hash": token_hash, "token_expires": token_expires, "serial": serial, "user_id": user_id, "supabase_url": supabase_url, "supabase_key": supabase_key}
        credentials, used = merge_fox_credentials(cli_values, config, report=True)
        api_key = credentials["api_key"]
        token_hash = credentials["token_hash"]
        token_expires = credentials["token_expires"]
        serial = credentials["serial"]
        user_id = credentials["user_id"]
        supabase_url = credentials["supabase_url"]
        supabase_key = credentials["supabase_key"]
        # Name what was taken: a key the CLI does not look for leaves its credential unset, and
        # the only other symptom is a 401 much further down
        print("Read from {}: {}".format(args.config, ", ".join(used) if used else "nothing - no keys the CLI looks for"))
        if token_hash and not (supabase_url and supabase_key):
            print("Warning: an OAuth token cannot be refreshed without supabase_url and supabase_key - expect 401s once it expires")

    if not api_key and not token_hash:
        parser.error("no Fox credentials: pass --api-key or --token-hash, or --config pointing at an apps.yaml holding fox_key or fox_token_hash")

    # Run the test
    if args.write_schedule:
        asyncio.run(test_write_schedule(serial, api_key, token_hash, token_expires, supabase_url, supabase_key, user_id))
    elif args.restore_selfuse:
        asyncio.run(restore_selfuse_schedule(serial, api_key, token_hash, token_expires, supabase_url, supabase_key, user_id))
    elif args.feedin_schedule:
        asyncio.run(test_feedin_schedule(serial, api_key, token_hash, token_expires, supabase_url, supabase_key, user_id, hold_seconds=args.hold_seconds))
    else:
        asyncio.run(test_fox_api(serial, api_key, token_hash, token_expires, supabase_url, supabase_key, user_id))


if __name__ == "__main__":
    main()
