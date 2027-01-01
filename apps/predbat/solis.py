# fmt: off
# pylint: disable=line-too-long
"""
Solis Cloud API integration for Predbat
Implements inverter control via Solis Cloud REST API using HMAC-SHA1 authentication
"""

import asyncio
import aiohttp
import argparse
import base64
import hashlib
import hmac
import json
import math
import re
import time
import copy
import os
import threading
import yaml
from datetime import datetime, timedelta, UTC
from predbat_metrics import record_api_call
from component_base import ComponentBase, writes
from bindings import INVERT_SETTINGS, SUMMED_SETTINGS, slot_value
from coordinator import inverter_record
from mock_base import MockBase
from oauth_mixin import OAuthMixin
from utils import load_apps_yaml


# The keys the previous automatic configuration bound with set_arg_auto(..., overwrite=False), so a value in apps.yaml won
SOLIS_LEGACY_USER_WINS = ("inverter_limit_charge", "inverter_limit_discharge")

# Settings Solis binds where an apps.yaml value wins (see bindings.desired_args()): a site's export cap is often lower than the inverter's own
SOLIS_KEEP_USER_SETTINGS = ("export_limit",)

# Every setting a Solis record can bind: SolisAPI._discovery_entities() and _discovery_pv_entities()
SOLIS_RECORD_SETTINGS = frozenset(
    {
        "battery_min_soc",
        "battery_power",
        "battery_rate_max",
        "battery_scaling",
        "battery_voltage",
        "charge_end_time",
        "charge_limit",
        "charge_rate",
        "charge_start_time",
        "discharge_end_time",
        "discharge_rate",
        "discharge_start_time",
        "discharge_target_soc",
        "export_limit",
        "export_today",
        "grid_power",
        "import_today",
        "inverter_limit",
        "inverter_limit_charge",
        "inverter_limit_discharge",
        "load_power",
        "load_today",
        "pv_power",
        "pv_today",
        "reserve",
        "scheduled_charge_enable",
        "scheduled_discharge_enable",
        "soc_percent",
    }
)


# inverter_type values, casefolded, a hand-written Solis slot may carry: the Solis Modbus templates' and Solis Cloud's own
SOLIS_INVERTER_TYPES = ("gs", "gs_fb00", "solis_rc", "soliscloud")

# API Endpoints
SOLIS_BASE_URL = "https://www.soliscloud.com:13333"
# OAuth 2.0 host (Bearer auth). Used when auth_method == "oauth". Reads/control use the same
# cid/value payload shapes as the HMAC path, but NOT the same routes — this host serves a
# different namespace, so paths are translated via SOLIS_OAUTH_ENDPOINTS below. (Design #366
# approach 1 assumed path parity here; that was verified false against the live gateway.)
SOLIS_OAUTH_BASE_URL = "https://api-oauth2.soliscloud.com"
SOLIS_READ_ENDPOINT = "/v2/api/atRead"
SOLIS_READ_BATCH_ENDPOINT = "/v2/api/atReadBatch"
SOLIS_CONTROL_ENDPOINT = "/v2/api/control"
SOLIS_INVERTER_LIST_ENDPOINT = "/v1/api/inverterList"
SOLIS_INVERTER_DETAIL_ENDPOINT = "/v1/api/inverterDetail"

# The OAuth2 gateway serves a different route namespace to the HMAC host: discovery sits under
# /api/access_data/, register reads and control under /api/control_device/. Verified against the
# live gateway 2026-07-21. The HMAC paths return an XML <ForbiddenException> on the OAuth host,
# which _execute_request mistook for an expired token, refreshing and retrying until it gave up.
SOLIS_OAUTH_ENDPOINTS = {
    SOLIS_READ_ENDPOINT: "/api/control_device/atRead",
    SOLIS_READ_BATCH_ENDPOINT: "/api/control_device/atReadBatch",
    SOLIS_CONTROL_ENDPOINT: "/api/control_device/control",
    SOLIS_INVERTER_LIST_ENDPOINT: "/api/access_data/inverterList",
    SOLIS_INVERTER_DETAIL_ENDPOINT: "/api/access_data/inverterDetail",
}

# Retry configuration
SOLIS_MAX_RETRY_TIME = 30  # seconds
SOLIS_INITIAL_RETRY_DELAY = 1  # seconds
SOLIS_REQUEST_TIMEOUT = 30  # seconds

# SolisCloud allows 200 OpenAPI requests per account per day. Once that is gone every further
# request is refused with R0000, so requests are paused rather than retried - see
# note_quota_exhausted(). One probe an hour is enough to notice the allowance coming back
# without spending a meaningful part of the next day's budget on finding out (issue #5087).
SOLIS_QUOTA_PAUSE_SECONDS = 3600

# How long an inverter's reads are held back once SolisCloud reports its datalogger offline. The
# datalogger coming back is the only thing that changes the answer, and that is a physical event on
# a timescale of minutes at best, so probing it every minute only spends the daily allowance.
SOLIS_DATALOGGER_OFFLINE_SECONDS = 900

# CID Constants (Control IDs for inverter registers)
SOLIS_CID_STORAGE_MODE = 636
SOLIS_CID_BATTERY_RESERVE_SOC = 157
SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC = 158
SOLIS_CID_BATTERY_FORCE_CHARGE_SOC = 160
SOLIS_CID_BATTERY_RECOVERY_SOC = 7229
SOLIS_CID_BATTERY_MAX_CHARGE_SOC = 7963
SOLIS_CID_BATTERY_CAPACITY = 172

# Power control CIDs
SOLIS_CID_POWER_LIMIT = 15
SOLIS_CID_MAX_OUTPUT_POWER = 376
SOLIS_CID_MAX_EXPORT_POWER = 499

# Allow export CID
SOLIS_CID_ALLOW_EXPORT = 6962

# Allow export values (inverted logic: "0" = allow, "1" = block)
SOLIS_ALLOW_EXPORT_ON = "0"  # Allow export
SOLIS_ALLOW_EXPORT_OFF = "1"  # Block export

# Battery max current CIDs
SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT = 7224
SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT = 7226

# Nominal pack voltage selection (issue #5090). Thresholds come from 30 days of battery_voltage
# history across 30 LV systems plus a full inverterDetail from 14 of them:
#  - no LV system exceeded 57.5V live, so a live reading above 60V is an HV pack;
#  - the BMS-requested charge voltage separates the LV pack classes cleanly - 53.2V on every 15S
#    pack that reported it, 56.5-58.4V on every 16S - so 55V sits in a 3.3V empty gap.
# The live voltage itself cannot be used to tell 15S from 16S: the classes overlap (a full 15S
# reaches 53.5V, a low 16S drops to 47.1V), which is why this is decided from the charge voltage.
SOLIS_HV_BATTERY_VOLTAGE = 60.0
SOLIS_LV_16S_CHARGE_VOLTAGE = 55.0
SOLIS_LV_15S_NOMINAL_VOLTAGE = 48.0
SOLIS_LV_16S_NOMINAL_VOLTAGE = 51.2

# Charge slot CIDs (base + slot_index for slots 1-6)
SOLIS_CID_CHARGE_ENABLE_BASE = 5916  # 5916-5921
SOLIS_CID_CHARGE_SOC_BASE = 5928  # 5928-5933
# Non-sequential time CIDs for charge slots 1-6
SOLIS_CID_CHARGE_TIME = [5946, 5949, 5952, 5955, 5958, 5961]
# Non-sequential current CIDs for charge slots 1-6
SOLIS_CID_CHARGE_CURRENT = [5948, 5951, 5954, 5957, 5960, 5963]

# Discharge slot CIDs (base + slot_index for slots 1-6)
SOLIS_CID_DISCHARGE_ENABLE_BASE = 5922  # 5922-5927
# Non-sequential time CIDs for discharge slots 1-6
SOLIS_CID_DISCHARGE_TIME = [5964, 5968, 5972, 5976, 5980, 5987]
# Non-sequential SOC CIDs for discharge slots 1-6
SOLIS_CID_DISCHARGE_SOC = [5965, 5969, 5973, 5977, 5981, 5984]
# Non-sequential current CIDs for discharge slots 1-6
SOLIS_CID_DISCHARGE_CURRENT = [5967, 5971, 5975, 5979, 5983, 5986]

# TOU mode CID
SOLIS_CID_TOU_V2_MODE = 6798

# Live data CIDs (frequent poll - every 5 minutes)
SOLIS_CID_CHARGE_DISCHARGE_SETTINGS = 103

SOLIS_CID_SINGLE = [
    SOLIS_CID_CHARGE_DISCHARGE_SETTINGS,
]

# Infrequent poll CIDs (settings - every 60 minutes)
SOLIS_CID_INFREQUENT = [
    # Allow export
    SOLIS_CID_ALLOW_EXPORT,
    # Storage mode
    SOLIS_CID_STORAGE_MODE,
    # Battery limits
    SOLIS_CID_BATTERY_RESERVE_SOC,
    SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC,
    SOLIS_CID_BATTERY_FORCE_CHARGE_SOC,
    SOLIS_CID_BATTERY_MAX_CHARGE_SOC,
    # Battery max currents
    SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT,
    SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT,
    # Power controls
    SOLIS_CID_POWER_LIMIT,
    SOLIS_CID_MAX_OUTPUT_POWER,
    SOLIS_CID_MAX_EXPORT_POWER,
    SOLIS_CID_BATTERY_CAPACITY,
]

# Infrequent poll CIDs that must be read one at a time. The atReadBatch endpoint returns a
# wrong value for these - CID 7229 comes back as "1" rather than the real recovery SOC, which
# a single atRead reports correctly - so batching them silently poisons the cache and the
# published entity. Polled alongside SOLIS_CID_INFREQUENT with batch=False.
SOLIS_CID_INFREQUENT_SINGLE = [
    SOLIS_CID_BATTERY_RECOVERY_SOC,
]

SOLIS_CID_LIST_TOU_V2 = [
    # Charge slot 1-6 enables
    *range(SOLIS_CID_CHARGE_ENABLE_BASE, SOLIS_CID_CHARGE_ENABLE_BASE + 6),
    # Discharge slot 1-6 enables
    *range(SOLIS_CID_DISCHARGE_ENABLE_BASE, SOLIS_CID_DISCHARGE_ENABLE_BASE + 6),
    # Charge slot 1-6 SOCs
    *range(SOLIS_CID_CHARGE_SOC_BASE, SOLIS_CID_CHARGE_SOC_BASE + 6),
    # Charge slot 1-6 times (non-sequential!)
    *SOLIS_CID_CHARGE_TIME,
    # Charge slot 1-6 currents (non-sequential!)
    *SOLIS_CID_CHARGE_CURRENT,
    # Discharge slot 1-6 times (non-sequential!)
    *SOLIS_CID_DISCHARGE_TIME,
    # Discharge slot 1-6 SOCs (non-sequential!)
    *SOLIS_CID_DISCHARGE_SOC,
    # Discharge slot 1-6 currents (non-sequential!)
    *SOLIS_CID_DISCHARGE_CURRENT,
]
# Storage mode enum, these are just labels for the bitwise combinations of the bits defined below, used for easier handling in code and UI
ENUM_OTHER = 0
ENUM_SELF_USE_NO_GRID_CHARGING = 1
ENUM_SELF_USE = 2
ENUM_FEED_IN_PRIORITY = 3
ENUM_FEED_IN_PRIORITY_NO_GRID_CHARGING = 4
ENUM_SELF_USE_HOLD = 5
SOLIS_STORAGE_MODES = {
    "Other": ENUM_OTHER,
    "Self-Use": ENUM_SELF_USE,
    "Self-Use - No Timed Charge/Discharge": ENUM_SELF_USE_NO_GRID_CHARGING,
    "Feed-in priority": ENUM_FEED_IN_PRIORITY,
    "Feed-in priority - No Timed Charge/Discharge": ENUM_FEED_IN_PRIORITY_NO_GRID_CHARGING,
    "Self-Use - No Grid Charging": ENUM_SELF_USE_HOLD,
}

# Real solis mode bits
"""
BIT Tag Number | Fault Status | Status Code
BIT00 | Self-Consumption Mode Switch | 0—Off | 1—On
BIT01 | Optimised Revenue Mode Switch | 0—Off | 1—On
BIT02 | Off-Grid Energy Storage Mode Switch | 0—Off | 1—On
BIT03 | Battery Wake-up Switch (1—Wake-up Enabled | 0—Wake-up Disabled) | 0—Off | 1—On
BIT04 | Backup Battery Mode Switch | 0—Off | 1—On
BIT05 | Allow/Disallow Battery Charging from Grid | 0—Disallowed | 1—Allowed
BIT06 | Grid Priority Mode Switch | 0—Off | 1—On
BIT07 | Nighttime Battery Over-Discharge Retention Enable Switch | 0—Off | 1—On
BIT08 | Battery Power Supply Dynamic Adjustment Enable Switch During Strong Charging | 0—Off | 1—On
BIT09 | Battery Current Correction Enable Switch | 0—Off | 1—On
BIT10 | Battery Treatment Mode | 0—Off 1—On
BIT11 | Peak-shaving mode switch 0—Off 1—On
"""

# Storage mode bit positions for bitwise operations
SOLIS_BIT_SELF_USE = 0  # Self-use mode
SOLIS_BIT_TOU_MODE = 1  # Time of use mode
SOLIS_BIT_OFF_GRID = 2  # Off-grid mode
SOLIS_BIT_BACKUP_MODE = 4  # Battery reserve/backup mode
SOLIS_BIT_GRID_CHARGING = 5  # Allow grid charging
SOLIS_BIT_FEED_IN_PRIORITY = 6  # Feed-in priority mode
SOLIS_BIT_PEAK_SHAVING = 11  # Peak-shaving mode
SOLIS_STORAGE_MODE_MAX = 0xFFFF  # CID 636 is a 16-bit register of mode bits

# Battery SOC limit numbers the component publishes: (CID, entity field, friendly name, icon)
SOLIS_SOC_LIMITS = [
    (SOLIS_CID_BATTERY_RESERVE_SOC, "reserve_soc", "Battery Reserve SOC", "mdi:battery-50"),
    (SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC, "over_discharge_soc", "Battery Over Discharge SOC", "mdi:battery-50"),
    (SOLIS_CID_BATTERY_FORCE_CHARGE_SOC, "force_charge_soc", "Battery Force Charge SOC", "mdi:battery-alert"),
    (SOLIS_CID_BATTERY_RECOVERY_SOC, "recovery_soc", "Battery Recovery SOC", "mdi:battery-50"),
    (SOLIS_CID_BATTERY_MAX_CHARGE_SOC, "max_charge_soc", "Battery Max Charge SOC", "mdi:battery"),
]

# How far below its target a charge slot that is already holding the battery may dip before it charges again.
# Without it the mode would flip between hold and charge (a CID 636 write each way) across the target boundary.
SOLIS_HOLD_HYSTERESIS = 1

# How long to wait before re-reading a register whose verify read disagreed with the write. The
# verify read is taken within about half a second of the write and a disagreement is not proof the
# write was refused - the same value verifies successfully minutes either side of one that does not
# (issue #4774) - so the read is given a chance to settle before the write is called a failure.
# Only a mismatched write pays this, so the cost is one pause per refused register per cycle.
SOLIS_VERIFY_SETTLE_SECONDS = 5

# The Demo (read-only) schedule handover is waited for by the executor thread. A fully-programmed
# V2 schedule needs a verified write per enabled slot, each of which can pay the settle pause above,
# so no fixed total fits every schedule: the wait is allowed this long without a completed step, and
# never more than the ceiling per inverter so a stuck cleanup cannot hold the main loop indefinitely.
SOLIS_READ_ONLY_RESET_STEP_SECONDS = 60
SOLIS_READ_ONLY_RESET_MAX_SECONDS = 300

# The slot-current cap's starting point when CID 7224/7226 has not been read
SOLIS_SLOT_CURRENT_DEFAULT_AMPS = 60.0

# Slot current ceiling probe (issue #5187): how far each refused probe steps down, and the lowest
# current worth trying - refusing everything down to it is not a ceiling, so the probe gives up
SOLIS_SLOT_PROBE_STEP_DOWN_AMPS = 5
# The finest step tried once 1A up has been refused - some ceilings are on a half amp (62.5A is seen)
SOLIS_SLOT_PROBE_FINE_STEP_AMPS = 0.5
SOLIS_SLOT_PROBE_MIN_AMPS = 10
# A learned ceiling is semi-static: checked again once it is this old, keeping the old one until a new probe succeeds
SOLIS_SLOT_PROBE_REFRESH_SECONDS = 24 * 60 * 60
# After a probe that learned nothing, wait this long before trying again, doubling on each further failure up to
# SOLIS_SLOT_PROBE_REFRESH_SECONDS - an inverter that never gives a verdict must not be probed every hour for good
SOLIS_SLOT_PROBE_RETRY_SECONDS = 60 * 60
# The TOU V2 flag (CID 6798) is a firmware property: a read is used, without reading again, until it is this old.
# Re-reading daily means a wrong saved value, or a firmware upgrade, corrects itself within a day
SOLIS_TOU_MODE_REFRESH_SECONDS = 24 * 60 * 60

# inverterDetail fields worth a line in the log, matched by name. An allow-list, because the same
# reply carries the owner's station name and address, which must stay out of a log shared with support.
SOLIS_DETAIL_SUMMARY_PATTERN = re.compile(r"model|version|firmware|machine|^power(Str)?$|^parallelBattery$|^batteryType(Name)?$|^batteryCount$", re.IGNORECASE)

# inverterDetail `machine` of a grid-tied string inverter, which has no battery port: Solis names these
# <series>-GR<phases>P (S6-GR1P6K, S5-GR3P10K), against EH/EA/RHI/RAI for the hybrid and storage ranges
SOLIS_GRID_TIED_MACHINE_PATTERN = re.compile(r"^S\d+-GR\dP", re.IGNORECASE)

# inverterDetail `machine` names, for the discovery record's hybrid value. A hybrid (DC-coupled) inverter: the EH
# range (S5-EH1P6K-L, S6-EH3P10K-H) and RHI (RHI-6K-48ES-5G). An AC-coupled storage inverter: the EA range
# (S6-EA1P5K-L) and RAI, the retrofit AC-coupled range (RAI-3K-48ES-5G). Any other name says nothing
SOLIS_HYBRID_MACHINE_PATTERN = re.compile(r"^(?:S\d+-EH\dP|RHI-)", re.IGNORECASE)
SOLIS_AC_COUPLED_MACHINE_PATTERN = re.compile(r"^(?:S\d+-EA\dP|RAI-)", re.IGNORECASE)


def solis_machine_hybrid(machine):
    """The discovery hybrid value an inverterDetail machine name states: True for a hybrid range, False for an AC-coupled one, else None."""
    machine = str(machine or "").strip()
    if SOLIS_HYBRID_MACHINE_PATTERN.match(machine):
        return True
    if SOLIS_AC_COUPLED_MACHINE_PATTERN.match(machine):
        return False
    return None


# A register value as SolisCloud sends it: a plain decimal number. Python's int() and float() also accept
# digit separators, so a junk read such as "1234567890_00" (seen from a datalogger that is not on the
# remote-control platform, issue #5190) would otherwise parse as 123456789000.
SOLIS_CID_NUMBER_PATTERN = re.compile(r"^\s*-?\d+(\.\d+)?\s*$")
SOLIS_SLOT_TIMES_PATTERN = re.compile(r"^\s*([0-9]{1,2}:[0-9]{2})\s*-\s*([0-9]{1,2}:[0-9]{2})\s*$")


def parse_cid_number(value, default=None, minimum=None, maximum=None):
    """Convert a CID register value to a float, returning default when it is missing, not a plain number or out of range.

    Args:
        value: Raw register value, usually a string
        default: Value to return when the conversion is not possible
        minimum: Lowest value accepted, or None
        maximum: Highest value accepted, or None

    Returns: The value as a float, or default
    """
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str) and SOLIS_CID_NUMBER_PATTERN.match(value):
        number = float(value)
    else:
        return default
    if not math.isfinite(number) or (minimum is not None and number < minimum) or (maximum is not None and number > maximum):
        return default
    return number


def parse_cid_int(value, default=None, minimum=None, maximum=None):
    """Convert a CID register value to an int, returning default when it is missing, not numeric or out of range.

    Register reads arrive as strings and are None when a poll has not populated the cache yet,
    so callers that need to compare them numerically go through here rather than guessing a value.
    Only a plain decimal number counts (see parse_cid_number).

    Args:
        value: Raw register value, usually a string
        default: Value to return when the conversion is not possible
        minimum: Lowest value accepted, or None
        maximum: Highest value accepted, or None

    Returns: The value as an int, or default
    """
    number = parse_cid_number(value, minimum=minimum, maximum=maximum)
    return default if number is None else int(number)


def parse_slot_times(value):
    """Split a slot time register such as "02:00-05:00" into its start and end.

    Args:
        value: Raw register value

    Returns: (start, end), or None when it is not a pair of times
    """
    match = SOLIS_SLOT_TIMES_PATTERN.match(value) if isinstance(value, str) else None
    return match.groups() if match else None


def unread_times(unread, direction):
    """True when either end of a slot's window is a placeholder for a register that could not be read: the two are one register."""
    return f"{direction}_start_time" in unread or f"{direction}_end_time" in unread


def time_in_window(current_time, start_time, end_time):
    """True when a "HH:MM" time falls inside a slot window, including one that wraps midnight.

    A window whose start equals its end is not configured, so nothing is inside it.

    Args:
        current_time: Time to test, as "HH:MM"
        start_time: Window start, as "HH:MM"
        end_time: Window end, as "HH:MM"

    Returns: True when current_time is inside the window
    """
    if start_time == end_time:
        return False
    if start_time <= end_time:
        # Normal time range (e.g., 02:00 to 05:00)
        return start_time <= current_time <= end_time
    # Overnight time range (e.g., 23:00 to 02:00)
    return current_time >= start_time or current_time <= end_time


MINUTES_PER_DAY = 24 * 60


def minutes_after(later_time, earlier_time):
    """Minutes from one "HH:MM" time of day to the next occurrence of another, counting across midnight.

    Args:
        later_time: The time counted to, as "HH:MM"
        earlier_time: The time counted from, as "HH:MM"

    Returns: Minutes in 0 to a day less a minute, or None when either time cannot be read
    """
    try:
        later_hour, later_minute = (int(part) for part in later_time.split(":")[:2])
        earlier_hour, earlier_minute = (int(part) for part in earlier_time.split(":")[:2])
    except (AttributeError, ValueError):
        return None
    return ((later_hour * 60 + later_minute) - (earlier_hour * 60 + earlier_minute)) % MINUTES_PER_DAY


def slot_window_wait(current_time, start_time, end_time):
    """How long until a slot window needs its slot, for choosing between a slot's charge and discharge window.

    A running window needs it now. Its end minute counts as over, although time_in_window() still counts it
    inside, so that a window starting on that minute takes the slot over at the hand-over.

    Args:
        current_time: Time now, as "HH:MM"
        start_time: Window start, as "HH:MM"
        end_time: Window end, as "HH:MM"

    Returns: Minutes until the window starts, counting across midnight; 0 while it is running, and a full day
        for a window that is not configured or cannot be read
    """
    if start_time == end_time:
        return MINUTES_PER_DAY
    if current_time != end_time and time_in_window(current_time, start_time, end_time):
        return 0
    wait = minutes_after(start_time, current_time)
    return MINUTES_PER_DAY if wait is None else wait


def slot_direction_to_defer(current_time, slot_data):
    """Which of a TOU V2 slot's two directions to hold back when Predbat has asked for both.

    A TOU V2 inverter keeps only one of a slot's charge and discharge enables on: writing one turns the other
    off (issue #6210). Predbat arms its next window up to set_window_minutes before it starts, so slot 1 can be
    asked for a charge and an export at once. The slot goes to the window that is running, or else to the one
    that starts first. When both are running the one that started later wins; the charge wins a tie.

    Both running is not a state the plan asks for - it gives each slot of time a single action - and this branch
    relies on that rather than checking it. It is only ever seen part-way through one execute: execute.py sets
    each inverter's charge window before its export, so a charge the plan moves to start now is armed moments
    before the same execute withdraws the export it replaces, and a 60s write tick can land in between. The
    later start is that new window, and handing it the slot cuts off only a window about to be withdrawn. (An
    export moved to now never meets a running charge: the charge is withdrawn first.) Should both ever be
    asked for in earnest, the earlier window would be cut off, as before this check existed.

    Args:
        current_time: Time now, as "HH:MM"
        slot_data: One slot of charge_discharge_time_windows

    Returns: "charge" or "discharge", the direction to leave unwritten, or None when only one is enabled
    """
    if not (slot_data.get("charge_enable", 0) and slot_data.get("discharge_enable", 0)):
        return None
    charge_start = slot_data.get("charge_start_time", "00:00")
    discharge_start = slot_data.get("discharge_start_time", "00:00")
    charge_wait = slot_window_wait(current_time, charge_start, slot_data.get("charge_end_time", "00:00"))
    discharge_wait = slot_window_wait(current_time, discharge_start, slot_data.get("discharge_end_time", "00:00"))
    if charge_wait == 0 and discharge_wait == 0:
        # Both running: the one running for less time started later
        charge_wait = minutes_after(current_time, charge_start) or 0
        discharge_wait = minutes_after(current_time, discharge_start) or 0
    return "discharge" if charge_wait <= discharge_wait else "charge"


def export_power_cid_to_watts(value):
    """Convert a max export power register (CID 499) read to watts, or None when no limit is configured.

    The register holds 100 W units at every value - the write path in number_event_handler() divides
    by 100 unconditionally - so a read of 480 is 48,000 W, not 480 W (GH#5385). An unread, non-numeric
    or zero register is not a configured figure.

    Args:
        value: Raw register value, usually a string

    Returns: The limit in watts as a float, or None
    """
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    return value * 100


def cid_value_matches(read_back, value):
    """True when a register read-back is the value that was written to it.

    Reads arrive as strings, so a numeric write is compared numerically where it can be - "35.0"
    and "35" are the same register value - and falls back to a string comparison otherwise.

    Args:
        read_back: Raw value read back from the register
        value: Value that was written

    Returns: True when the two are the same register value
    """
    if isinstance(value, (int, float)):
        read_back_number = parse_cid_number(read_back)
        if read_back_number is not None:
            return read_back_number == float(value)
        # Not a plain number: fall back to string comparison
    return str(read_back) == str(value)


def get_solis_mode_enum(value):
    """
    Determine storage mode enum based on bit flags in the value.
    """
    mode = ENUM_OTHER
    if value & (1 << SOLIS_BIT_FEED_IN_PRIORITY) and (value & (1 << SOLIS_BIT_GRID_CHARGING)):
        mode = ENUM_FEED_IN_PRIORITY
    elif value & (1 << SOLIS_BIT_SELF_USE) and (value & (1 << SOLIS_BIT_GRID_CHARGING)):
        mode = ENUM_SELF_USE
    elif value & (1 << SOLIS_BIT_FEED_IN_PRIORITY):
        mode = ENUM_FEED_IN_PRIORITY_NO_GRID_CHARGING
    elif value & (1 << SOLIS_BIT_SELF_USE) and (value & (1 << SOLIS_BIT_TOU_MODE)):
        mode = ENUM_SELF_USE_HOLD
    elif value & (1 << SOLIS_BIT_SELF_USE):
        mode = ENUM_SELF_USE_NO_GRID_CHARGING
    mode_str = "Other"
    for mode_name, mode_value in SOLIS_STORAGE_MODES.items():
        if mode_value == mode:
            mode_str = mode_name
            break
    return mode, mode_str

def compute_solis_mode_value(mode_enum, old_value, drop_tou_bit=False, battery_reserve=None):
    """
    Convert storage mode enum to bit flag value for CID 636

    Args:
        mode_enum: The storage mode to select
        old_value: Current register value, so bits this function does not manage are preserved
        drop_tou_bit: Leave the time-of-use bit clear even for the modes that normally set it.
                      TOU V2 firmware has no use for it - the timed charge/discharge enable moved
                      into the per-slot registers (CIDs 5916/5922) and every mode value carrying
                      bit 1 was dropped from the table, so 35 becomes 33 and 98 becomes 96. Set by
                      set_storage_mode_if_needed() from is_tou_v2_mode() (see issues #4707, #4774).
        battery_reserve: True sets the Battery Reserve bit, which makes the Battery Reserve SOC (CID 157) a
                      discharge floor; None leaves it as old_value has it. set_storage_mode_if_needed() always
                      sets it, so Predbat's reserve is honoured whether or not Predbat is the one changing it.

    Returns: The value to write to CID 636
    """
    value = old_value  # Start with current value to preserve unrelated bits
    if mode_enum == ENUM_SELF_USE_NO_GRID_CHARGING:
        value |= (1 << SOLIS_BIT_SELF_USE)  # Set self-use bit
        value &= ~(1 << SOLIS_BIT_GRID_CHARGING)  # Clear grid charging bit
        value &= ~(1 << SOLIS_BIT_FEED_IN_PRIORITY)  # Clear feed-in priority bit
        value &= ~(1 << SOLIS_BIT_OFF_GRID)  # Clear off-grid bit
        value &= ~(1 << SOLIS_BIT_TOU_MODE)  # Clear TOU mode bit
    elif mode_enum == ENUM_SELF_USE:
        value |= (1 << SOLIS_BIT_SELF_USE)  # Set self-use bit
        value |= (1 << SOLIS_BIT_GRID_CHARGING)  # Set grid charging bit
        value &= ~(1 << SOLIS_BIT_FEED_IN_PRIORITY)  # Clear feed-in priority bit
        value &= ~(1 << SOLIS_BIT_OFF_GRID)  # Clear off-grid bit
        value |=  (1 << SOLIS_BIT_TOU_MODE)  # Set TOU mode bit
    elif mode_enum == ENUM_FEED_IN_PRIORITY:
        value &= ~(1 << SOLIS_BIT_SELF_USE)  # Clear self-use bit
        value |= (1 << SOLIS_BIT_GRID_CHARGING)  # Set grid charging bit
        value |= (1 << SOLIS_BIT_FEED_IN_PRIORITY)  # Set feed-in priority bit
        value &= ~(1 << SOLIS_BIT_OFF_GRID)  # Clear off-grid bit
        value |= (1 << SOLIS_BIT_TOU_MODE)  # Set TOU mode bit
    elif mode_enum == ENUM_FEED_IN_PRIORITY_NO_GRID_CHARGING:
        value &= ~(1 << SOLIS_BIT_SELF_USE)  # Clear self-use bit
        value &= ~(1 << SOLIS_BIT_GRID_CHARGING)  # Clear grid charging bit
        value |=  (1 << SOLIS_BIT_FEED_IN_PRIORITY)  # Set feed-in priority bit
        value &= ~(1 << SOLIS_BIT_OFF_GRID)  # Clear off-grid bit
        value &= ~(1 << SOLIS_BIT_TOU_MODE)  # Clear TOU mode bit

    elif mode_enum == ENUM_SELF_USE_HOLD:
        # Self-Use with timed charge/discharge still on but no grid charging: a charge slot that is only
        # holding the battery. The TOU bit stays for V1 firmware, where it is the slot enable.
        value |= (1 << SOLIS_BIT_SELF_USE)  # Set self-use bit
        value &= ~(1 << SOLIS_BIT_GRID_CHARGING)  # Clear grid charging bit
        value &= ~(1 << SOLIS_BIT_FEED_IN_PRIORITY)  # Clear feed-in priority bit
        value &= ~(1 << SOLIS_BIT_OFF_GRID)  # Clear off-grid bit
        value |= (1 << SOLIS_BIT_TOU_MODE)  # Set TOU mode bit

    if drop_tou_bit:
        value &= ~(1 << SOLIS_BIT_TOU_MODE)
    if battery_reserve:
        value |= (1 << SOLIS_BIT_BACKUP_MODE)
    return value


# Inverter status codes
SOLIS_INVERTER_STATUS = {
    0: "Offline",
    1: "Standby",
    2: "Starting",
    3: "Running",
    4: "Fault",
    5: "Permanent Fault",
}

# API response codes
SOLIS_API_CODES = {
    "0": "Success",
    "10001": "Operation failed",
    "10400": "Request not authenticated",
    "10401": "Unauthorized",
    "10403": "Forbidden",
    "10404": "Not found",
    "10500": "Internal server error",
    "B0115": "Datalogger offline or disconnected",
    "B0600": "Datalogger returns data abnormally",
    "R0000": "Daily API request allowance exhausted",
}

# Response codes that are settled for this cycle: retrying cannot change the answer, and every
# attempt still spends one of the 200 daily requests. B0115 means the datalogger is offline, not
# that the request was throttled, and R0000 means the daily allowance is already gone (issue #5087).
# B0600 came back on every remote read and every retry, across days, on the account in issue #5177,
# from a datalogger the owner could see online in SolisCloud.
SOLIS_API_CODE_QUOTA_EXCEEDED = "R0000"
SOLIS_API_CODE_DATALOGGER_OFFLINE = "B0115"
SOLIS_API_CODE_DATALOGGER_ABNORMAL = "B0600"
SOLIS_API_CODES_NO_RETRY = {SOLIS_API_CODE_QUOTA_EXCEEDED, SOLIS_API_CODE_DATALOGGER_OFFLINE, SOLIS_API_CODE_DATALOGGER_ABNORMAL}

# Codes that put one inverter into the datalogger cooldown, and how the log and run status describe
# each. Both back off the same way; B0600 just must not be reported as offline, because the owner can
# see the datalogger online in SolisCloud (issue #5177).
SOLIS_DATALOGGER_COOLDOWN_REASONS = {
    SOLIS_API_CODE_DATALOGGER_OFFLINE: "offline or disconnected",
    SOLIS_API_CODE_DATALOGGER_ABNORMAL: "returning data abnormally (B0600)",
}

# The seven INVERTER_DEF behaviour keys for a SolisCloud inverter, reported as the discovery record's
# capabilities. Stated here as literals, never read back from INVERTER_DEF["SolisCloud"]: the record
# has to rebuild that row on its own, and reading the row would make the completeness test prove
# nothing (docs/superpowers/specs/2026-09-24-discovery-inverter-record-vocabulary-design.md, 1.1).
SOLIS_CLOUD_CAPABILITIES = {
    "support_charge_freeze": True,
    "support_discharge_freeze": True,
    "support_feedin_first": True,
    "can_span_midnight": False,
    "charge_discharge_with_rate": False,
    "charge_control_immediate": False,
    "target_soc_used_for_discharge": True,
}

# Time options for selectors (HH:MM:SS format)
BASE_TIME = datetime(2000, 1, 1, 0, 0, 0)
OPTIONS_TIME = [((BASE_TIME + timedelta(seconds=minute * 60)).strftime("%H:%M:%S")) for minute in range(0, 24 * 60, 1)]


class SolisAPIError(Exception):
    """Custom exception for Solis API errors"""
    def __init__(self, message, status_code=None, response_code=None):
        self.status_code = status_code
        self.response_code = response_code
        final_message = message
        if status_code is not None:
            final_message = f"{final_message} (HTTP status code: {status_code})"
        if response_code is not None:
            final_message = f"{final_message} (API response code: {response_code})"
        super().__init__(final_message)


class SolisAPI(ComponentBase, OAuthMixin):
    """Solis Cloud API integration component"""

    def initialize(self, api_key=None, api_secret=None, inverter_sn=None, automatic=False, base_url=SOLIS_BASE_URL, control_enable=True, auth_method=None, access_token=None, token_expires_at=None, token_hash=None, nominal_voltage=None, parallel_slaves=None, parallel_slot_current_max=None):
        """Initialise the Solis API component"""
        self.api_key = api_key
        self.api_secret = api_secret
        # OAuth (Bearer) vs HMAC api-key auth. In OAuth mode the access_token is held by
        # the mixin and refreshed via the oauth-refresh edge function (provider "solis").
        self._init_oauth(auth_method, access_token, token_expires_at, "solis")
        self.token_hash = token_hash or ""
        # Require api_key+api_secret unless using OAuth — restores the startup guard lost
        # when these became optional in components.py, so a misconfigured api-key instance
        # fails clearly here instead of crashing later on None.encode() in _build_headers.
        if self.auth_method != "oauth" and (not self.api_key or not self.api_secret):
            raise SolisAPIError("Solis api_key and api_secret are required when not using OAuth")
        # OAuth reads/control use the OAuth host; api-key uses the HMAC host (or override).
        self.base_url = SOLIS_OAUTH_BASE_URL if self.auth_method == "oauth" else base_url
        self.automatic = automatic
        self.session = None
        self.queued_events = []
        self.charge_slot_holding = {}  # {inverter_sn: bool} whether the open charge slot was holding last time
        # Slot events change the schedule from the caller's loop while run() copies and restores it on this one
        self.schedule_lock = threading.Lock()
        self.schedules_loaded = set()  # Inverters whose schedule has been decoded, so slot events can apply to it
        # Last-resort fallback, used only for an LV pack that reports no BMS charge voltage to be
        # classified by - matches the previous hard-coded assumption (issue #4493).
        # get_nominal_voltage() below is the real source of truth for the full priority order.
        self.nominal_voltage = 48.0
        self.live_voltage_last_known = {}  # {inverter_sn: last measured battery voltage}
        self.nominal_voltage_reported = {}  # {inverter_sn: conversion voltage already logged}
        # Nominal *pack* voltage (e.g. cell count x nominal cell voltage) from apps.yaml. It is
        # the preferred source for both the capacity calculation and the amp<->watt conversions,
        # being the one figure available here that is an actual physical property rather than an
        # inference from a measurement that moves with charge state.
        try:
            configured_pack_v = float(nominal_voltage) if nominal_voltage is not None else None
        except (TypeError, ValueError):
            configured_pack_v = None
        if configured_pack_v is not None and configured_pack_v <= 0:
            self.log(f"Warn: Solis API: solis_nominal_voltage must be > 0, got {configured_pack_v}; ignoring")
            configured_pack_v = None
        self.nominal_pack_voltage = configured_pack_v
        self.control_enable = control_enable
        # Parallel groups (issue #5556): each master's slot current is shared by the whole group, so its
        # slots are written with the group's total, up to a limit only the user can vouch for
        self.parallel_slaves = self.parse_parallel_slaves(parallel_slaves)
        self.parallel_slot_current_max = self.parse_parallel_slot_current_max(parallel_slot_current_max)
        self.parallel_slaves_warned = set()  # Slaves, and masters not in TOU V2 mode, already warned about
        self.parallel_folded = None  # {slave: master} automatic_config() bound the args with, None until it has (see parallel_fold())
        if self.parallel_slot_current_max is not None and not self.parallel_slaves:
            self.log("Warn: Solis API: solis_parallel_slot_current_max is set but solis_parallel_slaves is not, so it does nothing")

        # Handle inverter SN configuration - can be None, a single string, or a list of strings
        if inverter_sn is None:
            self.configured_inverter_sn = []
        elif isinstance(inverter_sn, str):
            self.configured_inverter_sn = [inverter_sn]
        else:
            self.configured_inverter_sn = list(inverter_sn)

        # Cache structures
        self.cached_values = {}  # {inverter_sn: {cid: str_value}}
        self.cached_infos = {}  # {inverter_sn: {cid: info_dict}}
        self.inverter_details = {}  # {inverter_sn: detail_dict}
        self.parallel_battery_count = {}  # {inverter_sn: int}
        self.max_charge_current = {}  # {inverter_sn: int}
        self.max_discharge_current = {}  # {inverter_sn: int}
        self.charge_discharge_time_windows = {}  # {inverter_sn: time_window_dict}
        self.inverter_sn = []

        # Tracking
        self.slots_reset = set()  # Track which inverters had slots reset
        self.quota_exhausted_until = None  # UTC time the daily API allowance pause lifts, None when not paused
        self.datalogger_offline_until = {}  # {inverter_sn: UTC time that inverter's reads resume}
        self.export_blocked_warned = set()  # Inverters whose "Allow export" setting has been reported as blocking export
        self.datalogger_cooldown_code = {}  # {inverter_sn: API code of its latest datalogger refusal}
        self.automatic_config_done = False  # Opted in to the discovery coordinator, so it does not need asking again
        self.automatic_unavailable_warned = False  # Warned that there is no coordinator to configure the inverters
        self.no_battery_logged = set()  # The no-battery lines already logged ("warn", "info")
        self.battery_seen = set()  # Inverters seen with a parsable batteryHealthSoh (drives_battery() is sticky)
        self.automatic_check_logged = set()  # The checker's lines already logged
        self.capacity_voltage_warned = set()  # Inverters already warned about an estimated capacity voltage
        self.storage_mode_unreadable_warned = set()  # Inverters already warned about a storage mode that can't be read, until it can
        self.storage_mode_refused_warned = set()  # Inverters already warned that the storage mode is not set for that reason
        self.verify_settle_seconds = SOLIS_VERIFY_SETTLE_SECONDS  # Pause before a verify read is re-taken, 0 in tests
        self.control_event_loop = None  # The component's own loop, recorded by run() so the executor thread can hand work to it
        self.read_only_reset_error = ""  # Why the last Demo schedule handover was not confirmed, "" when it was or none was due
        self.read_only_reset_progress = 0.0  # time.monotonic() when the Demo handover last completed a step
        self.detail_summary_logged = {}  # {inverter_sn: the inverter summary last logged}, so it is logged on change only
        self.slot_limits_logged = {}  # {inverter_sn: the slot current limits last logged}, so they are logged on change only
        self.response_observer = None  # Called with (endpoint, payload, reply) for every reply received; the CLI's --dump-raw sets it
        self.slot_current_probed = {}  # {inverter_sn: {"charge": A, "discharge": A, "probed_at": ISO time}} slot current ceilings learned by probing, saved to storage
        self.slot_current_probes_loaded = False  # Whether the saved ceilings have been loaded yet
        self.slot_probe_no_slot_logged = set()  # Inverters already logged as having no disabled slot to probe
        self.slot_probe_pending_logged = set()  # Inverters already logged as waiting for read-only to be turned off
        self.slot_probe_failures = {}  # {inverter_sn: consecutive probes that learned nothing}
        self.slot_probe_retry_at = {}  # {inverter_sn: datetime} not before which a failed probe is tried again
        self.mode_asserted_for = {}  # Inverter -> the window whose start already had the storage mode asserted
        self.slot_direction_deferred = {}  # {(inverter_sn, slot): (direction, start, end)} last logged as held back, the slot's other direction having it (issue #6210)
        self.tou_v2_mode_saved = None  # {inverter_sn: {"value": CID 6798 value, "read_at": ISO time}} last read by any run, loaded from storage on first use
        self.time_windows_reload_pending = set()  # Inverters whose TOU mode changed but whose slot registers are not yet decoded in the new layout

        self.log(f"Solis API: Initialised with inverter_sn={self.configured_inverter_sn}, automatic={automatic}")

    # ==================== Helper Methods ====================

    def find_inverter_by_sn(self, sn_from_entity_id):
        """Return the original-case serial number that matches sn_from_entity_id case-insensitively.

        HA normalises entity IDs to lowercase, so serial numbers containing uppercase hex digits
        (A-F) would never match self.inverter_sn via a plain 'in' check.  This method does a
        case-insensitive search and returns the canonical (API-casing) SN, or None if not found.
        """
        return next((sn for sn in self.inverter_sn if sn.lower() == sn_from_entity_id.lower()), None)

    def parse_parallel_slaves(self, parallel_slaves):
        """solis_parallel_slaves from apps.yaml as {master serial: [slave serials]}, or {} when unset or unreadable.

        Each master's serial maps to one slave serial or a list of them. Serials are kept as strings, so
        an all-digit serial written unquoted still matches; they are matched to the inverters ignoring case.
        """
        if not parallel_slaves:
            return {}
        if not isinstance(parallel_slaves, dict):
            self.log(f"Warn: Solis API: solis_parallel_slaves must map each master's serial number to its slave serial number(s), ignoring {parallel_slaves!r}")
            return {}
        groups = {}
        for master, slaves in parallel_slaves.items():
            slaves = slaves if isinstance(slaves, (list, tuple)) else [slaves]
            members = []
            for slave in slaves:
                if slave is not None and str(slave).lower() != str(master).lower() and str(slave).lower() not in [member.lower() for member in members]:
                    members.append(str(slave))
            if members:
                groups[str(master)] = members
            else:
                self.log(f"Warn: Solis API: solis_parallel_slaves gives master {master} no slave other than itself, ignoring it")
        return groups

    def parse_parallel_slot_current_max(self, value):
        """solis_parallel_slot_current_max from apps.yaml in amps, or None when unset or not a positive number."""
        if value is None:
            return None
        try:
            amps = float(value) if not isinstance(value, bool) else 0
        except (TypeError, ValueError):
            amps = 0
        if not math.isfinite(amps) or amps <= 0:
            self.log(f"Warn: Solis API: solis_parallel_slot_current_max must be a current in amps above 0, ignoring {value!r}")
            return None
        return amps

    def parallel_group_slaves(self, inverter_sn):
        """The slaves sharing inverter_sn's slot current, as found among the inverters - [] unless it is a configured parallel master.

        A slave that is not one of the inverters is warned about once and left out, so the group's total
        is never made up from a schedule Predbat does not hold.
        """
        for master, slaves in self.parallel_slaves.items():
            if master.lower() != inverter_sn.lower():
                continue
            found = []
            for slave in slaves:
                slave_sn = self.find_inverter_by_sn(slave)
                if slave_sn is None:
                    if slave not in self.parallel_slaves_warned:
                        self.parallel_slaves_warned.add(slave)
                        self.log(f"Warn: Solis API: solis_parallel_slaves lists {slave} as a slave of {inverter_sn}, but it is not one of the inverters ({', '.join(self.inverter_sn)}), leaving it out")
                    continue
                if slave_sn not in found:
                    found.append(slave_sn)
            return found
        return []

    def parallel_slot_current(self, inverter_sn, slot, direction, current):
        """The current to write to a slot of inverter_sn: its own, plus, on a parallel master, each slave's for the same slot and direction.

        Predbat plans each inverter of a parallel group at its own rate and sets each one's slots to match,
        but only the master's slot current counts, and the group shares it (issue #5556): writing the
        master's own share alone halves a pair's rate. A slave's current is only added while its slot is
        enabled in the same direction, as a held or idle slave draws nothing. A slave automatic_config() folded
        into its master adds nothing either: it is not planned, and the master's own current is already the group's.
        """
        total = float(current)
        for slave_sn in self.parallel_group_slaves(inverter_sn):
            if self.is_folded_parallel_slave(slave_sn):
                continue
            slave_slot = self.charge_discharge_time_windows.get(slave_sn, {}).get(slot) or {}
            if slave_slot.get(f"{direction}_enable", 0):
                try:
                    total += float(slave_slot.get(f"{direction}_current", 0) or 0)
                except (TypeError, ValueError):
                    pass
        return total

    def inverters_masters_last(self):
        """The inverters with every parallel master after the rest, so a master's own share is decoded once its slaves' currents are known."""
        return sorted(self.inverter_sn, key=lambda serial: bool(self.parallel_group_slaves(serial)))

    def parallel_master_share(self, inverter_sn, slot, direction, register_current):
        """inverter_sn's own share of a slot current read back from its register: the value less what parallel_slot_current() adds for its slaves, never below 0A."""
        current = parse_cid_number(register_current, default=0.0)
        return max(0.0, current - self.parallel_slot_current(inverter_sn, slot, direction, 0))

    def _detail_battery_state(self, inverter_sn):
        """What the inverter's current detail says about its battery: False when Solis Cloud reports none, True when batteryHealthSoh parses as a number (0 is a valid reading), None when it says neither."""
        detail = self.inverter_details.get(inverter_sn, {}) or {}
        if self._reports_no_battery(detail):
            return False
        try:
            float(detail.get("batteryHealthSoh"))
        except (ValueError, TypeError):
            return None
        return True

    def note_battery_state(self, inverter_sn):
        """Remember what a freshly read detail says about the inverter's battery, for drives_battery(): called by the detail poll only, so reading never changes it."""
        state = self._detail_battery_state(inverter_sn)
        if state is True:
            self.battery_seen.add(inverter_sn)
        elif state is False:
            self.battery_seen.discard(inverter_sn)

    def drives_battery(self, inverter_sn):
        """Whether inverter_sn is a battery inverter Predbat drives: Solis Cloud does not say "no battery", and batteryHealthSoh parses as a number (0 is a valid reading) - now, or on an earlier poll.

        Sticky once seen: a poll that leaves batteryHealthSoh out (or a failed detail read) does not make a battery
        inverter PV-only for a cycle, which would release its discovery slot and move the inverters above it. Only Solis
        Cloud positively reporting no battery drops it. Read-only: the detail poll records what it saw (note_battery_state()).
        """
        state = self._detail_battery_state(inverter_sn)
        if state is None:
            return inverter_sn in self.battery_seen
        return state

    def waiting_for_parallel_master(self, inverter_sn):
        """Whether inverter_sn is a configured parallel slave whose master is one of the inverters but has no detail read yet: the master's detail decides whether it folds."""
        for master in self.parallel_slaves:
            master_sn = self.find_inverter_by_sn(master)
            if master_sn is not None and not self.inverter_details.get(master_sn) and inverter_sn in self.parallel_group_slaves(master_sn):
                return True
        return False

    def folded_parallel_slaves(self):
        """{slave serial: master serial} for each solis_parallel_slaves slave whose master is one of the inverters and a battery inverter automatic_config() drives.

        A parallel pair shares one battery bank, and both inverters report it: the master's battery power is
        already the whole group's, and the slave adds a partial second reading, so binding both double counts
        the battery's power, size and charge. automatic_config() leaves a folded slave to its master, which then
        stands for the whole group. A slave whose master is not found, or has no battery Predbat drives, is not
        folded, so the battery is never lost altogether. Only a slave that is itself a battery inverter is folded:
        a PV-only slave is not a share of the bank, and its AC rating is not the hybrid master's to add.
        """
        folded = {}
        for master in self.parallel_slaves:
            master_sn = self.find_inverter_by_sn(master)
            if master_sn is None or not self.drives_battery(master_sn):
                continue
            for slave_sn in self.parallel_group_slaves(master_sn):
                if self.drives_battery(slave_sn):
                    folded[slave_sn] = master_sn
        return folded

    def parallel_fold(self):
        """The fold in force: the one automatic_config() bound the args with once it has (a later detail poll cannot undo it), until then the one folded_parallel_slaves() gives now."""
        return self.parallel_folded if self.parallel_folded is not None else self.folded_parallel_slaves()

    async def latch_parallel_fold(self, folded):
        """Hold folded as the fold the args were bound with, re-decoding each folded master's slots so its share is the register's whole current, now the group's to plan.

        A master decoded before its slave was folded (its details read later than its registers, say) has the
        slave's enabled current taken off its share; the next write would then drop the group to that share.
        """
        self.parallel_folded = dict(folded)
        for master_sn in sorted(set(folded.values())):
            if master_sn in self.schedules_loaded and self.is_tou_v2_mode(master_sn):
                await self.decode_time_windows_v2(master_sn)

    def is_folded_parallel_slave(self, inverter_sn):
        """Whether inverter_sn is a parallel slave that automatic_config() folded into its master - only with solis_automatic, as a hand-written apps.yaml binds what it chooses."""
        return bool(self.automatic) and inverter_sn in self.parallel_fold()

    def folded_slaves_of(self, inverter_sn):
        """The parallel slaves folded into inverter_sn (see is_folded_parallel_slave()), so it is planned and sized for the whole group - [] unless it is such a master."""
        if not self.automatic:
            return []
        return [slave_sn for slave_sn, master_sn in self.parallel_fold().items() if master_sn == inverter_sn]

    def parallel_group_inverter_size(self, inverter_sn):
        """inverter_sn's inverterDetail power, plus each folded slave's converted into the master's unit, so a folded master's inverter_size is the group's - None when a member's power is unknown."""
        members = [inverter_sn] + self.folded_slaves_of(inverter_sn)
        unit = str(self.inverter_details.get(inverter_sn, {}).get("powerStr") or "kW").strip()
        scale = {"kw": 1000.0, "w": 1.0}
        if unit.lower() not in scale:
            return None
        total_watts = 0.0
        for sn in members:
            detail = self.inverter_details.get(sn, {})
            member_unit = str(detail.get("powerStr") or "kW").strip().lower()
            try:
                power = float(detail.get("power"))
            except (ValueError, TypeError):
                return None
            if member_unit not in scale:
                return None
            total_watts += power * scale[member_unit]
        return round(total_watts / scale[unit.lower()], 3)

    # ==================== Authentication Methods ====================

    def _digest(self, body):
        """Generate MD5 digest of request body, base64 encoded"""
        return base64.b64encode(hashlib.md5(body.encode("utf-8")).digest()).decode("utf-8")

    def _sign_authorization(self, message):
        """Generate HMAC-SHA1 signature, base64 encoded"""
        hmac_object = hmac.new(
            self.api_secret.encode("utf-8"),
            msg=message.encode("utf-8"),
            digestmod=hashlib.sha1,
        )
        return base64.b64encode(hmac_object.digest()).decode("utf-8")

    def _format_date(self, dt=None):
        """Format datetime to GMT string"""
        if dt is None:
            dt = datetime.now(UTC)
        return dt.strftime("%a, %d %b %Y %H:%M:%S GMT")

    def _build_headers(self, endpoint, payload):
        """Build HTTP headers — Bearer (OAuth) or HMAC-SHA1 (api-key)"""
        if self.auth_method == "oauth":
            return {
                "Authorization": f"Bearer {self.access_token}",
                "Content-Type": "application/json",
            }
        body = json.dumps(payload)
        payload_digest = self._digest(body)
        content_type = "application/json"
        date_formatted = self._format_date()

        # Authorization string to sign (newline-separated)
        authorization_str = "\n".join([
            "POST",
            payload_digest,
            content_type,
            date_formatted,
            endpoint
        ])

        authorization_sign = self._sign_authorization(authorization_str)
        authorization = f"API {self.api_key}:{authorization_sign}"

        return {
            "Content-MD5": payload_digest,
            "Content-Type": content_type,
            "Date": date_formatted,
            "Authorization": authorization,
        }

    # ==================== Core API Methods ====================

    def _quota_pause_until(self):
        """Return the UTC time at which Solis requests may resume after the daily allowance ran out.

        The documented reset is the account's day boundary, but SolisCloud does not say which
        timezone that is, so the pause is capped at SOLIS_QUOTA_PAUSE_SECONDS: whichever boundary
        the allowance really uses, polling resumes within an hour of it, and a wrong guess at the
        timezone cannot leave Predbat blind for a whole day.
        """
        now = self.now_utc_exact.astimezone(UTC)
        next_midnight = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        return min(next_midnight, now + timedelta(seconds=SOLIS_QUOTA_PAUSE_SECONDS))

    def note_quota_exhausted(self):
        """Pause all Solis requests after SolisCloud reports the daily API allowance is used up"""
        resume_at = self._quota_pause_until()
        if self.quota_exhausted_until and self.quota_exhausted_until >= resume_at:
            # Already paused for at least this long - don't re-log it on every refused call
            return
        self.quota_exhausted_until = resume_at
        self.log("Error: Solis API: SolisCloud daily API request allowance exhausted (code {}), pausing all Solis requests until {}".format(SOLIS_API_CODE_QUOTA_EXCEEDED, resume_at.strftime("%Y-%m-%d %H:%M:%S UTC")))

    def quota_paused(self):
        """Whether Solis requests are currently held back because the daily API allowance ran out.

        Only the window is tested - quota_exhausted_until itself is left set once it passes, so the
        next request goes out as a probe while the diagnostic survives for health_message(). It is
        note_quota_restored() that clears it, on the first request that actually succeeds.
        """
        return bool(self.quota_exhausted_until) and self.now_utc_exact.astimezone(UTC) < self.quota_exhausted_until

    def note_quota_restored(self):
        """Clear the daily allowance diagnostic after a request succeeds"""
        if self.quota_exhausted_until:
            self.quota_exhausted_until = None
            self.log("Solis API: SolisCloud daily API request allowance has been restored, resuming normal polling")

    def datalogger_offline(self, inverter_sn):
        """Whether this inverter's datalogger is in its cooldown (B0115 or B0600) and should not be polled"""
        offline_until = self.datalogger_offline_until.get(inverter_sn)
        return bool(offline_until) and self.now_utc_exact.astimezone(UTC) < offline_until

    def note_datalogger_offline(self, inverter_sn, code):
        """Back off this inverter's reads after SolisCloud refuses them with a datalogger code.

        Not retrying a B0115 is only half the cure: run() polls every inverter every minute, so an
        offline datalogger left in the rotation still spends a request a minute out of the 200 a day
        and is how the account in issue #5087 reached R0000 in the first place. A B0600 is backed
        off the same way, but code keeps it from being reported as offline (issue #5177).
        """
        if not inverter_sn:
            return
        # Always the latest refusal, so the run status follows a B0115 that turns into a B0600
        self.datalogger_cooldown_code[inverter_sn] = code
        if self.datalogger_offline(inverter_sn):
            # Already backed off - don't extend the cooldown or re-log on each refused read
            return
        resume_at = self.now_utc_exact.astimezone(UTC) + timedelta(seconds=SOLIS_DATALOGGER_OFFLINE_SECONDS)
        self.datalogger_offline_until[inverter_sn] = resume_at
        self.log("Warn: Solis API: Datalogger for inverter {} is {}, pausing its reads until {}".format(inverter_sn, self.datalogger_cooldown_reason(inverter_sn), resume_at.strftime("%H:%M:%S UTC")))

    def datalogger_cooldown_reason(self, inverter_sn):
        """How the log and run status describe this inverter's latest datalogger refusal"""
        code = self.datalogger_cooldown_code.get(inverter_sn, SOLIS_API_CODE_DATALOGGER_OFFLINE)
        return SOLIS_DATALOGGER_COOLDOWN_REASONS.get(code, code)

    def note_datalogger_online(self, inverter_sn):
        """Clear an inverter's datalogger cooldown after one of its reads succeeds"""
        if inverter_sn and self.datalogger_offline_until.pop(inverter_sn, None):
            self.datalogger_cooldown_code.pop(inverter_sn, None)
            self.log("Solis API: Datalogger for inverter {} is answering requests again".format(inverter_sn))

    def forget_expired_datalogger_cooldown(self, inverter_sn):
        """Drop an expired cooldown once a request for its inverter fails for a reason that is not a datalogger refusal.

        The run status keeps a datalogger reason past its cooldown until a request succeeds, but once a
        re-probe fails for something else - an HTTP error, a timeout, R0000 - the datalogger is no
        longer the latest explanation, and reporting it would hide e.g. a SolisCloud outage.
        """
        if inverter_sn and inverter_sn in self.datalogger_offline_until and not self.datalogger_offline(inverter_sn):
            self.datalogger_offline_until.pop(inverter_sn, None)
            self.datalogger_cooldown_code.pop(inverter_sn, None)

    def health_message(self):
        """Name the reason Solis is unhealthy so the run status says more than 'component errors: Solis'"""
        # First, as nothing else here can be true until it is fixed: every request is refused before it
        # is sent. Without it the status read just "component errors: Solis" while Predbat kept planning
        # from the last readings it had, and the reason was only in the log.
        if self.auth_method == "oauth" and self.oauth_failed:
            return "SolisCloud connection needs reconnecting"
        if self.quota_exhausted_until:
            return "Solis Cloud daily API limit reached, paused until {}".format(self.quota_exhausted_until.strftime("%H:%M UTC"))
        # Every inverter still carrying a cooldown entry, expired or not: like the quota diagnostic it is
        # cleared by a request that succeeds, not by the cooldown expiring (or, once it has, by a re-probe
        # that fails for some other reason). A component stuck in startup backoff re-probes up to
        # two hours apart, far longer than the cooldown, so tying this to the cooldown would leave the run
        # status blank for most of that time (issue #5177).
        # Only inverters still being polled, since no request will ever clear one that has left the
        # rotation (dropped by discovery or by the inverter_sn setting).
        by_reason = {}
        for sn in sorted(sn for sn in self.datalogger_offline_until if sn in self.inverter_sn):
            by_reason.setdefault(self.datalogger_cooldown_reason(sn), []).append(sn)
        if by_reason:
            return "; ".join("datalogger {} for inverter {}".format(reason, ", ".join(sns)) for reason, sns in by_reason.items())
        return None

    def check_export_allowed(self):
        """
        Warn once when an inverter's "Allow export" setting (CID 6962) blocks export to the grid.

        With it blocked the inverter still accepts Predbat's discharge slots, but only lets the battery
        cover the house, so every planned export fails with nothing in the log saying why: the control
        monitor reports a battery discharging at a few hundred watts against the rate asked for. Exports
        from the Solis app's own schedule are not affected, which makes the setting easy to miss.

        Logged on each change rather than every cycle, and only for battery inverters Predbat controls.
        An unread value (None) leaves the last state alone, so a failed poll neither raises nor clears it.
        """
        for sn in self.inverter_sn:
            if not self.is_battery_inverter(sn) or self.is_folded_parallel_slave(sn):
                continue
            value = self.cached_values.get(sn, {}).get(SOLIS_CID_ALLOW_EXPORT, None)
            if value == SOLIS_ALLOW_EXPORT_OFF and sn not in self.export_blocked_warned:
                self.export_blocked_warned.add(sn)
                self.log(
                    f"Warn: Solis API: Inverter {sn} has Allow Export turned off, so it will not export to the grid and Predbat's export slots will only cover the house load. "
                    f"Turn on Allow Export in the Solis app's storage mode settings (or switch.{self.prefix}_solis_{sn.lower()}_allow_export) if you want Predbat to export"
                )
            elif value == SOLIS_ALLOW_EXPORT_ON and sn in self.export_blocked_warned:
                self.export_blocked_warned.discard(sn)
                self.log(f"Solis API: Inverter {sn} has Allow Export turned on again")

    async def _execute_request(self, endpoint, payload):
        """Execute HTTP POST request to Solis API"""
        # The daily allowance is gone - fail without sending. Requests made while it is exhausted
        # are refused but still counted, so sending them is what keeps it exhausted (issue #5087).
        if self.quota_paused():
            raise SolisAPIError("SolisCloud daily API request allowance exhausted, requests paused until {}".format(self.quota_exhausted_until.strftime("%Y-%m-%d %H:%M:%S UTC")), response_code=SOLIS_API_CODE_QUOTA_EXCEEDED)
        # Which inverter this request is for, so a datalogger refusal (B0115, B0600) backs off that one rather than the fleet.
        # The read/control endpoints name it "inverterSn", the detail endpoint "sn"; the account-wide
        # inverter list names neither, and has no single inverter to blame.
        request_inverter_sn = payload.get("inverterSn") or payload.get("sn")
        # OAuth reads/control live in a different route namespace (see SOLIS_OAUTH_ENDPOINTS).
        # Translate before building the URL; in api-key mode the paths are used unchanged.
        if self.auth_method == "oauth":
            endpoint = SOLIS_OAUTH_ENDPOINTS.get(endpoint, endpoint)
        url = f"{self.base_url}{endpoint}"
        # OAuth: proactively refresh the token before the call (no-op for api-key mode).
        # If the token can't be obtained (refresh failed / needs reauth), fail fast — the
        # oauth_failed flag below makes _with_retry abort instead of looping with a bad token.
        if self.auth_method == "oauth":
            if not await self.check_and_refresh_oauth_token():
                raise SolisAPIError("Solis OAuth token unavailable — reconnect required", status_code=401)
            # check_and_refresh can report success while leaving access_token unset (e.g. refresh
            # skipped because SUPABASE_* env / instance_id missing). Fail fast rather than sending
            # an "Authorization: Bearer None" header and burning the retry window.
            if not self.access_token:
                raise SolisAPIError("Solis OAuth access_token unavailable — reconnect required", status_code=401)
        headers = self._build_headers(endpoint, payload)

        try:
            async with asyncio.timeout(SOLIS_REQUEST_TIMEOUT):
                async with self.session.post(url, headers=headers, json=payload) as response:
                    # Check HTTP status
                    if response.status != 200:
                        error_text = await response.text()
                        if self.response_observer:
                            self.response_observer(endpoint, payload, {"http_status": response.status, "text": error_text})
                        if response.status in (401, 403) and self.auth_method == "oauth":
                            # Force a token refresh; _with_retry re-issues the request with the new token.
                            await self.handle_oauth_401()
                        reason = "auth_error" if response.status in (401, 403) else "server_error"
                        record_api_call("solis", False, reason)
                        self.forget_expired_datalogger_cooldown(request_inverter_sn)
                        raise SolisAPIError(f"HTTP error: {error_text}", status_code=response.status)

                    # Parse JSON response
                    response_json = await response.json()
                    if self.response_observer:
                        # The whole reply, not just its data field - for finding fields this code does not read yet
                        self.response_observer(endpoint, payload, response_json)

                    # Check API response code
                    code = response_json.get("code", "Unknown")
                    if str(code) != "0":
                        error_msg = response_json.get("msg", "Unknown error")
                        error_detail = SOLIS_API_CODES.get(str(code), f"Unknown code: {code}")
                        record_api_call("solis", False, "server_error")
                        if str(code) in SOLIS_DATALOGGER_COOLDOWN_REASONS:
                            # Not throttling, whatever the old 10 second sleep assumed: the datalogger
                            # won't answer, so this inverter is backed off rather than retried.
                            self.note_datalogger_offline(request_inverter_sn, str(code))
                        else:
                            self.forget_expired_datalogger_cooldown(request_inverter_sn)
                            if str(code) == SOLIS_API_CODE_QUOTA_EXCEEDED:
                                self.note_quota_exhausted()
                        raise SolisAPIError(f"API error: {error_msg} ({error_detail} - {response_json})", response_code=str(code))

                    # Return data field
                    record_api_call("solis")
                    self.note_quota_restored()
                    self.note_datalogger_online(request_inverter_sn)
                    return response_json.get("data")

        except asyncio.TimeoutError as err:
            record_api_call("solis", False, "connection_error")
            self.forget_expired_datalogger_cooldown(request_inverter_sn)
            raise SolisAPIError(f"Timeout accessing {url}") from err
        except aiohttp.ClientError as err:
            record_api_call("solis", False, "connection_error")
            self.forget_expired_datalogger_cooldown(request_inverter_sn)
            raise SolisAPIError(f"Network error accessing {url}: {str(err)}") from err

    async def _with_retry(self, operation, max_retry_time=SOLIS_MAX_RETRY_TIME):
        """Execute operation with exponential backoff retry"""
        start_time = time.monotonic()
        attempt = 0
        delay = SOLIS_INITIAL_RETRY_DELAY

        while True:
            try:
                return await operation()
            except SolisAPIError as err:
                # OAuth permanently failed (needs reauth) — abort immediately rather than
                # burning the full retry window hitting the API with a known-bad token.
                if self.oauth_failed:
                    raise err
                # An exhausted allowance, or a datalogger that is offline (B0115) or refusing reads
                # (B0600), will answer every retry the same way, and each attempt still costs one of
                # the 200 daily requests (issues #5087, #5177).
                if err.response_code in SOLIS_API_CODES_NO_RETRY:
                    raise err
                elapsed_time = time.monotonic() - start_time
                if elapsed_time >= max_retry_time:
                    raise err

                attempt += 1
                self.log(f"Warn: Solis API retry {attempt} after {elapsed_time:.1f}s: {str(err)}")

                await asyncio.sleep(delay)
                delay = min(delay * 1.5, max_retry_time - elapsed_time)  # Exponential backoff

    def check_register_access(self, inverter_sn):
        """Raise instead of sending a register read or write to an inverter that reports no battery.

        The backstop behind each caller's own is_battery_inverter() check: a string inverter has none of
        the storage registers, so the request can only be refused and still counts against the daily
        allowance (issue #5279). Raised before _with_retry, so the refusal is never retried.
        """
        if not self.is_battery_inverter(inverter_sn):
            raise SolisAPIError(f"Register access withheld from {inverter_sn}: Solis Cloud reports no battery attached")

    async def read_cid(self, inverter_sn, cid):
        """Read single CID value"""
        async def read_operation():
            payload = {"inverterSn": inverter_sn, "cid": cid}
            data = await self._execute_request(SOLIS_READ_ENDPOINT, payload)
            if data is None:
                raise SolisAPIError(f"Read CID {cid} failed: missing 'data' field")
            if "msg" not in data:
                raise SolisAPIError(f"Read CID {cid} failed: missing 'msg' field")

            value = data["msg"]
            info = copy.deepcopy(data)

            self.cached_values.setdefault(inverter_sn, {})[cid] = str(value)
            self.cached_infos.setdefault(inverter_sn, {})[cid] = info

            return value, info

        self.check_register_access(inverter_sn)
        return await self._with_retry(read_operation)

    async def read_batch(self, inverter_sn, cids):
        """Read multiple CID values in batch"""
        async def read_batch_operation():
            # Convert CID list to comma-separated string
            cids_str = ",".join(str(cid) for cid in cids)
            payload = {"inverterSn": inverter_sn, "cids": cids_str}
            data = await self._execute_request(SOLIS_READ_BATCH_ENDPOINT, payload)

            if data is None:
                raise SolisAPIError("Batch read failed: missing 'data' field")

            # Parse nested response arrays: [[{"cid": "123", "msg": "value"}]]
            result = {}
            result_info = {}
            if isinstance(data, list):
                for outer_item in data:
                    if isinstance(outer_item, list):
                        for item in outer_item:
                            if "cid" in item and "msg" in item:
                                result[int(item["cid"])] = item["msg"]
                                result_info[int(item["cid"])] = item

            return result, result_info

        self.check_register_access(inverter_sn)
        return await self._with_retry(read_batch_operation)

    async def encode_time_windows(self, inverter_sn, time_windows):
        """
        Encode charge/discharge time windows into CID 103 format

        Accepts time_windows dict with structure {slot_num: {charge_current, discharge_current, charge_start_time, charge_end_time, discharge_start_time, discharge_end_time, field_length}}

        Uses field_length to decide on how to encode (type 1 or type 2)
        Returns: encoded string for CID 103
        """
        if not time_windows:
            self.log(f"Warn: Solis API encode_time_windows: No time windows data provided for {inverter_sn}")
            return None

        # Determine format from first slot's field_length
        first_slot = time_windows.get(1, time_windows.get(min(time_windows.keys())))
        field_length = first_slot.get("field_length", 18)  # Default to variant 1

        # Never encode a current above what the inverter can deliver at its rated power (issue #5187)
        rated_current = self.get_rated_current(inverter_sn)

        def encoded_current(slot_data, key):
            """Return a slot current as CID 103 holds it, in whole amps and no higher than the inverter's rating."""
            current = int(slot_data.get(key, 0))
            if rated_current is not None:
                current = min(current, int(rated_current))
            return str(current)

        fields = []

        if field_length == 18:
            # Variant 1: 6 fields per slot (charge_current, discharge_current, charge_start, charge_end, discharge_start, discharge_end)
            self.log(f"Solis API: Encoding time windows variant 1 (18 fields) for {inverter_sn}")
            for slot_index in range(1, 4):  # Slots 1-3
                slot_data = time_windows.get(slot_index, {})

                # Extract fields with defaults
                charge_current = encoded_current(slot_data, "charge_current")
                discharge_current = encoded_current(slot_data, "discharge_current")
                charge_start = slot_data.get("charge_start_time", "00:00")
                charge_end = slot_data.get("charge_end_time", "00:00")
                discharge_start = slot_data.get("discharge_start_time", "00:00")
                discharge_end = slot_data.get("discharge_end_time", "00:00")

                # Add 6 fields for this slot
                fields.extend([charge_current, discharge_current, charge_start, charge_end, discharge_start, discharge_end])

        elif field_length == 12:
            # Variant 2: 4 fields per slot (charge_current, discharge_current, charge_time_slot, discharge_time_slot)
            self.log(f"Solis API: Encoding time windows variant 2 (12 fields) for {inverter_sn}")
            for slot_index in range(1, 4):  # Slots 1-3
                slot_data = time_windows.get(slot_index, {})

                # Extract fields with defaults
                charge_current = encoded_current(slot_data, "charge_current")
                discharge_current = encoded_current(slot_data, "discharge_current")
                charge_start = slot_data.get("charge_start_time", "00:00")
                charge_end = slot_data.get("charge_end_time", "00:00")
                discharge_start = slot_data.get("discharge_start_time", "00:00")
                discharge_end = slot_data.get("discharge_end_time", "00:00")

                # Combine into time slot format
                charge_time_slot = f"{charge_start}-{charge_end}"
                discharge_time_slot = f"{discharge_start}-{discharge_end}"

                # Add 4 fields for this slot
                fields.extend([charge_current, discharge_current, charge_time_slot, discharge_time_slot])
        else:
            self.log(f"Warn: Solis API encode_time_windows: Unexpected field_length {field_length} for {inverter_sn}")
            return None

        # Join fields with commas
        encoded = ",".join(fields)
        self.log(f"Solis API: Encoded time windows for {inverter_sn}: {encoded}")

        return encoded

    def decode_slot_v2(self, inverter_sn, slot):
        """One TOU V2 slot from its cached registers, in the same format as decode_time_windows().

        A register holding something that is not a value of its kind gives its fields the usual default, and
        names them in "unread": the default is only a placeholder, not a setting to write back (issue #5190).
        A register not in the cache at all gives the default alone.

        A parallel master's slot current is the whole group's (issue #5556). Its own share is what is left once
        the slaves' currents are taken off, the same ones parallel_slot_current() adds back on the next write, so
        an unchanged schedule decodes to an unchanged register. Not the total, which that write would add the
        slaves' shares to again, and not an even split, as each member is planned at its own rate and an idle
        slave adds nothing. The slaves are decoded first (see inverters_masters_last()); one not yet decoded
        adds nothing either way.

        Args:
            inverter_sn: Inverter serial number
            slot: Slot number, 1-6

        Returns: The slot's fields as a dict
        """
        registers = self.cached_values.get(inverter_sn, {})
        slot_data = {}
        unread = set()
        for direction, current_cid, time_cid, soc_cid, enable_cid in (
            ("charge", SOLIS_CID_CHARGE_CURRENT[slot - 1], SOLIS_CID_CHARGE_TIME[slot - 1], SOLIS_CID_CHARGE_SOC_BASE + (slot - 1), SOLIS_CID_CHARGE_ENABLE_BASE + (slot - 1)),
            ("discharge", SOLIS_CID_DISCHARGE_CURRENT[slot - 1], SOLIS_CID_DISCHARGE_TIME[slot - 1], SOLIS_CID_DISCHARGE_SOC[slot - 1], SOLIS_CID_DISCHARGE_ENABLE_BASE + (slot - 1)),
        ):
            current = parse_cid_number(registers.get(current_cid, "0"), minimum=0)
            if current is None:
                unread.add(f"{direction}_current")
            slot_data[f"{direction}_current"] = self.parallel_master_share(inverter_sn, slot, direction, current or 0)

            times = parse_slot_times(registers.get(time_cid, "00:00-00:00"))
            if times is None:
                unread.update((f"{direction}_start_time", f"{direction}_end_time"))
                times = ("00:00", "00:00")
            slot_data[f"{direction}_start_time"], slot_data[f"{direction}_end_time"] = times

            soc = parse_cid_number(registers.get(soc_cid, "0"), minimum=0, maximum=100)
            if soc is None:
                unread.add(f"{direction}_soc")
            slot_data[f"{direction}_soc"] = soc or 0.0

            enable = parse_cid_int(registers.get(enable_cid, "0"), minimum=0, maximum=1)
            if enable is None:
                unread.add(f"{direction}_enable")
            slot_data[f"{direction}_enable"] = enable or 0

        slot_data["field_length"] = 0  # Indicate v2 format
        if unread:
            slot_data["unread"] = unread
        return slot_data

    async def decode_time_windows_v2(self, inverter_sn):
        """Decode all six TOU V2 slots from the cached registers into the in-memory schedule, and return them."""
        result = {slot: self.decode_slot_v2(inverter_sn, slot) for slot in range(1, 7)}
        self.charge_discharge_time_windows[inverter_sn] = result
        self.schedules_loaded.add(inverter_sn)
        self.log("Solis API: Decoded time windows v2 for {}: {}".format(inverter_sn, result))  # Debug log
        unread = [f"slot {slot} {field}" for slot, slot_data in result.items() for field in sorted(slot_data.get("unread", ()))]
        if unread:
            self.log(f"Warn: Solis API: {len(unread)} slot settings on {inverter_sn} can't be read, so they are not written until they can be or Predbat sets them: {', '.join(unread)}")
        return result

    def fill_unread_slot_fields(self, inverter_sn):
        """Take slot settings that could not be read when the schedule was decoded from the registers that can be read now.

        Only a field still marked unread is filled: one Predbat has set since is its own (see set_slot_schedule_field()).
        """
        with self.schedule_lock:
            for slot, slot_data in self.charge_discharge_time_windows.get(inverter_sn, {}).items():
                unread = slot_data.get("unread")
                if not unread:
                    continue
                latest = self.decode_slot_v2(inverter_sn, slot)
                readable = unread - latest.get("unread", set())
                if not readable:
                    continue
                slot_data.update({field: latest[field] for field in readable})
                unread -= readable
                if not unread:
                    del slot_data["unread"]
                self.log(f"Solis API: Slot {slot} on {inverter_sn} can be read now: {', '.join(sorted(readable))}")

    async def reset_charge_windows_if_needed(self, inverter_sn):
        """
        Predbat only uses 1 slot so disable the others to avoid conflicts.
        """
        slots_to_check = range(2, 7)

        for slot in slots_to_check:
            slot_data = self.charge_discharge_time_windows.get(inverter_sn, {}).get(slot)
            if not slot_data:
                continue
            slot_data["charge_start_time"] = "00:00"
            slot_data["charge_end_time"] = "00:00"
            slot_data["discharge_start_time"] = "00:00"
            slot_data["discharge_end_time"] = "00:00"
            slot_data["charge_enable"] = 0
            slot_data["discharge_enable"] = 0

    @writes
    async def resolve_discharge_soc_floor(self, inverter_sn, target_soc):
        """Return the lowest discharge slot cut-off SOC the inverter will actually accept.

        The inverter refuses any discharge slot cut-off below the battery recovery SOC
        (CID 7229), and refuses to take a recovery SOC below the over-discharge SOC
        (CID 158) plus one. A refused write is silent - the control API answers with
        code 0 and the register keeps its previous value - so a slot can sit at a stale
        cut-off far above the target and never force export at all.

        Where the recovery SOC is higher than the inverter's own minimum it is lowered
        towards the target first, so only the unavoidable one percent is given up. The
        over-discharge SOC is never written here, leaving the battery protection floor
        where the user set it.

        A recovery SOC reading at or below the over-discharge SOC, or above 100, cannot be
        right, yet most inverters report one - 0, 1, the over-discharge SOC itself or 65521
        (issue #5187). Such a reading is replaced by over-discharge + 1, where the inverter
        holds the recovery SOC, and is never written back.

        Args:
            inverter_sn: Inverter serial number
            target_soc: Cut-off SOC Predbat wants for the discharge slot, as a percentage

        Returns: The cut-off SOC to write, which is target_soc or the lowest value above it the inverter will take
        """
        values = self.cached_values.get(inverter_sn, {})

        # Cache only - the infrequent poll runs before the first control write, so a missing
        # value means we cannot tell where the floor is and the target is left alone
        recovery_soc = parse_cid_int(values.get(SOLIS_CID_BATTERY_RECOVERY_SOC))
        # The inverter will not accept a recovery SOC at or below the over-discharge SOC
        over_discharge_soc = parse_cid_int(values.get(SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC), minimum=0, maximum=100)

        recovery_reading = recovery_soc
        if recovery_soc is not None and (recovery_soc > 100 or (over_discharge_soc is not None and recovery_soc <= over_discharge_soc)):
            recovery_soc = (over_discharge_soc + 1) if over_discharge_soc is not None else None
        if recovery_soc is None or target_soc >= recovery_soc:
            return target_soc
        if recovery_soc != recovery_reading:
            self.log(f"Solis API: Recovery SOC on {inverter_sn} reads {recovery_reading}%, which cannot be right with over-discharge SOC at {over_discharge_soc}%, so taking it as {recovery_soc}%")

        hard_floor = (over_discharge_soc + 1) if over_discharge_soc is not None else recovery_soc

        wanted_recovery = max(target_soc, hard_floor)
        if wanted_recovery < recovery_soc:
            self.log(f"Solis API: Discharge target {target_soc}% is below recovery SOC {recovery_soc}% on {inverter_sn}, lowering recovery SOC to {wanted_recovery}%")
            if await self.read_and_write_cid(inverter_sn, SOLIS_CID_BATTERY_RECOVERY_SOC, wanted_recovery, field_description="battery recovery SOC"):
                recovery_soc = wanted_recovery
            else:
                # Re-read rather than trust the requested value, the write may have been refused
                recovery_soc = parse_cid_int(self.cached_values.get(inverter_sn, {}).get(SOLIS_CID_BATTERY_RECOVERY_SOC), recovery_soc)

        if target_soc < recovery_soc:
            self.log(f"Solis API: Clamping discharge slot SOC from {target_soc}% to {recovery_soc}% on {inverter_sn}, the inverter will not discharge below its recovery SOC")
            return recovery_soc
        return target_soc

    def get_rated_current(self, inverter_sn):
        """Return the battery current the inverter can deliver at its rated power, in whole amps, or None if its size is unknown.

        The rating is inverterDetail power - the sensor published as inverter_size and bound to
        inverter_limit - converted at get_nominal_voltage(), which holds still on an LV pack.
        Floored to whole amps so the capped value is never above the rating, and so an HV pack,
        converted at its live voltage, does not produce a new value to write every cycle.
        """
        detail = self.inverter_details.get(inverter_sn, {})
        try:
            power = float(detail.get("power"))
        except (ValueError, TypeError):
            return None
        unit = str(detail.get("powerStr") or "kW").strip().lower()
        if unit == "kw":
            power *= 1000.0
        elif unit != "w":
            return None
        if power <= 0:
            return None
        return float(int(round(power / self.get_nominal_voltage(inverter_sn), 6)))

    def restore_refused_slot_write(self, inverter_sn, slot, direction, kind, cid, attempted):
        """Put a slot enable or time the inverter refused back to the value it still holds.

        The slot controls then show the inverter's value, so Predbat sees its write did not take and
        writes it again on its next execute - rather than this component re-sending, every minute, a
        value the plan may since have moved on from. cached_values holds what the inverter reports,
        refreshed by read_and_write_cid()'s read-back.

        Only restored while the schedule still holds the value that was attempted: slot events are
        applied on the caller's loop, so a newer request can arrive during the write and must win.
        The check and the update are made under schedule_lock so no event lands between them.

        A time is restored as a whole start-end pair, because that is how the inverter holds it.
        Predbat programs a slot as two select writes, start then end, back to back in
        adjust_force_export(); with slot events applied immediately the end lands well under a
        second after the start. The restore only happens once a refused cloud write returns, some
        15-20s after run() copied the schedule, so by then the schedule holds the whole new window
        and the check above leaves it alone. The one way the end can arrive after a restore is for
        the start event to have been queued - only before the first decode - in which case the
        slot shows the inverter's start with Predbat's end until Predbat's next execute rewrites both.
        """
        inverter_value = str(self.cached_values.get(inverter_sn, {}).get(cid, ""))
        with self.schedule_lock:
            slot_data = self.charge_discharge_time_windows.get(inverter_sn, {}).get(slot)
            if slot_data is None:
                return
            if kind == "enable":
                if inverter_value not in ("0", "1") or not slot_data.get(f"{direction}_enable"):
                    return
                restored = {f"{direction}_enable": int(inverter_value)}
            else:
                inverter_times = inverter_value.split("-")
                if len(inverter_times) != 2 or f"{slot_data.get(f'{direction}_start_time')}-{slot_data.get(f'{direction}_end_time')}" != attempted:
                    return
                restored = {f"{direction}_start_time": inverter_times[0], f"{direction}_end_time": inverter_times[1]}
            slot_data.update(restored)
        self.log(f"Warn: Solis API: {direction} slot {slot} {kind} was not accepted by {inverter_sn}, showing the inverter's {inverter_value} so Predbat writes it again")

    def defer_slot_direction(self, inverter_sn, slot, slot_data, current_time):
        """The direction of a TOU V2 slot to leave unwritten this cycle, logged when that changes.

        See slot_direction_to_defer(). Logged once per change of direction or of the held-back window's times,
        rather than every cycle, as the write runs each minute. Nothing here decides the next cycle: the held-back
        window is written as the schedule holds it whenever it takes the slot, so a window moved while held back
        goes out at its new times, and a restart (which decodes the schedule from the registers) holds it back again
        once Predbat re-arms it.

        Args:
            inverter_sn: Inverter serial number
            slot: Slot number, 1-6
            slot_data: That slot of the schedule being written
            current_time: Time now, as "HH:MM"

        Returns: "charge", "discharge" or None
        """
        deferred = slot_direction_to_defer(current_time, slot_data)
        key = (inverter_sn, slot)
        if not deferred:
            self.slot_direction_deferred.pop(key, None)
            return None
        held = (deferred, slot_data.get(f"{deferred}_start_time"), slot_data.get(f"{deferred}_end_time"))
        if held != self.slot_direction_deferred.get(key):
            other = "discharge" if deferred == "charge" else "charge"
            self.log(
                f"Solis API: Holding back {deferred} slot {slot} ({held[1]}-{held[2]}) on {inverter_sn} until the {other} window "
                f"({slot_data.get(f'{other}_start_time')}-{slot_data.get(f'{other}_end_time')}) is over, as TOU V2 keeps only one of a slot's charge and discharge enabled"
            )
            self.slot_direction_deferred[key] = held
        return deferred

    def is_holding_in_charge_slot(self, inverter_sn, slot_data):
        """True when slot_data is a charge slot open now with the battery already at its target SOC.

        That is what a freeze charge looks like here - Predbat keeps the charge window with the target at the
        current SoC - and what the end of a charge looks like once the target is reached. The slot keeps the
        battery from discharging, so with grid charging off it holds without importing to top up. Once holding,
        a dip of up to SOLIS_HOLD_HYSTERESIS below the target stays in the hold, so the mode does not flip
        (and re-import the dip) across the target boundary; the answer is remembered for the next call.

        Args:
            inverter_sn: Inverter serial number
            slot_data: The charge slot to check, or None when no charge slot is open

        Returns: True when the slot is only holding the battery
        """
        holding_before = self.charge_slot_holding.get(inverter_sn, False)
        holding = False
        # A target that could not be read says nothing about whether the battery is at it
        if slot_data and slot_data.get("charge_enable", 0) and "charge_soc" not in slot_data.get("unread", ()):
            current_time = self.now_utc_exact.strftime("%H:%M")  # Local time, as the slot times are
            if time_in_window(current_time, slot_data.get("charge_start_time", "00:00"), slot_data.get("charge_end_time", "00:00")):
                try:
                    battery_soc = float(self.inverter_details.get(inverter_sn, {}).get("batteryCapacitySoc"))
                    charge_soc = float(slot_data.get("charge_soc", 100))
                    holding = battery_soc >= charge_soc - (SOLIS_HOLD_HYSTERESIS if holding_before else 0)
                except (TypeError, ValueError):
                    holding = False
        self.charge_slot_holding[inverter_sn] = holding
        return holding

    @writes
    async def set_hold_storage_mode(self, inverter_sn):
        """Set the storage mode for a charge slot that is only holding the battery: Self-Use with no grid charging.

        Args:
            inverter_sn: Inverter serial number
        """
        self.log(f"Solis API: In a charge slot at its target SOC on {inverter_sn}, setting storage mode to 'Self-Use - No Grid Charging' so it holds without importing")
        await self.set_storage_mode_if_needed(inverter_sn, "Self-Use - No Grid Charging")

    def slot_current_limits(self, inverter_sn, include_probed=True, group=False):
        """The most a V2 slot current may be set to in each direction, with every input that decided it.

        The cap starts from the battery limit register (CID 7224 charge, 7226 discharge - read as is,
        not multiplied by the pack count, and SOLIS_SLOT_CURRENT_DEFAULT_AMPS when it has not been
        read). That is the battery-side cap.

        The sysCommand min/max SolisCloud returns with each slot register is deliberately not used
        (issue #5068). It is a UI definition for a list of model codes (its productModel), and the
        cloud hands back one for other models: an S5-EH1P5K-L (model 3104) was given the 60A limit
        of models 3101/3102 while its slots 2-6 held 100A, which held its exports to about 3.6kW.
        The probe measures what the slots really accept instead.

        Then, once ensure_slot_current_probed() has measured what the slots really accept, the cap is
        held to that ceiling. Until then it is held to the rated current instead - an estimate that
        can be too high (a 3.6kW inverter rated for 75A keeps only 60A, issue #5187) or too low (an
        8kW hybrid rated for 156A takes 180A, charging from PV), so a measured ceiling replaces it.

        Returns a dict: for each of "charge" and "discharge", "<direction>_register" (the raw register
        value, None when not read), "<direction>_base" (the starting point), "<direction>_battery" (the
        battery-side cap), "<direction>_probed" (the measured ceiling, None when not probed) and
        "<direction>" (the cap); plus "rated" (None when the size is unknown) and "rated_capped"
        (whether the rated current lowered a cap). include_probed=False leaves the measured ceiling
        out, which is what the probe itself starts from.

        group=True gives the caps of the slot itself rather than of this inverter's share of it, for
        writing and probing: on a parallel master (solis_parallel_slaves) the slot current is the whole
        group's (issue #5556), so the battery-side cap is solis_parallel_slot_current_max when set, and the
        rated current is the group's. It adds "parallel_slaves", the slaves sharing the slot. What Predbat
        plans with stays per inverter (slot_power_limits()), as each member is planned on its own.
        """
        values = self.cached_values.get(inverter_sn, {})
        limits = {}
        for direction, register_cid in (("charge", SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT), ("discharge", SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT)):
            # This feeds publish_entities() as well as the write path, so an unreadable register is
            # treated as not read rather than raising and stopping everything from being published
            register = values.get(register_cid)
            base = parse_cid_number(register, minimum=0)
            if base is None:
                register, base = None, SOLIS_SLOT_CURRENT_DEFAULT_AMPS
            limits[direction + "_register"] = register
            limits[direction + "_base"] = base
            limits[direction + "_battery"] = base
            limits[direction] = base

        rated = self.get_rated_current(inverter_sn)
        slaves = self.parallel_group_slaves(inverter_sn) if group else []
        if slaves:
            limits["parallel_slaves"] = tuple(slaves)
            if self.parallel_slot_current_max is not None:
                for direction in ("charge", "discharge"):
                    limits[direction + "_battery"] = self.parallel_slot_current_max
                    limits[direction] = self.parallel_slot_current_max
            ratings = [self.get_rated_current(sn) for sn in [inverter_sn] + slaves]
            rated = None if None in ratings else sum(ratings)
        limits["rated"] = rated
        probed = self.slot_current_probed.get(inverter_sn, {}) if include_probed else {}
        for direction in ("charge", "discharge"):
            limits[direction + "_probed"] = probed.get(direction)
        if limits["charge_probed"] is not None and limits["discharge_probed"] is not None:
            # Measured, so the rated estimate no longer applies
            limits["rated_capped"] = False
            for direction in ("charge", "discharge"):
                limits[direction] = min(limits[direction], limits[direction + "_probed"])
        else:
            limits["rated_capped"] = rated is not None and rated < max(limits["charge"], limits["discharge"])
            if limits["rated_capped"]:
                limits["charge"] = min(limits["charge"], rated)
                limits["discharge"] = min(limits["discharge"], rated)
        return limits

    def describe_slot_current_limits(self, inverter_sn, limits):
        """One log line naming each slot current cap, which input set it, and everything that went into it."""
        detail = self.inverter_details.get(inverter_sn, {})
        parts = []
        for direction in ("charge", "discharge"):
            cap = limits[direction]
            register = limits[direction + "_register"]
            probed = limits.get(direction + "_probed")
            # The lowest input wins; name it, most specific first when two agree
            if probed is not None and cap == probed:
                source = "probed ceiling"
            elif limits["rated_capped"] and cap == limits["rated"]:
                source = "rated current"
            else:
                source = "register" if register is not None else "default"
            inputs = [f"register {register}A" if register is not None else f"register not read, default {limits[direction + '_base']}A"]
            if probed is not None:
                inputs.append(f"probed max {probed}A")
            if limits.get("parallel_slaves") and limits[direction + "_battery"] != limits[direction + "_base"]:
                inputs.append(f"solis_parallel_slot_current_max {limits[direction + '_battery']}A")
                if source in ("register", "default"):
                    source = "parallel group limit"
            parts.append(f"{direction} {cap}A from the {source} ({', '.join(inputs)})")
        if limits["rated"] is not None:
            superseded = ", not used once probed" if limits.get("charge_probed") is not None and limits.get("discharge_probed") is not None else ""
            if limits.get("parallel_slaves"):
                rated_text = f"rated {limits['rated']}A for the group{superseded}"
            else:
                rated_text = f"rated {limits['rated']}A from {detail.get('power')}{detail.get('powerStr') or 'kW'} at {self.get_nominal_voltage(inverter_sn)}V{superseded}"
        else:
            rated_text = "rated current unknown"
        group_text = f" for its parallel group with {', '.join(limits['parallel_slaves'])}" if limits.get("parallel_slaves") else ""
        return f"Solis API: Slot current limits for {inverter_sn}{group_text}: {', '.join(parts)}; {rated_text}"

    def slot_power_limits(self, inverter_sn):
        """The most each direction's slot can be set to, in watts - what Predbat should plan with.

        The slot current cap from slot_current_limits() (the battery limit register, the rated
        current and any probed ceiling) at get_nominal_voltage(). The raw CID 7224/7226 limits are
        not what a slot can deliver: a 3.6kW inverter reads 100A (4800W) there and keeps 60A (issue
        #5187). None for a direction whose register has not been read, as there is no figure yet.
        A parallel master with its slaves folded in (folded_slaves_of()) is planned for the whole group, so
        its limits are the group slot's, the same caps the slot is written with.
        """
        limits = self.slot_current_limits(inverter_sn, group=bool(self.folded_slaves_of(inverter_sn)))
        voltage = self.get_nominal_voltage(inverter_sn)
        return {direction: int(limits[direction] * voltage) if limits[direction + "_register"] is not None else None for direction in ("charge", "discharge")}

    def log_slot_current_limits(self, inverter_sn, limits):
        """Log the slot current limits when they differ from what was last logged for this inverter.

        Compared on the limits themselves, not the line: the line names the conversion voltage,
        which on an HV pack is the live reading and moves every cycle.
        """
        key = tuple(sorted(limits.items()))
        if self.slot_limits_logged.get(inverter_sn) != key:
            self.slot_limits_logged[inverter_sn] = key
            self.log(self.describe_slot_current_limits(inverter_sn, limits))

    def describe_inverter_detail(self, inverter_sn, detail):
        """One log line with the inverterDetail fields that matter when debugging limits, allow-listed by name."""
        fields = [f"{key}={detail[key]!r}" for key in sorted(detail) if SOLIS_DETAIL_SUMMARY_PATTERN.search(key) and not isinstance(detail[key], (dict, list))]
        packs = self.parallel_battery_count.get(inverter_sn, 1)
        return f"Solis API: Inverter {inverter_sn} details: {', '.join(fields) or 'none of the summary fields reported'}; {packs} battery pack(s)"

    async def load_slot_current_probes(self):
        """Load the slot current ceilings learned on an earlier run, so a known inverter is not probed again.

        Marked loaded only once the load has actually happened - a storage error is retried at the next
        hourly poll, and ensure_slot_current_probed() waits for it, so a transient failure cannot lead to
        a fresh probe overwriting what was saved.
        """
        if self.slot_current_probes_loaded:
            return
        if not self.storage:
            self.slot_current_probes_loaded = True
            return
        try:
            data = await self.storage.load("solis", "slot_current_limits")
        except Exception as e:
            self.log("Warn: Solis API: Could not load the probed slot current limits, will try again: {}".format(e))
            return
        self.slot_current_probes_loaded = True
        if not isinstance(data, dict):
            if data is not None:
                self.log("Warn: Solis API: Ignoring unreadable probed slot current limits: {}".format(data))
            return
        for inverter_sn, probed in data.items():
            try:
                entry = {direction: float(probed[direction]) for direction in ("charge", "discharge")}
                entry["probed_at"] = probed.get("probed_at")
                if probed.get("upper") is not None:
                    entry["upper"] = {direction: float(probed["upper"][direction]) for direction in ("charge", "discharge")}
            except (AttributeError, KeyError, TypeError, ValueError):
                self.log("Warn: Solis API: Ignoring an unreadable probed slot current limit for {}: {}".format(inverter_sn, probed))
                continue
            self.slot_current_probed[inverter_sn] = entry

    async def save_slot_current_probes(self):
        """Save the learned slot current ceilings so a restart does not probe again."""
        if not self.storage:
            return
        try:
            await self.storage.save("solis", "slot_current_limits", self.slot_current_probed, format="json", expiry=None)
        except Exception as e:
            self.log("Warn: Solis API: Could not save the probed slot current limits: {}".format(e))

    def slot_probe_due(self, inverter_sn):
        """Whether this inverter's slot current ceiling needs probing: never learned, or learned over SOLIS_SLOT_PROBE_REFRESH_SECONDS ago."""
        probed = self.slot_current_probed.get(inverter_sn)
        if not probed or self.slot_probe_upper_changed(inverter_sn):
            return True
        try:
            probed_at = datetime.fromisoformat(probed.get("probed_at"))
        except (TypeError, ValueError):
            return True  # No usable time, so its age is unknown
        return (self.now_utc_exact - probed_at).total_seconds() >= SOLIS_SLOT_PROBE_REFRESH_SECONDS

    def slot_probe_upper(self, inverter_sn, group=True):
        """The most the probe may try in each direction: the battery-side caps of the slot (see slot_current_limits())."""
        limits = self.slot_current_limits(inverter_sn, include_probed=False, group=group)
        return {direction: limits[direction + "_battery"] for direction in ("charge", "discharge")}

    def slot_probe_upper_changed(self, inverter_sn):
        """Whether the known ceiling was probed against a different upper limit than applies now, so it must be probed afresh.

        A ceiling found at the old upper limit says nothing about what lies above it: a parallel master probed
        at its own 135A before solis_parallel_slot_current_max raised it to 270A would otherwise hold the group
        at 135A for up to a day, and a re-check would climb from there 1A at a time (issue #5556). A ceiling
        saved before the upper limit was recorded was probed against the inverter's own caps.
        """
        probed = self.slot_current_probed.get(inverter_sn)
        if not probed:
            return False
        # Unread registers give the default caps, which say nothing about what the ceiling was probed against
        limits = self.slot_current_limits(inverter_sn, include_probed=False)
        if limits["charge_register"] is None or limits["discharge_register"] is None:
            return False
        saved = probed.get("upper") or self.slot_probe_upper(inverter_sn, group=False)
        current = self.slot_probe_upper(inverter_sn)
        return any(float(saved[direction]) != float(current[direction]) for direction in ("charge", "discharge"))

    def find_probe_slot(self, inverter_sn):
        """A slot Predbat does not drive with neither its charge nor discharge enabled, or None - the highest is used first."""
        windows = self.charge_discharge_time_windows.get(inverter_sn, {})
        for slot in range(6, 1, -1):
            slot_data = windows.get(slot)
            # Not a slot whose registers could not all be read: it may be in use
            if slot_data and not slot_data.get("unread") and not slot_data.get("charge_enable", 0) and not slot_data.get("discharge_enable", 0):
                return slot
        return None

    @writes
    async def probe_slot_write(self, inverter_sn, cid, value, field_description):
        """Write one probe value and say whether the inverter kept it: True, False when it refused it, or None for no verdict.

        A refusal is only ever concluded from an answer: the write is acknowledged and the register,
        read again after verify_settle_seconds, still holds the value it had before - which is what
        this inverter family does with a current above its ceiling. Anything else - an error, no
        reply, an offline datalogger, or the register changing to something else - is no verdict,
        so an unreachable inverter can never be mistaken for one that refuses every current.
        """
        try:
            old_value, _ = await self.read_cid(inverter_sn, cid)
            if cid_value_matches(old_value, value):
                return True
            # A candidate current is written as the inverter shows it: "60", or "62.5" on a half amp
            written = f"{value:g}" if isinstance(value, float) else str(value)
            if not await self.write_cid(inverter_sn, cid, written, old_value=old_value, field_description=field_description):
                return None
            read_back, _ = await self.read_cid(inverter_sn, cid)
            if not cid_value_matches(read_back, value):
                await asyncio.sleep(self.verify_settle_seconds)
                read_back, _ = await self.read_cid(inverter_sn, cid)
            if cid_value_matches(read_back, value):
                self.log(f"Solis API: {field_description} on {inverter_sn}: kept")
                return True
            if cid_value_matches(read_back, old_value):
                # A refusal is saved for a day, so give a slow relay one more settle before calling it one
                await asyncio.sleep(self.verify_settle_seconds)
                read_back, _ = await self.read_cid(inverter_sn, cid)
                if cid_value_matches(read_back, value):
                    self.log(f"Solis API: {field_description} on {inverter_sn}: kept, after a second settle")
                    return True
                if cid_value_matches(read_back, old_value):
                    self.log(f"Solis API: {field_description} on {inverter_sn}: refused, still {read_back}")
                    return False
            self.log(f"Warn: Solis API: Probe of CID {cid} on {inverter_sn} wrote {value} and read back {read_back}, neither that nor the {old_value} it held - no verdict")
            return None
        except Exception as e:
            self.log(f"Warn: Solis API: Probe of CID {cid} on {inverter_sn} got no answer: {e}")
            return None

    @writes
    async def probe_slot_current_ceiling(self, inverter_sn, direction, slot, start, upper):
        """Find the most one direction's slot current may be set to, on a disabled slot, then restore it.

        Writes start first - the battery-side cap on a first probe, the known ceiling on a re-check.
        If it is refused, steps down SOLIS_SLOT_PROBE_STEP_DOWN_AMPS at a time until one is kept;
        then steps up 1A at a time until one is refused or upper (the battery-side cap, never
        exceeded) is reached, and finally tries SOLIS_SLOT_PROBE_FINE_STEP_AMPS above that, so a
        ceiling on a half amp (62.5A) is found too. A first probe whose start is kept is done in one
        write, and a re-check that finds the ceiling unchanged in three.
        Returns None - nothing learned - if any write gets no verdict, or if every current down to
        SOLIS_SLOT_PROBE_MIN_AMPS is refused, which is not a ceiling any real inverter has.
        """
        cid = (SOLIS_CID_CHARGE_CURRENT if direction == "charge" else SOLIS_CID_DISCHARGE_CURRENT)[slot - 1]
        try:
            original, _ = await self.read_cid(inverter_sn, cid)
        except Exception as e:
            self.log(f"Warn: Solis API: Could not read {direction} slot {slot} current on {inverter_sn} to probe it: {e}")
            return None

        async def attempt(amps):
            """Write one candidate current."""
            return await self.probe_slot_write(inverter_sn, cid, amps, f"probe {direction} slot {slot} current {amps:g}A")

        try:
            upper = float(upper)
            amps = min(float(start), upper)
            verdict = await attempt(amps)
            if verdict is None:
                return None
            if verdict:
                refused = upper + 1  # Nothing above the battery-side cap is tried
            else:
                refused = amps
            while not verdict:
                amps -= SOLIS_SLOT_PROBE_STEP_DOWN_AMPS
                if amps < SOLIS_SLOT_PROBE_MIN_AMPS:
                    self.log(f"Warn: Solis API: {inverter_sn} refused every {direction} slot current down to {amps + SOLIS_SLOT_PROBE_STEP_DOWN_AMPS:g}A - not a real ceiling, nothing learned")
                    return None
                verdict = await attempt(amps)
                if verdict is None:
                    return None
                if verdict:
                    break
                refused = amps
            while amps + 1 < refused:
                verdict = await attempt(amps + 1)
                if verdict is None:
                    return None
                if not verdict:
                    refused = amps + 1
                    break
                amps += 1
            # Some ceilings sit on a half amp, so one step finer before settling
            fine = amps + SOLIS_SLOT_PROBE_FINE_STEP_AMPS
            if fine < refused and fine <= upper:
                verdict = await attempt(fine)
                if verdict is None:
                    return None
                if verdict:
                    amps = fine
            return amps
        finally:
            if await self.probe_slot_write(inverter_sn, cid, original, f"restore {direction} slot {slot} current") is not True:
                self.log(f"Warn: Solis API: Could not restore {direction} slot {slot} current on {inverter_sn} to {original} after probing it")

    @writes
    async def ensure_slot_current_probed(self, inverter_sn):
        """Learn the most this inverter's slot currents may be set to, once, by probing a disabled slot (issue #5187).

        The inverter enforces a slot current ceiling it does not report - a 3.6kW S5-EH1P3.6K-L reads
        100A in CID 7224/7226 and refused anything over 60A, on enabled and disabled slots alike, in
        both directions - and a refused write leaves the slot Predbat drives at whatever it held,
        0A during an export. Predbat only drives slot 1, so a slot with neither direction enabled can
        be written without touching the running schedule. Only saved once both directions have a
        verdict; a probe that learns nothing is tried again after SOLIS_SLOT_PROBE_RETRY_SECONDS,
        doubling on each further failure up to a day. The ceiling is semi-static: a new inverter is
        probed straight away, a known one only once its result is a day old, and a failed re-check
        keeps the ceiling it already had. Nothing is probed until the saved ceilings have loaded, and
        while read-only is on the probe stays pending, running on the first cycle after it is off.
        """
        if not self.control_enable or not self.slot_current_probes_loaded or not self.slot_probe_due(inverter_sn):
            return
        retry_at = self.slot_probe_retry_at.get(inverter_sn)
        if retry_at is not None and self.now_utc_exact < retry_at:
            return
        if not self.is_battery_inverter(inverter_sn) or not self.is_tou_v2_mode(inverter_sn):
            return
        limits = self.slot_current_limits(inverter_sn, include_probed=False, group=True)
        if limits["charge_register"] is None or limits["discharge_register"] is None:
            return  # The probe starts from the registers, so wait until they have been read
        slot = self.find_probe_slot(inverter_sn)
        if slot is None:
            if inverter_sn not in self.slot_probe_no_slot_logged:
                self.slot_probe_no_slot_logged.add(inverter_sn)
                self.log(f"Solis API: No disabled slot on {inverter_sn} to probe the slot current ceiling on, keeping the {limits['charge']}A/{limits['discharge']}A caps")
            return
        # Read-only means no writes at all, the probe's included: it stays pending until writes are allowed again
        if self.get_state_wrapper(f"switch.{self.prefix}_set_read_only", default="off") == "on":
            if inverter_sn not in self.slot_probe_pending_logged:
                self.slot_probe_pending_logged.add(inverter_sn)
                self.log(f"Solis API: Slot current probe on {inverter_sn} is pending until read-only is turned off")
            return
        self.slot_probe_pending_logged.discard(inverter_sn)

        # A first probe starts at the battery-side cap, not the rated estimate, which can be below
        # what the inverter really takes; a re-check starts at the known ceiling, so an unchanged
        # one costs two writes rather than a fresh search
        known = {} if self.slot_probe_upper_changed(inverter_sn) else self.slot_current_probed.get(inverter_sn) or {}
        starts = {direction: known.get(direction, limits[direction + "_battery"]) for direction in ("charge", "discharge")}
        self.log(f"Solis API: {'Re-checking' if known else 'Probing'} the slot current ceiling on {inverter_sn} using disabled slot {slot}, starting at charge {starts['charge']}A and discharge {starts['discharge']}A (battery limits {limits['charge_battery']}A/{limits['discharge_battery']}A)")
        probed = {}
        for direction in ("charge", "discharge"):
            ceiling = await self.probe_slot_current_ceiling(inverter_sn, direction, slot, starts[direction], limits[direction + "_battery"])
            if ceiling is None:
                failures = self.slot_probe_failures.get(inverter_sn, 0) + 1
                self.slot_probe_failures[inverter_sn] = failures
                wait = min(SOLIS_SLOT_PROBE_RETRY_SECONDS * (2 ** (failures - 1)), SOLIS_SLOT_PROBE_REFRESH_SECONDS)
                self.slot_probe_retry_at[inverter_sn] = self.now_utc_exact + timedelta(seconds=wait)
                kept = self.slot_current_probed.get(inverter_sn)
                keeping = f", keeping charge {kept['charge']}A, discharge {kept['discharge']}A" if kept else ""
                self.log(f"Warn: Solis API: Slot current probe on {inverter_sn} abandoned ({direction} had no verdict){keeping}, will try again in {wait // 3600}h")
                return
            probed[direction] = ceiling
        self.slot_probe_failures.pop(inverter_sn, None)
        self.slot_probe_retry_at.pop(inverter_sn, None)
        probed["probed_at"] = self.now_utc_exact.isoformat()
        probed["upper"] = {direction: limits[direction + "_battery"] for direction in ("charge", "discharge")}
        self.slot_current_probed[inverter_sn] = probed
        self.log(f"Solis API: Slot current ceiling on {inverter_sn} is charge {probed['charge']}A, discharge {probed['discharge']}A")
        await self.save_slot_current_probes()

    @writes
    async def write_time_windows_if_changed(self, inverter_sn):
        """Write charge/discharge time windows, SOC, and current to inverter, only if values changed from cache.
        Automatically handles V1 vs V2 modes and only writes registers that have changed.

        Args:
            inverter_sn: Inverter serial number

        Returns: True if write succeeded or no changes needed, False on error
        """

        try:
            if inverter_sn not in self.charge_discharge_time_windows:
                self.log(f"Warn: Solis API: No time windows cached for {inverter_sn}")
                return True

            #  Make a copy as we will locally modify the data before writing it
            with self.schedule_lock:
                time_windows = copy.deepcopy(self.charge_discharge_time_windows[inverter_sn])

            if self.is_tou_v2_mode(inverter_sn):
                #  V2 mode: check and write individual registers for changed values only
                slots_to_check = range(1, 7)
                success = True
                # The slot current caps: the battery limit registers, lowered to the smallest limit
                # SolisCloud advertises for any slot, then to what the inverter can deliver at its
                # rated power - CID 7224/7226 are battery limits, and a 3.6kW inverter reading 100A
                # there refused every 100A write and left its discharge slot at 0A (issue #5187).
                # Every input is logged whenever the result changes, so a refused write can be traced.
                # On a parallel master the slot is the whole group's (issue #5556), so its caps are the group's
                limits = self.slot_current_limits(inverter_sn, group=True)
                self.log_slot_current_limits(inverter_sn, limits)
                charge_current = limits["charge_base"]
                discharge_current = limits["discharge_base"]
                max_charge_current_amps = limits["charge"]
                max_discharge_current_amps = limits["discharge"]
                slot1_active = False  # Whether slot 1 has any charge/discharge window configured

                # Prep: extract active currents from slot 1 and zero out times for disabled slots
                # so that the two-pass write below has clean data to compare against.
                for slot in slots_to_check:
                    slot_data = time_windows.get(slot)
                    if not slot_data:
                        continue

                    if slot == 1:
                        # Predbat only uses slot 1, so it can indicate current here.
                        if "charge_current" not in slot_data.get("unread", ()):
                            charge_current = slot_data.get("charge_current", charge_current)
                        slot1_active = bool(slot_data.get("charge_enable", 0)) or bool(slot_data.get("discharge_enable", 0))
                        discharge_current = slot_data.get("discharge_current", discharge_current)

                    # When a slot is disabled, zero out its times so the inverter shows a clean 00:00-00:00
                    if not slot_data.get("charge_enable", 0):
                        slot_data["charge_start_time"] = "00:00"
                        slot_data["charge_end_time"] = "00:00"
                    if not slot_data.get("discharge_enable", 0):
                        slot_data["discharge_start_time"] = "00:00"
                        slot_data["discharge_end_time"] = "00:00"

                # On a parallel master the slot carries the whole group's current, so the 0A rule below goes by that
                charge_current = self.parallel_slot_current(inverter_sn, 1, "charge", charge_current)

                # Whether slot 1 is a charge slot open now with the battery at its target
                holding = self.is_holding_in_charge_slot(inverter_sn, time_windows.get(1))

                # Pass 1: Clear all disabled slots first.
                # This prevents stale times on the inverter from blocking active-slot writes due to overlap conflicts.
                for slot in slots_to_check:
                    slot_data = time_windows.get(slot)
                    if not slot_data:
                        continue

                    # Settings the schedule only holds a placeholder for, as their registers could not be read. Never
                    # written: Predbat did not ask for them. Not known to be disabled, the slot's times are left too
                    unread = slot_data.get("unread", ())

                    if not slot_data.get("charge_enable", 0) and "charge_enable" not in unread:
                        enable_cid = SOLIS_CID_CHARGE_ENABLE_BASE + (slot - 1)
                        cached_enable = self.cached_values.get(inverter_sn, {}).get(enable_cid)
                        if cached_enable != "0":
                            result = await self.read_and_write_cid(inverter_sn, enable_cid, "0", field_description=f"charge slot {slot} enable")
                            success &= result
                        time_cid = SOLIS_CID_CHARGE_TIME[slot - 1]
                        cached_time = self.cached_values.get(inverter_sn, {}).get(time_cid)
                        if cached_time != "00:00-00:00" and not unread_times(unread, "charge"):
                            result = await self.read_and_write_cid(inverter_sn, time_cid, "00:00-00:00", field_description=f"charge slot {slot} time")
                            success &= result

                    if not slot_data.get("discharge_enable", 0) and "discharge_enable" not in unread:
                        enable_cid = SOLIS_CID_DISCHARGE_ENABLE_BASE + (slot - 1)
                        cached_enable = self.cached_values.get(inverter_sn, {}).get(enable_cid)
                        if cached_enable != "0":
                            result = await self.read_and_write_cid(inverter_sn, enable_cid, "0", field_description=f"discharge slot {slot} enable")
                            success &= result
                        time_cid = SOLIS_CID_DISCHARGE_TIME[slot - 1]
                        cached_time = self.cached_values.get(inverter_sn, {}).get(time_cid)
                        if cached_time != "00:00-00:00" and not unread_times(unread, "discharge"):
                            result = await self.read_and_write_cid(inverter_sn, time_cid, "00:00-00:00", field_description=f"discharge slot {slot} time")
                            success &= result

                # Pass 2: Write active slot settings (enable, time, SOC, current).
                # By this point all disabled slots should have been cleared on the inverter,
                # so there is no risk of a time-overlap rejection from the API.
                # A slot asked for both directions gives it to one and leaves the other unwritten (issue #6210),
                # here only: the schedule Predbat sees keeps both, so it does not re-arm the one held back.
                current_time = self.now_utc_exact.strftime("%H:%M")  # Local time, as active_window_key() uses
                for slot in slots_to_check:
                    slot_data = time_windows.get(slot)
                    if not slot_data:
                        continue

                    unread = slot_data.get("unread", ())
                    deferred = self.defer_slot_direction(inverter_sn, slot, slot_data, current_time)

                    if slot_data.get("charge_enable", 0) and deferred != "charge":
                        # Check and write charge enable if changed
                        enable_cid = SOLIS_CID_CHARGE_ENABLE_BASE + (slot - 1)
                        cached_enable = self.cached_values.get(inverter_sn, {}).get(enable_cid)
                        if cached_enable != "1":
                            result = await self.read_and_write_cid(inverter_sn, enable_cid, "1", field_description=f"charge slot {slot} enable")
                            success &= result
                            if not result:
                                self.restore_refused_slot_write(inverter_sn, slot, "charge", "enable", enable_cid, "1")

                        # Check and write charge time if changed
                        if "charge_start_time" in slot_data and "charge_end_time" in slot_data and not unread_times(unread, "charge"):
                            time_cid = SOLIS_CID_CHARGE_TIME[slot - 1]
                            new_time_str = f"{slot_data['charge_start_time']}-{slot_data['charge_end_time']}"
                            cached_time = self.cached_values.get(inverter_sn, {}).get(time_cid)
                            if cached_time != new_time_str:
                                result = await self.read_and_write_cid(inverter_sn, time_cid, new_time_str, field_description=f"charge slot {slot} time")
                                success &= result
                                if not result:
                                    self.restore_refused_slot_write(inverter_sn, slot, "charge", "time", time_cid, new_time_str)

                        # Check and write charge SOC if changed
                        if "charge_soc" in slot_data and "charge_soc" not in unread:
                            soc_cid = SOLIS_CID_CHARGE_SOC_BASE + (slot - 1)
                            new_soc_str = str(int(slot_data['charge_soc']))
                            cached_soc = self.cached_values.get(inverter_sn, {}).get(soc_cid)
                            if cached_soc != new_soc_str:
                                result = await self.read_and_write_cid(inverter_sn, soc_cid, new_soc_str, field_description=f"charge slot {slot} SOC")
                                success &= result

                        # Check and write charge current if changed
                        if "charge_current" in slot_data and "charge_current" not in unread:
                            current_cid = SOLIS_CID_CHARGE_CURRENT[slot - 1]
                            new_current = min(self.parallel_slot_current(inverter_sn, slot, "charge", slot_data['charge_current']), max_charge_current_amps)
                            # A read that is not a plain number says nothing about the slot's current, so it is written
                            cached_current = parse_cid_number(self.cached_values.get(inverter_sn, {}).get(current_cid, max_charge_current_amps))
                            if cached_current is None or round(cached_current, 1) != round(new_current, 1):
                                result = await self.read_and_write_cid(inverter_sn, current_cid, new_current, field_description=f"charge slot {slot} current")
                                success &= result

                    if slot_data.get("discharge_enable", 0) and deferred != "discharge":
                        # Check and write discharge enable if changed
                        enable_cid = SOLIS_CID_DISCHARGE_ENABLE_BASE + (slot - 1)
                        cached_enable = self.cached_values.get(inverter_sn, {}).get(enable_cid)
                        if cached_enable != "1":
                            result = await self.read_and_write_cid(inverter_sn, enable_cid, "1", field_description=f"discharge slot {slot} enable")
                            success &= result
                            if not result:
                                self.restore_refused_slot_write(inverter_sn, slot, "discharge", "enable", enable_cid, "1")

                        # Check and write discharge time if changed
                        if "discharge_start_time" in slot_data and "discharge_end_time" in slot_data and not unread_times(unread, "discharge"):
                            time_cid = SOLIS_CID_DISCHARGE_TIME[slot - 1]
                            new_time_str = f"{slot_data['discharge_start_time']}-{slot_data['discharge_end_time']}"
                            cached_time = self.cached_values.get(inverter_sn, {}).get(time_cid)
                            if cached_time != new_time_str:
                                result = await self.read_and_write_cid(inverter_sn, time_cid, new_time_str, field_description=f"discharge slot {slot} time")
                                success &= result
                                if not result:
                                    self.restore_refused_slot_write(inverter_sn, slot, "discharge", "time", time_cid, new_time_str)

                        # Check and write discharge SOC if changed
                        if "discharge_soc" in slot_data and "discharge_soc" not in unread:
                            soc_cid = SOLIS_CID_DISCHARGE_SOC[slot - 1]
                            # The inverter silently discards a cut-off below its recovery SOC, leaving the
                            # slot on a stale value that can stop it exporting at all (see issue #4702)
                            new_soc = await self.resolve_discharge_soc_floor(inverter_sn, int(slot_data['discharge_soc']))
                            new_soc_str = str(new_soc)
                            cached_soc = self.cached_values.get(inverter_sn, {}).get(soc_cid)
                            if cached_soc != new_soc_str:
                                result = await self.read_and_write_cid(inverter_sn, soc_cid, new_soc_str, field_description=f"discharge slot {slot} SOC")
                                success &= result

                        # Check and write discharge current if changed
                        if "discharge_current" in slot_data and "discharge_current" not in unread:
                            current_cid = SOLIS_CID_DISCHARGE_CURRENT[slot - 1]
                            new_current = min(self.parallel_slot_current(inverter_sn, slot, "discharge", slot_data['discharge_current']), max_discharge_current_amps)
                            # A read that is not a plain number says nothing about the slot's current, so it is written
                            cached_current = parse_cid_number(self.cached_values.get(inverter_sn, {}).get(current_cid, max_discharge_current_amps))
                            if cached_current is None or round(cached_current, 1) != round(new_current, 1):
                                result = await self.read_and_write_cid(inverter_sn, current_cid, new_current, field_description=f"discharge slot {slot} current")
                                success &= result

                # Decide if Solar charges the batter or exports
                # Gate the mode choice on whether slot 1 has a window configured, the same way the V1
                # branch does below (see the in_charge_slot/in_discharge_slot handling), so the
                # inverter is not left in a timed mode with nothing scheduled. A charge slot that is only
                # holding the battery comes first: a freeze charge must not export PV via the 0A rule.
                if holding:
                    await self.set_hold_storage_mode(inverter_sn)
                elif charge_current == 0:
                    if slot1_active:
                        self.log(f"Solis API: Charge current is 0A for {inverter_sn}, setting storage mode to 'Feed-in priority'")
                        await self.set_storage_mode_if_needed(inverter_sn, "Feed-in priority")
                    else:
                        self.log(f"Solis API: Charge current is 0A and no active slot for {inverter_sn}, setting storage mode to 'Feed-in priority - No Timed Charge/Discharge'")
                        await self.set_storage_mode_if_needed(inverter_sn, "Feed-in priority - No Timed Charge/Discharge")
                else:
                    if slot1_active:
                        self.log(f"Solis API: Charge current is {charge_current}A for {inverter_sn}, setting storage mode to 'Self-Use'")
                        await self.set_storage_mode_if_needed(inverter_sn, "Self-Use")
                    else:
                        self.log(f"Solis API: Charge current is {charge_current}A and no active slot for {inverter_sn}, setting storage mode to 'Self-Use - No Timed Charge/Discharge'")
                        await self.set_storage_mode_if_needed(inverter_sn, "Self-Use - No Timed Charge/Discharge")

                return success
            else:
                # V1 mode: Handle SOC values separately (global CIDs) and time/current via CID 103
                success = True
                # The parallel group's total is only written in TOU V2 mode (issue #5556)
                if self.parallel_group_slaves(inverter_sn) and inverter_sn not in self.parallel_slaves_warned:
                    self.parallel_slaves_warned.add(inverter_sn)
                    self.log(f"Warn: Solis API: {inverter_sn} is a parallel master in solis_parallel_slaves, but is not in TOU V2 mode, so its slots carry only its own current")
                slots_to_check = range(1, 7)

                # V1 mode does not have a target SOC, so we need to figure out if we are in any of the slots or not
                # if we are inside the slot then compare the current SOC to the target SOC and decide if we zero out the Amps or not

                in_charge_slot = None
                in_discharge_slot = None
                current_time = self.now_utc_exact.strftime("%H:%M")  # Use local time to match time windows set by Predbat in local timezone
                max_charge_current_amps = self.cached_values.get(inverter_sn, {}).get(SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT, None)
                charge_current = max_charge_current_amps
                discharge_current = max_charge_current_amps

                for slot in slots_to_check:
                    slot_data = time_windows.get(slot)
                    if slot_data:
                        charge_start_time = slot_data.get("charge_start_time", "00:00")
                        charge_end_time = slot_data.get("charge_end_time", "00:00")
                        charge_enable = slot_data.get("charge_enable", 0)
                        discharge_start_time = slot_data.get("discharge_start_time", "00:00")
                        discharge_end_time = slot_data.get("discharge_end_time", "00:00")
                        discharge_enable = slot_data.get("discharge_enable", 0)

                        # Get the charge/discharge current set by Predbat
                        if slot == 1:
                            charge_current = slot_data.get("charge_current", charge_current)
                            discharge_current = slot_data.get("discharge_current", discharge_current)

                        # Check if we're in a charge slot
                        if charge_enable and time_in_window(current_time, charge_start_time, charge_end_time):
                            in_charge_slot = slot

                        # Check if we're in a discharge slot
                        if discharge_enable and time_in_window(current_time, discharge_start_time, discharge_end_time):
                            in_discharge_slot = slot

                        # Break on the first match, they can't overlap
                        if in_charge_slot or in_discharge_slot:
                            break

                # Extract SOC values from the active slots
                charge_soc_to_write = None
                discharge_soc_to_write = None

                # Get the current SOC value
                detail = self.inverter_details.get(inverter_sn, {})
                battery_soc = detail.get("batteryCapacitySoc", 0)

                # Whether the open charge slot is only holding the battery at its target - the one reading of "at
                # target" that both the zeroed current and the mode decision below follow
                holding = self.is_holding_in_charge_slot(inverter_sn, time_windows.get(in_charge_slot) if in_charge_slot and not in_discharge_slot else None)

                # Adjust currents based on SOC and active slots
                if in_discharge_slot:
                    slot_data = time_windows.get(in_discharge_slot)
                    discharge_soc_to_write = slot_data.get("discharge_soc", 0)
                    if battery_soc <= discharge_soc_to_write:
                        # Zero out discharge current if below target SOC
                        slot_data["discharge_current"] = 0
                    self.log(f"Solis API: In discharge slot {in_discharge_slot}, target SOC: {discharge_soc_to_write}%")
                    charge_current = slot_data.get("charge_current", charge_current)
                elif in_charge_slot:
                    slot_data = time_windows.get(in_charge_slot)
                    charge_soc_to_write = slot_data.get("charge_soc", 100)
                    if holding:
                        # Zero out charge current once at the target SOC
                        slot_data["charge_current"] = 0
                    self.log(f"Solis API: In charge slot {in_charge_slot}, target SOC: {charge_soc_to_write}%")
                    discharge_current = slot_data.get("discharge_current", discharge_current)

                # Update enable flags based on time equality for all slots
                for slot in range(1, 7):
                    if slot not in time_windows:
                        continue
                    slot_data = time_windows[slot]

                    # Update charge enable based on time equality
                    if "charge_start_time" in slot_data and "charge_end_time" in slot_data:
                        if slot_data["charge_start_time"] == slot_data["charge_end_time"]:
                            slot_data["charge_enable"] = 0

                    charge_enable = slot_data.get("charge_enable", 0)
                    if not charge_enable:
                        slot_data["charge_start_time"] = "00:00"
                        slot_data["charge_end_time"] = "00:00"

                    # Update discharge enable based on time equality
                    if "discharge_start_time" in slot_data and "discharge_end_time" in slot_data:
                        if slot_data["discharge_start_time"] == slot_data["discharge_end_time"]:
                            slot_data["discharge_enable"] = 0
                    discharge_enable = slot_data.get("discharge_enable", 0)
                    if not discharge_enable:
                        slot_data["discharge_start_time"] = "00:00"
                        slot_data["discharge_end_time"] = "00:00"

                # Encode all slots and compare with cached value (for time/current/enable)
                encoded = await self.encode_time_windows(inverter_sn, time_windows)
                cached_encoded = self.cached_values.get(inverter_sn, {}).get(SOLIS_CID_CHARGE_DISCHARGE_SETTINGS)

                if cached_encoded != encoded:
                    result = await self.read_and_write_cid(inverter_sn, SOLIS_CID_CHARGE_DISCHARGE_SETTINGS, encoded, field_description="charge/discharge time windows")
                    success &= result
                else:
                    self.log(f"Solis API: Time windows unchanged for {inverter_sn}, skipping SOLIS_CID_CHARGE_DISCHARGE_SETTINGS write")

                # Decide if Solar charges the battery or exports. A charge slot that is only holding the
                # battery comes first, as in V2: the zeroed charge current above would otherwise select
                # Feed-in priority and export PV during a freeze charge.
                if holding:
                    await self.set_hold_storage_mode(inverter_sn)
                elif charge_current == 0:
                    if in_charge_slot or in_discharge_slot:
                        self.log(f"Solis API: Charge current is 0A for {inverter_sn}, setting storage mode to 'Feed-in priority'")
                        await self.set_storage_mode_if_needed(inverter_sn, "Feed-in priority")
                    else:
                        self.log(f"Solis API: Outside of charge/discharge slots for {inverter_sn}, setting storage mode to 'Feed-in priority - No Timed Charge/Discharge'")
                        await self.set_storage_mode_if_needed(inverter_sn, "Feed-in priority - No Timed Charge/Discharge")
                else:
                    if in_charge_slot or in_discharge_slot:
                        self.log(f"Solis API: Charge current is {charge_current}A for {inverter_sn}, setting storage mode to 'Self-Use'")
                        await self.set_storage_mode_if_needed(inverter_sn, "Self-Use")
                    else:
                        self.log(f"Solis API: Outside of charge/discharge slots for {inverter_sn}, setting storage mode to 'Self-Use - No Timed Charge/Discharge'")
                        await self.set_storage_mode_if_needed(inverter_sn, "Self-Use - No Timed Charge/Discharge")

                return success

        except Exception as e:
            self.log(f"Error: Solis API write_time_windows_if_changed failed for {inverter_sn}: {e}")
            return False

    async def decode_time_windows(self, inverter_sn):
        """
        Decode charge/discharge time windows from cached CID 103

        Two variants exist:
        - Variant 1 (18 fields): charge_current, discharge_current, charge_start, charge_end,
                                 discharge_start, discharge_end (repeated for 3 slots)
        - Variant 2 (12 fields): charge_current, discharge_current, charge_time_slot,
                                 discharge_time_slot (repeated for 3 slots)

        Example Variant 1: '62,62,00:00,05:30,00:00,00:00,0,0,00:00,00:00,00:00,00:00,0,0,00:00,00:00,00:00,00:00'
        Example Variant 2: '62,62,00:00-05:30,00:00-00:00,0,0,00:00-00:00,00:00-00:00,0,0,00:00-00:00,00:00-00:00'

        Returns: dict with structure {slot_num: {charge_current, discharge_current, charge_time, discharge_time}}
        """
        data = self.cached_values.get(inverter_sn, {}).get(SOLIS_CID_CHARGE_DISCHARGE_SETTINGS, None)
        if data is None:
            self.log(f"Warn: Solis API decode_time_windows: No data for inverter {inverter_sn}")
            return None

        # Split into fields
        fields = data.split(",")
        fields = [f.strip() for f in fields]  # Remove whitespace
        fields_length = len(fields)

        result = {}

        global_charge_soc = self.cached_values.get(inverter_sn, {}).get(SOLIS_CID_BATTERY_FORCE_CHARGE_SOC)
        global_discharge_soc = self.cached_values.get(inverter_sn, {}).get(SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC)
        self.log("Solis API: Decode time windows, global_charge_soc={}, global_discharge_soc={}".format(global_charge_soc, global_discharge_soc))  # Debug log
        global_charge_soc = parse_cid_number(global_charge_soc, 100.0, minimum=0, maximum=100)
        global_discharge_soc = parse_cid_number(global_discharge_soc, 10.0, minimum=0, maximum=100)

        self.log("Solis API: Decode time windows, global_charge_soc={}, global_discharge_soc={}".format(global_charge_soc, global_discharge_soc))  # Debug log

        # One register holds the whole schedule, so a current that is not a number spoils all of it: any default
        # used in its place would be written back with the rest (issue #5190)
        if fields_length in (12, 18):
            fields_per_slot = fields_length // 3
            currents = [field for index, field in enumerate(fields) if index % fields_per_slot < 2]
            if any(field and parse_cid_number(field, minimum=0) is None for field in currents):
                self.log(f"Warn: Solis API decode_time_windows: Unreadable slot current for {inverter_sn} in {data}, not using these time windows")
                return None

        if fields_length == 18:
            # Variant 1: 6 fields per slot (charge_current, discharge_current, charge_start, charge_end, discharge_start, discharge_end)
            self.log(f"Solis API: Decoding time windows variant 1 (18 fields) for {inverter_sn}")
            for slot_index in range(1, 4):  # Slots 1-3
                base_idx = (slot_index - 1) * 6

                # Extract fields
                charge_current = fields[base_idx] if base_idx < len(fields) else "0"
                discharge_current = fields[base_idx + 1] if base_idx + 1 < len(fields) else "0"
                charge_start = fields[base_idx + 2] if base_idx + 2 < len(fields) else "00:00"
                charge_end = fields[base_idx + 3] if base_idx + 3 < len(fields) else "00:00"
                discharge_start = fields[base_idx + 4] if base_idx + 4 < len(fields) else "00:00"
                discharge_end = fields[base_idx + 5] if base_idx + 5 < len(fields) else "00:00"

                result[slot_index] = {
                    "charge_current": parse_cid_number(charge_current, default=0.0),
                    "discharge_current": parse_cid_number(discharge_current, default=0.0),
                    "charge_start_time": charge_start,
                    "charge_end_time": charge_end,
                    "discharge_start_time": discharge_start,
                    "discharge_end_time": discharge_end,
                    "charge_enable": 1 if charge_start != charge_end else 0,
                    "discharge_enable": 1 if discharge_start != discharge_end else 0,
                    "charge_soc": global_charge_soc,
                    "discharge_soc": global_discharge_soc,
                    "field_length": fields_length,
                }

        elif fields_length == 12:
            # Variant 2: 4 fields per slot (charge_current, discharge_current, charge_time_slot, discharge_time_slot)
            self.log(f"Solis API: Decoding time windows variant 2 (12 fields) for {inverter_sn}")
            for slot_index in range(1, 4):  # Slots 1-3
                base_idx = (slot_index - 1) * 4

                # Extract fields
                charge_current = fields[base_idx] if base_idx < len(fields) else "0"
                discharge_current = fields[base_idx + 1] if base_idx + 1 < len(fields) else "0"
                charge_time_slot = fields[base_idx + 2] if base_idx + 2 < len(fields) else "00:00-00:00"
                discharge_time_slot = fields[base_idx + 3] if base_idx + 3 < len(fields) else "00:00-00:00"

                # Split time slots into start and end times
                charge_parts = charge_time_slot.split("-") if "-" in charge_time_slot else ["00:00", "00:00"]
                discharge_parts = discharge_time_slot.split("-") if "-" in discharge_time_slot else ["00:00", "00:00"]

                charge_start = charge_parts[0] if len(charge_parts) > 0 else "00:00"
                charge_end = charge_parts[1] if len(charge_parts) > 1 else "00:00"
                discharge_start = discharge_parts[0] if len(discharge_parts) > 0 else "00:00"
                discharge_end = discharge_parts[1] if len(discharge_parts) > 1 else "00:00"

                result[slot_index] = {
                    "charge_current": parse_cid_number(charge_current, default=0.0),
                    "discharge_current": parse_cid_number(discharge_current, default=0.0),
                    "charge_start_time": charge_start,
                    "charge_end_time": charge_end,
                    "discharge_start_time": discharge_start,
                    "discharge_end_time": discharge_end,
                    "charge_enable": 1 if charge_start != charge_end else 0,
                    "discharge_enable": 1 if discharge_start != discharge_end else 0,
                    "charge_soc": global_charge_soc,
                    "discharge_soc": global_discharge_soc,
                    "field_length": fields_length,
                }
        else:
            self.log(f"Warn: Solis API decode_time_windows: Unexpected field count {fields_length} for {inverter_sn}")
            return None

        self.log(f"Solis API: Decoded time windows for {inverter_sn}: {result}")
        self.charge_discharge_time_windows[inverter_sn] = result
        self.schedules_loaded.add(inverter_sn)
        return result

    @writes
    async def read_and_write_cid(self, inverter_sn, cid, value, field_description=None):
        """Read CID value then write with verification (required by Solis API).
        Automatically reads current value, writes with old_value verification,
        Updates cache on success (via read_cid function), and logs appropriate messages.

        Args:
            inverter_sn: Inverter serial number
            cid: CID to write
            value: Value to write
            field_description: Human-readable description for logging (e.g., "charge slot 1 SOC")

        Returns: True on success, False on failure
        """
        try:
            # Read current value first (required by Solis API)
            # Write with old_value verification
            old_value, info = await self.read_cid(inverter_sn, cid)
            result = await self.write_cid(inverter_sn, cid, str(value), old_value=old_value, field_description=field_description)

            # Validate what we wrote so the cache is correct.
            old_value, info = await self.read_cid(inverter_sn, cid)
            if cid_value_matches(old_value, value):
                # The write reply can time out or error after the datalogger has already applied the value,
                # so what the inverter reports decides it
                if not result:
                    self.log(f"Warn: Solis API: CID {cid} {field_description} on {inverter_sn} is set to {value}, although the write reported an error")
                else:
                    self.log(f"Solis API: CID {cid} {field_description} on {inverter_sn} is set to {value}")
                return True

            # A read taken this soon after the write can still be reporting the value from before
            # it, so read once more after a pause rather than concluding the write was refused
            # (issue #4774). The settled read also leaves the cache holding the better answer. It
            # applies when the reply errored too: the value can land a moment after a reply that
            # timed out, and a failure here rolls the slot schedule back to the old value.
            await asyncio.sleep(self.verify_settle_seconds)
            settled_value, info = await self.read_cid(inverter_sn, cid)
            if cid_value_matches(settled_value, value):
                self.log(f"Solis API: CID {cid} {field_description} on {inverter_sn} is set to {value}, read back {old_value} until it settled {self.verify_settle_seconds}s later")
                return True

            if not result:
                self.log(f"Warn: Solis API: Failed to write CID {cid} {field_description} on {inverter_sn}")
                return False

            self.log(f"Warn: Solis API: Failed to verify CID {cid} {field_description} on {inverter_sn}, wrote {value} but read back {old_value} and still {settled_value} after {self.verify_settle_seconds}s")
            return False

        except Exception as e:
            # Log failure
            if field_description:
                self.log(f"Warn: Solis API: Failed to read and set {field_description} on {inverter_sn}: {e}")
            else:
                self.log(f"Warn: Solis API read_and_write_cid failed for CID {cid}: {e}")
            return False

    @writes
    async def write_cid(self, inverter_sn, cid, value, old_value=None, field_description=None):
        """Write CID value with optional old value verification.
        Automatically updates cache on success and logs appropriate messages.

        Note: Many Solis API commands require reading the current value first.
        Use read_and_write_cid() wrapper for those cases.

        Args:
            inverter_sn: Inverter serial number
            cid: CID to write
            value: Value to write
            old_value: Previous value for verification (optional, required for many CIDs)
            field_description: Human-readable description for logging (e.g., "charge slot 1 SOC")

        Returns: True on success, False on failure
        """
        async def write_operation():
            payload = {
                "inverterSn": inverter_sn,
                "cid": cid,
                "value": str(value)
            }
            if old_value is not None:
                payload["yuanzhi"] = str(old_value)

            data = await self._execute_request(SOLIS_CONTROL_ENDPOINT, payload)

            if data is None:
                raise SolisAPIError(f"Write CID {cid} failed: missing 'data' field")
            if not isinstance(data, list):
                raise SolisAPIError(f"Write CID {cid} failed: 'data' field is not an array")

            # Validate response codes
            for item in data:
                code = item.get("code")
                if code is not None and str(code) != "0":
                    error_msg = item.get("msg", "Unknown error")
                    raise SolisAPIError(f"Write CID {cid} failed: {error_msg}", response_code=str(code))

        try:
            self.check_register_access(inverter_sn)
            await self._with_retry(write_operation)

            # Update cache on success
            if inverter_sn not in self.cached_values:
                self.cached_values[inverter_sn] = {}
                self.cached_infos[inverter_sn] = {}
            self.cached_values[inverter_sn][cid] = str(value)

            # Log success
            if field_description:
                self.log(f"Solis API: Set {field_description} on {inverter_sn}")
            else:
                self.log(f"Solis API: Set CID {cid} to {value} on {inverter_sn}")

            return True
        except Exception as e:
            # Log failure
            if field_description:
                self.log(f"Warn: Solis API: Failed to set {field_description} on {inverter_sn}: {e}")
            else:
                self.log(f"Warn: Solis API write_cid failed for CID {cid}: {e}")
            return False

    async def get_inverter_list(self):
        """Get list of all inverters in account"""
        async def list_operation():
            payload = {"pageSize": "100"}
            data = await self._execute_request(SOLIS_INVERTER_LIST_ENDPOINT, payload)

            if data is None or "page" not in data:
                raise SolisAPIError("Inverter list failed: missing 'data.page' field")

            records = data["page"].get("records", [])
            return records

        return await self._with_retry(list_operation)

    async def get_inverter_detail(self, inverter_sn):
        """Get detailed information for specific inverter"""
        async def detail_operation():
            payload = {"sn": inverter_sn}
            data = await self._execute_request(SOLIS_INVERTER_DETAIL_ENDPOINT, payload)

            if data is None:
                raise SolisAPIError(f"Inverter detail failed for {inverter_sn}: missing 'data' field")

            return data

        return await self._with_retry(detail_operation)

    # ==================== Configuration and Polling ====================

    @staticmethod
    def _reports_no_battery(detail):
        """True only when Solis Cloud reports this inverter has no battery attached.

        Deliberately narrow: absence of these fields (older firmware, other models) means "unknown",
        which leaves the inverter enrolled exactly as before - except for the string inverter case
        described at the end.

        Match on the self-describing name, in both the places Solis reports it. The `noBattery`
        boolean is checked too but cannot be relied on alone - one firmware sets it True, another
        leaves it None on an inverter that says "No Battery" everywhere else.

        The name is matched negatively rather than against a list of known batteries, because the
        positive values vary by pack ('PYLON_LV', 'Lithium Battery LV', ...) and an unrecognised
        battery must never be read as no battery.

        Never infer from batteryHealthSoh - a real pack reporting SoH 0 is a documented, valid
        response and still names its battery type. Never infer from the lifetime counters either:
        batteryTotalChargeEnergy and friends survive the pack being physically removed, so an
        inverter that once cycled MWh can still legitimately report no battery today.

        (batteryTypeCode is '0000' in this state, against '0001'/'0063' for real packs, but it is
        left out on purpose: a code that means "unknown" on some firmware would silently ignore a
        working battery, and the names above already cover every case seen.)

        A top-level batteryType that names a real pack settles it on its own: batteryList is only
        consulted when batteryType is absent. Accounts exist whose batteryType is 'PYLON_LV' with a
        live, healthy pack while batteryList still carries a "No Battery" entry, and letting the
        list win there drops a working battery. Both no-battery accounts observed so far state it
        in batteryType as well, so nothing that motivated checking the list is lost by this.

        A plain string inverter never says "No Battery" either (issue #5279). The one captured reports
        batteryType '0' - the code batteryList uses for "No Battery" on the alternative firmware, not
        a name - with batteryList empty and every battery reading 0. It is read as no battery only
        when all of these hold:
          - no battery type named (absent, empty or the code 0), and batteryList empty or absent -
            any non-empty batteryList that names no "No Battery" entry still means a battery, even
            one whose entries cannot be parsed;
          - batteryVoltage and batteryCapacitySoc both present and 0;
          - batteryNum and batteryJump.batteryCount both present and 0.
        The readings alone are not enough: SolisCloud does return transient zero placeholders (the
        behaviour behind #4494), and a real battery inverter on firmware that names no type would be
        dropped by one such response - on the one-shot automatic_config() pass that leaves Predbat
        planning with no battery until a restart. The pack counts are what corroborate them. Every
        field must be present, so an empty or unread detail still counts as a battery, and a named
        pack is decided before any of this is looked at. The code 0 is matched by value, as one
        string inverter reports '0' and '0.0' on alternate polls.

        A machine Solis names grid-tied (S6-GR1P6K) has no battery port, so once its readings are
        present and zero the pack fields are not needed to corroborate them: one such unit was
        enrolled with batteryType '0' and zero readings, so its pack fields did not read as empty.
        A named pack still settles it first, and live or missing readings keep the battery, so a
        misreported model cannot drop a battery that is actually reading.
        """
        battery_type = str(detail.get("batteryType") or "").strip()
        if battery_type.lower() == "no battery":
            return True
        if battery_type and not SolisAPI._reads_zero(detail, "batteryType"):
            return False
        if SOLIS_GRID_TIED_MACHINE_PATTERN.match(str(detail.get("machine") or "")) and SolisAPI._reads_zero(detail, "batteryVoltage") and SolisAPI._reads_zero(detail, "batteryCapacitySoc"):
            return True
        battery_list = detail.get("batteryList")
        for entry in battery_list if isinstance(battery_list, list) else []:
            if not isinstance(entry, dict):
                continue
            if entry.get("noBattery") is True:
                return True
            if str(entry.get("batteryTypeName", "")).strip().lower() == "no battery":
                return True
        if battery_list:
            return False
        battery_jump = detail.get("batteryJump")
        return (
            SolisAPI._reads_zero(detail, "batteryVoltage")
            and SolisAPI._reads_zero(detail, "batteryCapacitySoc")
            and SolisAPI._reads_zero(detail, "batteryNum")
            and isinstance(battery_jump, dict)
            and SolisAPI._reads_zero(battery_jump, "batteryCount")
        )

    @staticmethod
    def _reads_zero(detail, field):
        """True when the detail carries this field and it parses as exactly zero - absent or unparseable is not zero"""
        try:
            return float(detail.get(field)) == 0.0
        except (ValueError, TypeError):
            return False

    def is_battery_inverter(self, inverter_sn):
        """False only when Solis Cloud reports this inverter has no battery attached (see _reports_no_battery).

        Predbat has nothing to control on a PV-only inverter, and writing to one produces an
        endless stream of refused control writes: it is never planned for, so its slot 1 keeps
        whatever stale window it happened to hold and the storage mode is recomputed and
        rewritten every cycle (see issue #4707). Its register reads are withheld too - a string
        inverter has none of the storage registers, and each refused read still counts against the
        daily allowance (issue #5279). Its inverterDetail is still polled and its PV sensors
        published; only the control API is left alone.
        """
        return not self._reports_no_battery(self.inverter_details.get(inverter_sn, {}))

    async def load_tou_v2_modes(self):
        """Return the TOU V2 flags read by earlier runs, {inverter_sn: {"value": CID 6798 value, "read_at": ISO time}}, loading them once."""
        if self.tou_v2_mode_saved is None:
            data = None
            if self.storage:
                try:
                    data = await self.storage.load("solis", "tou_v2_mode")
                except Exception as e:
                    self.log("Warn: Solis API: Could not load the saved time of use modes, they will be read again: {}".format(e))
            self.tou_v2_mode_saved = {}
            for inverter_sn, entry in (data.items() if isinstance(data, dict) else []):
                if isinstance(entry, dict) and entry.get("value") is not None:
                    self.tou_v2_mode_saved[str(inverter_sn)] = {"value": str(entry["value"]), "read_at": entry.get("read_at")}
        return self.tou_v2_mode_saved

    def tou_v2_mode_due(self, inverter_sn):
        """Whether this inverter's TOU V2 flag needs reading: never read, or read over SOLIS_TOU_MODE_REFRESH_SECONDS ago."""
        entry = (self.tou_v2_mode_saved or {}).get(inverter_sn)
        if not entry:
            return True
        try:
            read_at = datetime.fromisoformat(entry.get("read_at"))
        except (TypeError, ValueError):
            return True  # No usable time, so its age is unknown
        return (self.now_utc_exact - read_at).total_seconds() >= SOLIS_TOU_MODE_REFRESH_SECONDS

    async def poll_tou_v2_mode(self, inverter_sn):
        """Set whether the inverter uses the TOU V2 register layout (CID 6798), from the last read or by reading it.

        The flag decides which registers every charge and discharge slot is written to, and was read once at
        startup with the result unchecked: a read that timed out left it unset, so a V2 inverter was driven
        with V1 registers it ignores, and no slot ran until the next restart. It is a firmware property, so a
        good read is saved and used, restarts included, without reading again until it is
        SOLIS_TOU_MODE_REFRESH_SECONDS old. A failed read keeps the last value read, or standard mode when
        there is none, and run() reads again until one succeeds.

        Returns True when the flag in use is up to date, False when it still needs reading.
        """
        saved = await self.load_tou_v2_modes()
        entry = saved.get(inverter_sn)
        cache = self.cached_values.setdefault(inverter_sn, {})
        if entry:
            cache[SOLIS_CID_TOU_V2_MODE] = entry["value"]
        if not self.tou_v2_mode_due(inverter_sn):
            return True

        cache.pop(SOLIS_CID_TOU_V2_MODE, None)  # So only this read can put the flag back
        await self.poll_inverter_data(inverter_sn, [SOLIS_CID_TOU_V2_MODE])
        value = self.cached_values.get(inverter_sn, {}).get(SOLIS_CID_TOU_V2_MODE)
        if value is None:
            if entry:
                self.cached_values.setdefault(inverter_sn, {})[SOLIS_CID_TOU_V2_MODE] = entry["value"]
                mode = "Time of Use V2" if self.is_tou_v2_mode(inverter_sn) else "standard"
                self.log(f"Warn: Solis API: Could not re-read the time of use mode of inverter {inverter_sn}, keeping {mode} mode as read at {entry.get('read_at')} until a read succeeds")
            else:
                self.log(f"Warn: Solis API: Could not read the time of use mode of inverter {inverter_sn}, treating it as standard mode until a read succeeds")
            return False

        saved[inverter_sn] = {"value": str(value), "read_at": self.now_utc_exact.isoformat()}
        if self.storage:
            try:
                await self.storage.save("solis", "tou_v2_mode", saved, format="json", expiry=None)
            except Exception as e:
                self.log("Warn: Solis API: Could not save the time of use mode: {}".format(e))
        return True

    async def reload_time_windows(self, inverter_sn):
        """Re-read and decode the slot registers in the layout is_tou_v2_mode() now reports, after the TOU mode changed. Returns True once decoded."""
        if self.is_tou_v2_mode(inverter_sn):
            if not await self.poll_inverter_data(inverter_sn, SOLIS_CID_LIST_TOU_V2):
                return False
            await self.decode_time_windows_v2(inverter_sn)
        else:
            if not await self.poll_inverter_data(inverter_sn, SOLIS_CID_SINGLE, batch=False):
                return False
            await self.decode_time_windows(inverter_sn)
        return True

    async def save_discovery_cache(self):
        """Remember the discovered inverters so a restart can auto-configure without reaching the API"""
        if not self.storage or not self.inverter_sn:
            return
        try:
            await self.storage.save("solis", "discovery", {"inverter_sn": self.inverter_sn, "inverter_details": self.inverter_details}, format="json", expiry=None)
        except Exception as e:
            self.log("Warn: Solis API: Could not save the discovered inverter list: {}".format(e))

    async def restore_discovery_cache(self):
        """Fall back to the last discovered inverter list when discovery itself could not run.

        Every auto-configured arg is an entity name built from a serial number, so without one there
        is nothing to bind. A restart while the daily API allowance is exhausted cannot discover, so
        before this it left load_today and the rest unset, so no plan ran (a ValueError traceback every
        cycle then, a skipped cycle since #5092) until the allowance came back (issue #5087). Only ever a fallback: a successful
        discovery overwrites it, and the details are re-read as soon as the API answers again.
        """
        if not self.storage:
            return False
        try:
            data = await self.storage.load("solis", "discovery")
        except Exception as e:
            self.log("Warn: Solis API: Could not load the cached inverter list: {}".format(e))
            return False
        if not data or not data.get("inverter_sn"):
            return False
        self.inverter_sn = list(data["inverter_sn"])
        self.inverter_details = dict(data.get("inverter_details") or {})
        self.log("Warn: Solis API: Discovery unavailable, falling back to the {} inverter(s) cached from the last successful discovery: {}".format(len(self.inverter_sn), ", ".join(self.inverter_sn)))
        return True

    async def automatic_config(self):
        """Hand the Solis inverters to the discovery coordinator, which configures them from build_discovery()'s records.

        Solis writes no inverter binding itself: it opts in with _automatic_options(), and the coordinator binds what each
        record names. Settings the record never binds keep the user's own value (the coordinator's default), the slot
        power caps a record names are written only where apps.yaml gives none, an export_limit in apps.yaml wins over the
        record's (SOLIS_KEEP_USER_SETTINGS), and solis_cloud_pv_load_ignore leaves
        load_today, pv_today, load_power and pv_power to apps.yaml. Every inverter's PV counts, battery or not (#4922).

        Returns True once opted in, so run() asks only once; an inverter whose detail arrives later is configured from
        that later report. With no coordinator (a bare base) it logs one warning, configures nothing and returns False.
        Never raises, including when no inverter has a battery Predbat can drive (_log_no_battery()).
        """
        if not self.automatic or not self.inverter_sn:
            return False
        self._log_no_battery()
        if self.allow_automatic_config(**self._automatic_options()):
            self.log("Solis API: discovery configures the inverters from this component's report")
            # The coordinator configures args when it has this component's report; file it now rather than at the next cycle
            self.refresh_discovery()
            return True
        if not self.automatic_unavailable_warned:
            self.automatic_unavailable_warned = True
            self.log("Warn: Solis API: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured")
        return False

    def _automatic_options(self):
        """The options Solis opts in to the discovery coordinator with, as allow_automatic_config() keywords."""
        skip = ("load_today", "pv_today", "load_power", "pv_power") if self.get_arg("solis_cloud_pv_load_ignore", default=False) else ()
        return {"skip_settings": skip, "keep_user_settings": SOLIS_KEEP_USER_SETTINGS, "include_pv_only": True}

    def _log_no_battery(self):
        """When no inverter is a battery inverter Predbat drives, say so once: a Warn once every detail is read, an Info while some are not."""
        if any(self.drives_battery(sn) for sn in self.inverter_sn):
            return
        if all(self.inverter_details.get(sn) for sn in self.inverter_sn):
            kind, message = "warn", "Warn: Solis API: no inverter with a battery Predbat can drive - Solis configures no battery inverter, though every inverter's PV still counts"
        else:
            kind, message = "info", "Info: Solis API: inverter details not read yet - the inverters are configured once they are"
        if kind not in self.no_battery_logged:
            self.no_battery_logged.add(kind)
            self.log(message)

    async def latch_fold_when_ready(self):
        """Latch the parallel fold once the configuration it decides is settled: a battery inverter is driven and every parallel master that decides a fold has been read.

        Called every cycle with solis_automatic. The record and the control path both read parallel_fold(), so they
        agree before and after; once latched a later detail poll cannot un-fold a slave, but a slave whose detail
        arrives after the latch and folds then joins it, so it never takes a slot of its own. The lines
        the previous automatic configuration logged about the fold and the PV totals are logged once, here.
        """
        if not self.automatic or not self.inverter_sn:
            return
        if self.parallel_folded is not None:
            # Additive once latched: a slave whose detail arrives after the latch, and folds now, joins; none ever leaves
            grown = {slave_sn: master_sn for slave_sn, master_sn in self.folded_parallel_slaves().items() if slave_sn not in self.parallel_folded}
            if grown:
                for slave_sn, master_sn in sorted(grown.items()):
                    self.log("Solis API: Parallel slave {} shares the battery of master {}, now folded into it (the slave's PV still counts)".format(slave_sn, master_sn))
                await self.latch_parallel_fold(dict(self.parallel_folded, **grown))
            return
        self._log_no_battery()
        if not self._legacy_bindings():
            return
        self._legacy_bindings(log=self.log)
        await self.latch_parallel_fold(self.folded_parallel_slaves())

    def check_automatic_config(self, slots):
        """Compare _legacy_bindings() with live args for the slots discovery gave Solis's inverters; log and return one line per difference.

        Called by the coordinator after a configure pass that wrote one of this component's slots. Legacy entry i is the
        i-th battery inverter the previous configuration bound (inverter_sn order, folded parallel slaves left out),
        found in discovery_slot_map() by its device_id (slots, the coordinator's per-record list, is accepted for the
        interface and not needed). A driven inverter with no slot that is not on standby is one Warn line. Per-inverter
        settings are compared at that slot; num_inverters not at all, nor the four load/PV settings under
        solis_cloud_pv_load_ignore; a slot power cap only where apps.yaml gives that slot none (the user's then, as
        before); an export_limit apps.yaml gives a slot is the user's (SOLIS_KEEP_USER_SETTINGS), so while args hold a value there it is one Info line giving it;
        battery_power_invert as a bool, since the previous "True" is now the record's invert. A summed setting
        is compared by content: each entity the legacy list counts must be in the live list, except that an inverter
        whose details are unread is an Info line (its record names no PV yet), and one the live list holds twice is
        counted twice. A slot configured by hand as a Solis inverter is a Warn (_check_manual_solis_slots()). With no
        Warn it logs once that the two match.

        Threading contract, as Fox's: synchronous, no I/O, takes no lock of its own, never calls refresh_discovery() or
        allow_automatic_config(), changes no configuration and no health, and never raises - a failure is one Info line
        and gives []. Each distinct line is logged once per process.
        """
        try:
            return self._check_automatic_config()
        except Exception as e:
            self._log_check_once("Info: Solis API: could not compare the discovery configuration with the previous automatic configuration: {}".format(e))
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

    def _check_manual_solis_slots(self, warnings, slot_of, slots, args):
        """Warn about each slot configured by hand as a Solis inverter beside the Solis Cloud inverters discovery configures.

        A slot left over from a Solis Modbus template (GS, GS_fb00, solis_rc) is kept as a manual slot, and its entities
        never name the serial, so discovery cannot tell it is the same inverter; the previous automatic configuration
        overwrote it. Counted twice and driven twice, it needs removing from apps.yaml. Keep this warning when the rest
        of the checker is retired.
        """
        if not slots:
            return
        discovered = set(slot_of.values())
        types = args.get("inverter_type")
        for slot, inverter_type in enumerate(types if isinstance(types, (list, tuple)) else [types]):
            if slot not in discovered and isinstance(inverter_type, str) and inverter_type.strip().lower() in SOLIS_INVERTER_TYPES:
                self._warn_check(
                    warnings,
                    "Warn: Solis API: inverter slot {} is configured by hand as {} beside the Solis Cloud inverter(s) discovery configures - if it is the same inverter, remove that slot from apps.yaml, or it is counted and driven twice".format(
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
        skipped = {"num_inverters"} | ({"load_today", "pv_today", "load_power", "pv_power"} if self.get_arg("solis_cloud_pv_load_ignore", default=False) else set())
        args = self.base.args
        warnings = []
        slots = {}
        fold = self.parallel_fold()
        driven = [sn for sn in self.inverter_sn if self.drives_battery(sn) and sn not in fold]
        for index, sn in enumerate(driven):
            device_id = "solis:{}".format(sn)
            if device_id in slot_of:
                slots[index] = slot_of[device_id]
            elif device_id not in standby:
                self._warn_check(warnings, "Warn: Solis API: discovery gave inverter {} no slot, the previous automatic configuration would configure it".format(sn))

        self._check_manual_solis_slots(warnings, slot_of, slots, args)
        unread = {sn.lower(): sn for sn in self.inverter_sn if not self.inverter_details.get(sn)}

        for setting, value in legacy.items():
            if setting in skipped:
                continue
            live = args.get(setting)
            if setting in SUMMED_SETTINGS:
                live_list = list(live) if isinstance(live, (list, tuple)) else ([] if live is None else [live])
                counted = [entry for entry in (value if isinstance(value, list) else [value]) if isinstance(entry, str)]
                missing = []
                for entry in counted:
                    if entry in live_list:
                        continue
                    waiting = [sn for device, sn in unread.items() if "_solis_{}_".format(device) in entry]
                    if waiting:
                        self._log_check_once("Info: Solis API: inverter {}'s PV is not counted yet - its details have not been read, and it joins the totals once they are".format(waiting[0]))
                    else:
                        missing.append(entry)
                if missing:
                    self._warn_check(warnings, "Warn: Solis API: discovery set {} to {}, the previous automatic configuration would also count {}".format(setting, live_list, missing))
                for entry in sorted({entry for entry in counted if live_list.count(entry) > 1}):
                    self._warn_check(warnings, "Warn: Solis API: discovery lists {} {} times in {} - counted twice".format(entry, live_list.count(entry), setting))
            elif not isinstance(value, list):
                if live != value:
                    self._warn_check(warnings, "Warn: Solis API: discovery set {} to {}, the previous automatic configuration would set {}".format(setting, live, value))
            else:
                for index, slot in sorted(slots.items()):
                    if setting in SOLIS_LEGACY_USER_WINS and slot_value(self.apps_yaml_value(setting), slot) is not None:
                        continue
                    if setting in SOLIS_KEEP_USER_SETTINGS:
                        user_value = self.apps_yaml_value(setting)
                        # A single value is the user's for every inverter, a list is per slot
                        user = user_value if user_value is not None and not isinstance(user_value, (list, tuple)) else slot_value(user_value, slot)
                        # The value in force at this slot: a single one left whole in args counts for every slot, one that has gone is compared like any other setting
                        kept = live if live is not None and not isinstance(live, (list, tuple)) else slot_value(live, slot)
                        if user is not None and kept is not None:
                            self._log_check_once("Info: Solis API: {}[{}] keeps your apps.yaml value {}".format(setting, slot, kept))
                            continue
                    expected = slot_value(value, index)
                    actual = slot_value(live, slot)
                    if setting in INVERT_SETTINGS:
                        expected, actual = str(expected).lower() == "true", str(actual).lower() == "true"
                    if actual != expected:
                        self._warn_check(warnings, "Warn: Solis API: discovery set {}[{}] to {}, the previous automatic configuration would set {}".format(setting, slot, actual, expected))

        if not warnings:
            self._log_check_once("Solis API: discovery configuration matches the previous automatic configuration")
        return warnings

    def _legacy_bindings(self, log=None):
        """The previous automatic configuration as {setting: value}: what automatic_config() bound with set_arg_auto, the two caps included (SOLIS_LEGACY_USER_WINS, which it bound with overwrite=False).

        Pure: it writes nothing and latches nothing. {} where there is nothing to bind - no inverter, no battery
        inverter, or a battery slave whose parallel master's details are not read yet. With log (a callable) it
        logs the lines the previous automatic_config() logged on its way.
        """
        log = log if callable(log) else (lambda message: None)
        if not self.inverter_sn:
            return {}

        # Count inverters with batteries
        batteries = []
        for inverter_sn in self.inverter_sn:
            detail = self.inverter_details.get(inverter_sn, {})
            if self._reports_no_battery(detail):
                log("Solis API: Skipping inverter {} - Solis Cloud reports no battery attached (batteryType {!r}), so it will not be managed as a battery inverter".format(inverter_sn, detail.get("batteryType")))
                continue
            # A batteryHealthSoh of exactly 0 is a documented, valid Solis Cloud API response (not "no battery"); only a
            # missing/unparseable field, never seen parsing on an earlier poll, excludes the inverter (drives_battery())
            if self.drives_battery(inverter_sn):
                batteries.append(inverter_sn)

        if not batteries:
            details_read = all(sn in self.inverter_details for sn in self.inverter_sn)
            log("Warn: Solis API automatic_config: No inverters with batteries found, skipping configuration{}".format("" if details_read else " - inverter details not read yet, will retry"))
            return {}

        # A parallel pair shares one battery bank that both inverters report, so a slave in solis_parallel_slaves is left
        # to its master, which stands for the whole group: the master's battery power is already the group's, and the
        # slave's would be counted on top, along with a second copy of the bank's size and charge. The slave keeps its
        # place in the PV totals below, as it can have strings of its own, and is never written to (see run()).
        folded = self.folded_parallel_slaves()
        for master, slaves in self.parallel_slaves.items():
            master_sn = self.find_inverter_by_sn(master)
            kept = [self.find_inverter_by_sn(slave) for slave in slaves if self.find_inverter_by_sn(slave) in batteries]
            # Only worth waiting for when the unread detail decides whether a battery slave is folded; otherwise the rest are configured now
            if master_sn is not None and not self.inverter_details.get(master_sn) and kept:
                log(f"Warn: Solis API automatic_config: parallel master {master_sn} details not read yet, will retry")
                return {}
            folded_here = [slave_sn for slave_sn, folded_master in folded.items() if folded_master == master_sn]
            if folded_here:
                log("Solis API: Parallel slave(s) {} share the battery of master {}, configuring the master alone for the group (the slaves' PV still counts)".format(", ".join(folded_here), master_sn))
                continue
            if kept:
                reason = "is not one of the inverters" if master_sn is None else "is not a battery inverter Predbat configures"
                log("Warn: Solis API: solis_parallel_slaves master {} {}, so its slave(s) {} keep their own battery".format(master, reason, ", ".join(kept)))
        batteries = [sn for sn in batteries if sn not in folded]
        num_inverters = len(batteries)
        log(f"Solis API: Configuring Predbat for {num_inverters} inverter(s) with batteries")

        # Convert SNs to lowercase for entity naming
        devices = [sn.lower() for sn in batteries]

        # PV totals are summed across every entry in the arg list, so an inverter with no battery still
        # belongs in them - its generation is part of the same array (issue #4922). Only the control and
        # battery args are battery-filtered; a PV-only inverter is still never written to. load/import/
        # export stay battery-only deliberately: on a shared-CT site those registers can overlap between
        # inverters, so summing them risks double-counting the house load.
        pv_devices = [sn.lower() for sn in self.inverter_sn]
        folded_devices = [sn.lower() for sn in folded]
        pv_only_devices = [device for device in pv_devices if device not in devices and device not in folded_devices]
        if pv_only_devices:
            log("Solis API: Including {} inverter(s) with no battery in the PV totals: {}".format(len(pv_only_devices), ", ".join(pv_only_devices)))

        prefix = self.prefix
        bindings = {}

        def per_device(template, over=None):
            """One entry per device in over (the battery devices by default), the template filled with the prefix and the device."""
            return [template.format(prefix=prefix, device=device) for device in (devices if over is None else over)]

        # Configure base Predbat settings
        bindings["inverter_type"] = ["SolisCloud" for _ in range(num_inverters)]
        bindings["num_inverters"] = num_inverters

        # Battery and inverter entities
        bindings["soc_percent"] = per_device("sensor.{prefix}_solis_{device}_battery_soc")
        bindings["battery_scaling"] = per_device("sensor.{prefix}_solis_{device}_battery_soh")
        bindings["battery_power"] = per_device("sensor.{prefix}_solis_{device}_battery_power")
        bindings["battery_power_invert"] = ["True" for _ in devices]
        bindings["grid_power"] = per_device("sensor.{prefix}_solis_{device}_grid_power")
        bindings["battery_voltage"] = per_device("sensor.{prefix}_solis_{device}_battery_voltage")

        # if solis_cloud_pv_load_ignore is set to true, override Solis cloud sensors and use load/pv_today/power entries defined in apps.yaml
        if not self.get_arg("solis_cloud_pv_load_ignore", default=False):
            bindings["load_today"] = per_device("sensor.{prefix}_solis_{device}_total_load_energy")
            bindings["pv_today"] = per_device("sensor.{prefix}_solis_{device}_pv_energy_total", pv_devices)
            bindings["load_power"] = per_device("sensor.{prefix}_solis_{device}_load_power")
            bindings["pv_power"] = per_device("sensor.{prefix}_solis_{device}_pv_power", pv_devices)
        bindings["import_today"] = per_device("sensor.{prefix}_solis_{device}_today_import_energy")
        bindings["export_today"] = per_device("sensor.{prefix}_solis_{device}_today_export_energy")

        # soc_max is not bound: without solis_nominal_voltage configured the battery_capacity sensor is still an
        # estimate (the pack class is inferred from its BMS charge voltage, not stated), and binding it would replace
        # a correct hand-entered soc_max with an approximate one. The user still sets soc_max in apps.yaml.

        # Reserve and limits
        # reserve is the Battery Reserve SOC (CID 157): a discharge floor while set_storage_mode_if_needed keeps the
        # Battery Reserve bit on, which is how Predbat holds the battery (car/iBoost, freeze or hold on reserve).
        # battery_min_soc stays the over-discharge SOC, the hard minimum Predbat only reads.
        bindings["reserve"] = per_device("number.{prefix}_solis_{device}_reserve_soc")
        bindings["battery_min_soc"] = per_device("number.{prefix}_solis_{device}_over_discharge_soc")

        # Charge/discharge controls - using slot 1 for Predbat primary control
        bindings["charge_start_time"] = per_device("select.{prefix}_solis_{device}_charge_slot1_start_time")
        bindings["charge_end_time"] = per_device("select.{prefix}_solis_{device}_charge_slot1_end_time")  # Same selector, parsed
        bindings["charge_limit"] = per_device("number.{prefix}_solis_{device}_charge_slot1_soc")
        bindings["charge_rate"] = per_device("number.{prefix}_solis_{device}_charge_slot1_power")
        bindings["scheduled_charge_enable"] = per_device("switch.{prefix}_solis_{device}_charge_slot1_enable")

        bindings["discharge_start_time"] = per_device("select.{prefix}_solis_{device}_discharge_slot1_start_time")
        bindings["discharge_end_time"] = per_device("select.{prefix}_solis_{device}_discharge_slot1_end_time")
        bindings["discharge_target_soc"] = per_device("number.{prefix}_solis_{device}_discharge_slot1_soc")
        bindings["discharge_rate"] = per_device("number.{prefix}_solis_{device}_discharge_slot1_power")
        bindings["scheduled_discharge_enable"] = per_device("switch.{prefix}_solis_{device}_discharge_slot1_enable")
        # The inverter holds separate charge and discharge limits, which can differ (GH#4940), and a
        # slot can only be set as high as its cap (issue #5187). Each direction's slot power limit
        # goes to inverter_limit_charge/_discharge, and battery_rate_max, which caps both, is the
        # larger of the two. The limits were bound with overwrite=False (SOLIS_LEGACY_USER_WINS) so one
        # stated in apps.yaml (an AC rating, a DNO cap) still wins.
        bindings["battery_rate_max"] = per_device("sensor.{prefix}_solis_{device}_battery_rate_max")
        bindings["inverter_limit_charge"] = per_device("sensor.{prefix}_solis_{device}_slot_charge_power_max")
        bindings["inverter_limit_discharge"] = per_device("sensor.{prefix}_solis_{device}_slot_discharge_power_max")
        bindings["inverter_limit"] = per_device("sensor.{prefix}_solis_{device}_inverter_size")
        bindings["export_limit"] = per_device("number.{prefix}_solis_{device}_max_export_power")
        return bindings

    def _discovery_pv_entities(self, sn):
        """The PV sensors automatic_config() binds for every inverter it lists in pv_devices, battery or not.

        automatic_config() builds pv_today and pv_power over every discovered inverter so a PV-only
        inverter's generation still counts (GH#4922). A PV-only record carries just these (spec D12); a
        driven record carries them among the rest (_discovery_entities()). Each entity id is the same
        f-string automatic_config() builds, over the same lower-cased serial.
        """
        prefix = self.prefix
        device = sn.lower()
        return {
            "pv_today": {"entity_id": f"sensor.{prefix}_solis_{device}_pv_energy_total", "access": "r"},
            "pv_power": {"entity_id": f"sensor.{prefix}_solis_{device}_pv_power", "access": "r"},
        }

    def _discovery_entities(self, sn):
        """The settings automatic_config() binds for one battery inverter, as discovery entity descriptors.

        Each entity id is the same f-string automatic_config() builds for that setting, over the same
        lower-cased serial, so the two cannot drift without the agreement test failing. access is "rw"
        for a setting inverter.py writes (the slot 1 schedule, SoC and power controls) and "r" for one
        it only reads.

        One automatic_config() binding is deliberately absent: battery_power_invert, which becomes invert
        on battery_power. reserve is the Battery Reserve SOC Predbat writes, and battery_min_soc the
        over-discharge SOC it only reads (this supersedes spec D9, which dated from reserve being bound
        to the over-discharge SOC).

        load_today, pv_today, load_power and pv_power are carried even when solis_cloud_pv_load_ignore
        stops automatic_config() binding them: the record describes the device, and the user's opt-out
        is the coordinator's to apply (spec D11).
        """
        prefix = self.prefix
        device = sn.lower()
        entities = {
            "soc_percent": {"entity_id": f"sensor.{prefix}_solis_{device}_battery_soc", "access": "r", "unit": "%"},
            "battery_scaling": {"entity_id": f"sensor.{prefix}_solis_{device}_battery_soh", "access": "r"},
            "battery_power": {"entity_id": f"sensor.{prefix}_solis_{device}_battery_power", "access": "r", "invert": True},
            "grid_power": {"entity_id": f"sensor.{prefix}_solis_{device}_grid_power", "access": "r"},
            "battery_voltage": {"entity_id": f"sensor.{prefix}_solis_{device}_battery_voltage", "access": "r"},
            "load_today": {"entity_id": f"sensor.{prefix}_solis_{device}_total_load_energy", "access": "r"},
            "load_power": {"entity_id": f"sensor.{prefix}_solis_{device}_load_power", "access": "r"},
        }
        entities.update(self._discovery_pv_entities(sn))
        entities.update(
            {
                "import_today": {"entity_id": f"sensor.{prefix}_solis_{device}_today_import_energy", "access": "r"},
                "export_today": {"entity_id": f"sensor.{prefix}_solis_{device}_today_export_energy", "access": "r"},
                "reserve": {"entity_id": f"number.{prefix}_solis_{device}_reserve_soc", "access": "rw", "unit": "%"},
                "battery_min_soc": {"entity_id": f"number.{prefix}_solis_{device}_over_discharge_soc", "access": "r", "unit": "%"},
                "charge_start_time": {"entity_id": f"select.{prefix}_solis_{device}_charge_slot1_start_time", "access": "rw", "domain": "select", "format": "HH:MM:SS"},
                "charge_end_time": {"entity_id": f"select.{prefix}_solis_{device}_charge_slot1_end_time", "access": "rw", "domain": "select", "format": "HH:MM:SS"},
                "charge_limit": {"entity_id": f"number.{prefix}_solis_{device}_charge_slot1_soc", "access": "rw", "unit": "%"},
                "charge_rate": {"entity_id": f"number.{prefix}_solis_{device}_charge_slot1_power", "access": "rw", "unit": "W"},
                "scheduled_charge_enable": {"entity_id": f"switch.{prefix}_solis_{device}_charge_slot1_enable", "access": "rw", "domain": "switch"},
                "discharge_start_time": {"entity_id": f"select.{prefix}_solis_{device}_discharge_slot1_start_time", "access": "rw", "domain": "select", "format": "HH:MM:SS"},
                "discharge_end_time": {"entity_id": f"select.{prefix}_solis_{device}_discharge_slot1_end_time", "access": "rw", "domain": "select", "format": "HH:MM:SS"},
                "discharge_target_soc": {"entity_id": f"number.{prefix}_solis_{device}_discharge_slot1_soc", "access": "rw", "unit": "%"},
                "discharge_rate": {"entity_id": f"number.{prefix}_solis_{device}_discharge_slot1_power", "access": "rw", "unit": "W"},
                "scheduled_discharge_enable": {"entity_id": f"switch.{prefix}_solis_{device}_discharge_slot1_enable", "access": "rw", "domain": "switch"},
                "battery_rate_max": {"entity_id": f"sensor.{prefix}_solis_{device}_battery_rate_max", "access": "r", "unit": "W"},
                "inverter_limit_charge": {"entity_id": f"sensor.{prefix}_solis_{device}_slot_charge_power_max", "access": "r", "unit": "W"},
                "inverter_limit_discharge": {"entity_id": f"sensor.{prefix}_solis_{device}_slot_discharge_power_max", "access": "r", "unit": "W"},
                "inverter_limit": {"entity_id": f"sensor.{prefix}_solis_{device}_inverter_size", "access": "r"},
                "export_limit": {"entity_id": f"number.{prefix}_solis_{device}_max_export_power", "access": "r", "unit": "W"},
            }
        )
        return entities

    def _discovery_export_limit(self, sn):
        """The configured maximum export power (register 499) in watts, or None when there is no configured figure.

        Converted exactly as publish_entities() presents the max_export_power number that
        automatic_config() binds export_limit to, via export_power_cid_to_watts(). publish_entities()
        shows an unread or 0 register as 99999 W, a "no limit" placeholder rather than a configured
        figure, so neither is reported as a rating.
        """
        return export_power_cid_to_watts(self.cached_values.get(sn, {}).get(SOLIS_CID_MAX_EXPORT_POWER))

    def build_discovery(self):
        """
        Describe the discovered Solis inverters for the discovery catalogue.

        Reads only what the component already holds - self.inverter_sn, self.inverter_details, self.battery_seen,
        self.cached_values, self.parallel_battery_count and the parallel fold - so this adds no API calls and changes no
        state. Reporting is independent of self.automatic, but for a folded parallel master's
        inverter_limit, which follows the inverter_size sensor it publishes.

        inverter_type "SolisCloud" is set for an inverter Predbat drives: drives_battery(), the test the control
        path shares (Solis Cloud not saying "no battery", and batteryHealthSoh parsing as a number now or on an
        earlier poll), and neither a folded parallel slave nor a slave whose master's detail is unread. "battery" in
        functions is the hardware fact alone - details read and Solis Cloud not saying "no battery" - so a battery
        inverter that is not driven is still described. Every inverter reports "solar": discovery counts every
        inverter's PV, battery or not (include_pv_only). An inverter whose detail has not been read yet (empty, or a
        failed fetch) reports no functions at all rather than a misleading solar-only guess.

        Only a driven inverter carries capabilities (SOLIS_CLOUD_CAPABILITIES), the full entity map
        (_discovery_entities()) and the reports_soh flag. Any other inverter whose detail has been read - PV-only, or a
        battery inverter that is not driven - carries just its pv_today and pv_power (_discovery_pv_entities(), spec D12).
        One whose detail has not been read yet claims nothing at all. A solis_parallel_slaves slave folded into its
        master (folded_parallel_slaves()) is one such undriven battery inverter.

        Ratings are keyed by Predbat setting name where one exists. inverter_limit is inverterDetail's
        power in powerStr's unit - defaulted to "kW" exactly as publish_entities() does - reported only
        for a unit this code knows how to convert, never guessed; for a parallel master with its slaves
        folded in it is the group's power, as publish_entities() reports (parallel_group_inverter_size()). For a driven inverter,
        battery_min_soc is the over-discharge SoC register (158) and export_limit the configured export
        cap (_discovery_export_limit()), each only once the register has been read.

        A rating is a figure the device reports (spec D14), so two Predbat derivations are left out.
        battery_rate_max is an entity only: the larger of the max_charge_power and max_discharge_power
        numbers, each register current x get_nominal_voltage(). soc_max is not reported at all: a kWh
        capacity is register 172 x a voltage that is either inferred (for an HV pack still a live
        reading, GH#5090) or the user's solis_nominal_voltage, and automatic_config() binds no soc_max
        entity either.

        Battery ratings carry only stated facts. Register 172 (SOLIS_CID_BATTERY_CAPACITY) is the
        per-battery Ah; battery_capacity_ah reports the bank total - register 172 x
        parallel_battery_count, the same product publish_entities() uses - so it means the same
        thing here as on every other reporter. battery_pack_count carries the pack count alongside
        it, and both are always reported for a battery inverter.

        Deliberately not reported: inverterName (user-set free text that can hold an address);
        firmware (inverterDetail carries none); any station or account ID (none is held).
        The TOU V2 register layout is reported as the flag "tou_v2" - how the inverter is driven,
        not something it can do.

        hybrid comes from inverterDetail's machine (solis_machine_hybrid()): True for a hybrid range (EH, RHI),
        False for an AC-coupled storage range (EA, RAI), left out for every other name - the grid-tied GR range
        and a missing machine. productModel is not used: live details carry a numeric code there. The machine name is
        static device info, so the value does not move between polls. The discovery coordinator sets
        inverter_hybrid from it.

        Returns None when no inverter has been discovered yet.
        """
        if not self.inverter_sn:
            return None

        inverters = []
        folded = self.parallel_fold()
        for sn in self.inverter_sn:
            detail = self.inverter_details.get(sn, {}) or {}
            has_battery = bool(detail) and not self._reports_no_battery(detail)
            try:
                float(detail.get("batteryHealthSoh"))
                reports_soh = True
            except (TypeError, ValueError):
                reports_soh = False
            # automatic_config()'s own predicate for an inverter it configures - the source of truth. A parallel slave
            # folded into its master is left to the master, so it is described like a battery inverter it declines.
            drives_it = self.drives_battery(sn) and sn not in folded and not self.waiting_for_parallel_master(sn)

            info = {}
            if detail.get("productModel"):
                info["model"] = str(detail["productModel"])

            ratings = {}
            power = detail.get("power")
            if self.folded_slaves_of(sn):
                # A folded parallel master's inverter_size sensor is the group's, so its rating is too (publish_entities())
                group_power = self.parallel_group_inverter_size(sn)
                power = group_power if group_power is not None else power
            try:
                power = float(power)
            except (TypeError, ValueError):
                power = 0.0
            power_unit = str(detail.get("powerStr", "kW")).strip()
            if power > 0 and power_unit == "kW":
                ratings["inverter_limit"] = power * 1000.0
            elif power > 0 and power_unit == "W":
                ratings["inverter_limit"] = power
            if has_battery:
                capacity_ah = parse_cid_number(self.cached_values.get(sn, {}).get(SOLIS_CID_BATTERY_CAPACITY), default=0.0)
                if capacity_ah > 0:
                    pack_count = self.parallel_battery_count.get(sn, 1)
                    ratings["battery_capacity_ah"] = capacity_ah * pack_count
                    ratings["battery_pack_count"] = pack_count
            if drives_it:
                min_soc = parse_cid_int(self.cached_values.get(sn, {}).get(SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC), minimum=0, maximum=100)
                if min_soc is not None:
                    ratings["battery_min_soc"] = min_soc
                export_limit = self._discovery_export_limit(sn)
                if export_limit is not None:
                    ratings["export_limit"] = export_limit

            if drives_it:
                entities = self._discovery_entities(sn)
            elif detail:
                entities = self._discovery_pv_entities(sn)
            else:
                entities = None

            flags = []
            if drives_it:
                flags.append("reports_soh")
            if self.is_tou_v2_mode(sn):
                flags.append("tou_v2")

            inverters.append(
                inverter_record(
                    "solis:{}".format(sn),
                    connection="cloud",
                    inverter_type="SolisCloud" if drives_it else None,
                    composition="direct",
                    hybrid=solis_machine_hybrid(detail.get("machine")),
                    functions=(["solar", "battery"] if has_battery else ["solar"]) if detail else None,
                    capabilities=dict(SOLIS_CLOUD_CAPABILITIES) if drives_it else None,
                    flags=flags,
                    hardware_ids={"serial": sn},
                    info=info,
                    ratings=ratings,
                    entities=entities,
                )
            )

        return {"automatic": self.automatic, "inverters": inverters}

    async def poll_inverter_data(self, inverter_sn, cid_list, batch=True):
        """Poll CID values for specific inverter"""
        self.log("Solis API: Polling data for inverter {}".format(inverter_sn))
        try:
            if batch:
                values, infos = await self.read_batch(inverter_sn, cid_list)
            else:
                values = {}
                infos = {}
                for cid in cid_list:
                    value, info = await self.read_cid(inverter_sn, cid)
                    values[cid] = value
                    infos[cid] = copy.deepcopy(info)

            # Update cached values, initialising each cache on its own: show_soc_limit_now() can create
            # cached_values[inverter_sn] before the first successful poll, with no cached_infos entry
            self.cached_values.setdefault(inverter_sn, {}).update(values)
            self.cached_infos.setdefault(inverter_sn, {}).update(infos)

            return True

        except Exception as e:
            self.log(f"Warn: Solis API poll failed for {inverter_sn}: {e}")
            # Preserve old cached values
            return False

    def _calculate_max_currents(self, inverter_sn):
        """Calculate maximum charge/discharge currents for inverter"""
        values = self.cached_values.get(inverter_sn, {})
        battery_count = self.parallel_battery_count.get(inverter_sn, 1)

        # Calculate max charge current
        max_charge = 100.0  # Default fallback
        max_charge_current_str = values.get(SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT)
        if max_charge_current_str:
            per_battery_max = parse_cid_number(max_charge_current_str, minimum=0)
            if per_battery_max is not None:
                max_charge = float(per_battery_max * battery_count)
            # Otherwise the default 100A is used
        self.max_charge_current[inverter_sn] = max_charge

        # Calculate max discharge current
        max_discharge = 100.0  # Default fallback
        max_discharge_current_str = values.get(SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT)
        if max_discharge_current_str:
            per_battery_max = parse_cid_number(max_discharge_current_str, minimum=0)
            if per_battery_max is not None:
                max_discharge = float(per_battery_max * battery_count)
            # Otherwise the default 100A is used
        self.max_discharge_current[inverter_sn] = max_discharge

        # Name the inputs: the product alone cannot tell a 100A register on one pack from 50A on two,
        # or either from the 100A used when the register was never read
        charge_source = f"register {max_charge_current_str}A x {battery_count} pack(s)" if max_charge_current_str else "register not read, default"
        discharge_source = f"register {max_discharge_current_str}A x {battery_count} pack(s)" if max_discharge_current_str else "register not read, default"
        self.log(f"Solis API: Calculated max currents for {inverter_sn}: charge={max_charge}A ({charge_source}), discharge={max_discharge}A ({discharge_source})")

    def get_live_battery_voltage(self, inverter_sn):
        """
        Return the live measured pack voltage, or the last one this inverter reported, or None.

        This is the reading that moves with state of charge. It identifies an HV pack and is
        published as a sensor for display, but must not be used for amp<->watt conversions on an
        LV pack - see get_nominal_voltage().
        """
        detail = self.inverter_details.get(inverter_sn, {})
        try:
            voltage = float(detail.get("batteryVoltage"))
        except (ValueError, TypeError):
            voltage = None
        if voltage and voltage > 0:
            self.live_voltage_last_known[inverter_sn] = voltage
            return voltage
        return self.live_voltage_last_known.get(inverter_sn)

    def get_bms_charge_voltage(self, inverter_sn):
        """
        Return the BMS-requested charge voltage for this pack, or None if it isn't reported.

        Unlike the live pack voltage this is a setting rather than a measurement, so it holds
        still, and it is what distinguishes a 15S pack from a 16S one (53.2V vs 56.5-58.4V across
        14 sampled systems). inverterDetail carries it top level as batteryAcvSet and per battery
        as batteryList[].batteryChargingVoltage; the two agreed on every system sampled, so either
        will do and the first non-zero one wins. Some inverters report neither (one S5-EH1P3.6K-L
        had batteryChargingVoltage absent and batteryAcvSet 0.0), hence the None case.
        """
        detail = self.inverter_details.get(inverter_sn, {})
        candidates = [detail.get("batteryAcvSet")]
        for entry in detail.get("batteryList") or []:
            if isinstance(entry, dict):
                candidates.append(entry.get("batteryChargingVoltage"))
        for candidate in candidates:
            try:
                voltage = float(candidate)
            except (ValueError, TypeError):
                continue
            if voltage > 0:
                return voltage
        return None

    def get_nominal_voltage(self, inverter_sn):
        """
        Return the voltage to use for amp<->watt conversions on this inverter.

        The inverter holds its limits as currents (CID 7224/7226, and the per-slot currents), so
        every watt value Predbat sees is derived. Deriving them from the live measured voltage made
        a fixed 70A limit republish as anything from 3352W to 3726W as the pack moved with state of
        charge, dragging battery_rate_max, the write tolerance computed from it and the read-back of
        every rate setpoint along with it (issue #5090). Live voltage swings 10-14% over a month on
        every system sampled, so this affected all of them, not just edge cases. In priority order:

          1. solis_nominal_voltage from apps.yaml - the pack's real nominal voltage, and the only
             source here that is a stated physical property rather than an inference;
          2. a live reading above 60V means an HV pack, where the live voltage continues to be used
             as it has been since issue #4493. No LV system sampled exceeded 57.5V. HV packs still
             drift for want of field data to classify them by; solis_nominal_voltage fixes that;
          3. otherwise an LV pack, classified by the BMS-requested charge voltage: 16S (51.2V
             nominal) at or above 55V, 15S (48V nominal) below it. Both are settings rather than
             measurements, so the result holds still across polls;
          4. otherwise the 48V fallback, for a pack that reports no charge voltage at all.

        The live reading cannot do the classifying itself, which is what made the first attempt at
        this wrong: 15S packs average 49.3-50.4V and 16S 52.6-54.4V, but a full 15S reaches 53.5V
        and a low 16S drops to 47.1V, so a single sample lands in the wrong class. batteryType is
        no help either - it names the BMS protocol, not the pack, and PYLON_LV was reported by both
        classes.
        """
        if self.nominal_pack_voltage:
            return self.nominal_pack_voltage
        live_voltage = self.get_live_battery_voltage(inverter_sn)
        if live_voltage and live_voltage > SOLIS_HV_BATTERY_VOLTAGE:
            return live_voltage
        charge_voltage = self.get_bms_charge_voltage(inverter_sn)
        if charge_voltage:
            nominal = SOLIS_LV_16S_NOMINAL_VOLTAGE if charge_voltage >= SOLIS_LV_16S_CHARGE_VOLTAGE else SOLIS_LV_15S_NOMINAL_VOLTAGE
            self.report_nominal_voltage(inverter_sn, nominal, f"a BMS charge voltage of {charge_voltage}V")
            return nominal
        self.report_nominal_voltage(inverter_sn, self.nominal_voltage, "no BMS charge voltage being reported, so the pack class is unknown")
        return self.nominal_voltage

    def report_nominal_voltage(self, inverter_sn, nominal, reason):
        """Log the conversion voltage chosen for an LV pack, but only when it changes.

        get_nominal_voltage() runs for every published entity, several times a second during a
        publish cycle, so this cannot log unconditionally. Keyed on the value rather than a
        once-only flag so that a pack being reclassified - which should not happen, and is worth
        seeing if it does - is still reported.
        """
        if self.nominal_voltage_reported.get(inverter_sn) == nominal:
            return
        self.nominal_voltage_reported[inverter_sn] = nominal
        self.log(f"Solis API: {inverter_sn} will use {nominal}V for amp<->watt conversions, from {reason} - set solis_nominal_voltage in apps.yaml to state the pack's nominal voltage directly")

    def get_capacity_voltage(self, inverter_sn):
        """
        Return the configured nominal pack voltage to use for the battery capacity calculation,
        or None if solis_nominal_voltage isn't set. Separate from get_nominal_voltage() only so
        that the caller can tell a configured value from an inferred one and flag the published
        capacity accordingly - when solis_nominal_voltage *is* set, both return it.

        Note on the None case: DEYE's equivalent (nominal_pack_voltage()/derive_battery_capacity()
        in deye.py) refuses to publish a capacity at all rather than guess, on the basis that a
        wrong soc_max source is worse than none. Solis instead falls back to get_nominal_voltage()
        - since #5090 an inferred nominal rather than a live reading on an LV pack, so the published
        capacity holds still - and flags it unreliable (see the caller in publish_entities) so that
        existing installs which already had this sensor (using the old, worse, hard-coded 48V)
        don't lose it outright. A different tradeoff than DEYE's for the same underlying problem,
        worth reviewer scrutiny.
        """
        return self.nominal_pack_voltage

    async def fetch_entity_data(self, sn):
        """
        This use to fetch HA data for the charge/discharge windows directly from Home Assistant using get_state_wrapper()
        It is the opposite of publish_entities() (but only for the time windows)
        It is needed as we don't re-read the actual values from Solis API all the time and Predbat is in control of the time windows

        If the get_state_wrapper returns None then we will skip this value as its not in HA at the moment.

        Loop over each of the windows (that are present) and get the values from HA
        """

        sn_lower = sn.lower()
        for slot in range(1, 7):
            for direction in ['charge', 'discharge']:
                if sn not in self.charge_discharge_time_windows:
                    self.charge_discharge_time_windows[sn] = {}
                if slot not in self.charge_discharge_time_windows[sn]:
                    continue
                # Build the entity IDs
                enable_entity_id = f"switch.{self.prefix}_solis_{sn_lower}_{direction}_slot{slot}_enable"
                start_time_entity_id = f"select.{self.prefix}_solis_{sn_lower}_{direction}_slot{slot}_start_time"
                end_time_entity_id = f"select.{self.prefix}_solis_{sn_lower}_{direction}_slot{slot}_end_time"
                soc_entity_id = f"number.{self.prefix}_solis_{sn_lower}_{direction}_slot{slot}_soc"
                power_entity_id = f"number.{self.prefix}_solis_{sn_lower}_{direction}_slot{slot}_power"
                # Fetch the values from HA
                enable_state = self.get_state_wrapper(enable_entity_id)
                start_time_state = self.get_state_wrapper(start_time_entity_id)
                end_time_state = self.get_state_wrapper(end_time_entity_id)
                soc_state = self.get_state_wrapper(soc_entity_id)
                power_state = self.get_state_wrapper(power_entity_id)
                # Update the internal structure if we got a value
                if enable_state is not None:
                    self.charge_discharge_time_windows[sn][slot][f"{direction}_enable"] = 1 if enable_state.lower() == 'on' else 0
                if start_time_state is not None:
                    self.charge_discharge_time_windows[sn][slot][f"{direction}_start_time"] = start_time_state[:5]
                if end_time_state is not None:
                    self.charge_discharge_time_windows[sn][slot][f"{direction}_end_time"] = end_time_state[:5]
                if soc_state is not None:
                    try:
                        self.charge_discharge_time_windows[sn][slot][f"{direction}_soc"] = int(soc_state)
                    except (ValueError, TypeError):
                        pass
                if power_state is not None:
                    try:
                        max_current_amps = self.max_charge_current.get(sn, 100) if direction == 'charge' else self.max_discharge_current.get(sn, 100)
                        value = max(0, min(int(float(power_state) / self.get_nominal_voltage(sn)), max_current_amps))
                        self.charge_discharge_time_windows[sn][slot][f"{direction}_current"] = value
                    except (ValueError, TypeError):
                        pass

    def publish_slot_entities(self, inverter_sn):
        """Publish one inverter's charge/discharge slot controls from the in-memory schedule.

        Shared by publish_entities() and the slot event handlers. Those handlers run on the caller's
        loop, so they publish just the slots they changed rather than every entity.
        """
        prefix = self.prefix
        detail = self.inverter_details.get(inverter_sn, {})
        inverter_name = detail.get("inverterName", inverter_sn)
        inverter_sn_lower = inverter_sn.lower()

        # Get decoded time windows if available (works with both old and new methods)
        time_windows = self.charge_discharge_time_windows.get(inverter_sn, {})

        # Publish charge slot controls (only for slots present in decoded data)
        for slot_num in range(1, 7):
            # Get slot data from decoded windows - skip if not available
            slot_data = time_windows.get(slot_num, None)
            if slot_data is None:
                continue

            # Enable switch
            if "charge_enable" in slot_data:
                try:
                    charge_enable = int(slot_data["charge_enable"])
                except (ValueError, TypeError):
                    charge_enable = 0
                entity_id = f"switch.{prefix}_solis_{inverter_sn_lower}_charge_slot{slot_num}_enable"
                self.dashboard_item(
                    entity_id,
                    state="on" if charge_enable else "off",
                    attributes={
                        "friendly_name": f"Solis {inverter_name} Charge Slot {slot_num} Enable",
                        "icon": "mdi:battery-charging",
                    },
                    app="solis"
                )

            # Start time selector
            if "charge_start_time" in slot_data:
                entity_id = f"select.{prefix}_solis_{inverter_sn_lower}_charge_slot{slot_num}_start_time"
                start_time = slot_data["charge_start_time"]
                # Convert HH:MM to HH:MM:00 format
                if start_time and ":" in start_time and len(start_time.split(":")) == 2:
                    time_value = start_time + ":00"
                else:
                    time_value = start_time or "00:00:00"
                self.dashboard_item(
                    entity_id,
                    state=time_value,
                    attributes={
                        "friendly_name": f"Solis {inverter_name} Charge Slot {slot_num} Start Time",
                        "options": OPTIONS_TIME,
                        "icon": "mdi:clock-start",
                    },
                    app="solis"
                )

            # End time selector
            if "charge_end_time" in slot_data:
                entity_id = f"select.{prefix}_solis_{inverter_sn_lower}_charge_slot{slot_num}_end_time"
                end_time = slot_data["charge_end_time"]
                # Convert HH:MM to HH:MM:00 format
                if end_time and ":" in end_time and len(end_time.split(":")) == 2:
                    end_time_value = end_time + ":00"
                else:
                    end_time_value = end_time or "00:00:00"
                self.dashboard_item(
                    entity_id,
                    state=end_time_value,
                    attributes={
                        "friendly_name": f"Solis {inverter_name} Charge Slot {slot_num} End Time",
                        "options": OPTIONS_TIME,
                        "icon": "mdi:clock-end",
                    },
                    app="solis"
                )

            # SOC target number
            if "charge_soc" in slot_data:
                entity_id = f"number.{prefix}_solis_{inverter_sn_lower}_charge_slot{slot_num}_soc"
                try:
                    soc_value = int(slot_data["charge_soc"])
                except (ValueError, TypeError):
                    soc_value = 0
                self.dashboard_item(
                    entity_id,
                    state=soc_value,
                    attributes={
                        "friendly_name": f"Solis {inverter_name} Charge Slot {slot_num} SOC",
                        "unit_of_measurement": "%",
                        "min": 0,
                        "max": 100,
                        "step": 1,
                        "icon": "mdi:battery",
                    },
                    app="solis"
                )

            # Current limit number (displayed as power in watts)
            if "charge_current" in slot_data:
                entity_id = f"number.{prefix}_solis_{inverter_sn_lower}_charge_slot{slot_num}_power"
                current_value_amps = slot_data["charge_current"]

                # Convert amps to watts for display
                current_value_watts = None
                if current_value_amps is not None:
                    try:
                        current_value_watts = int(float(current_value_amps) * self.get_nominal_voltage(inverter_sn))
                    except (ValueError, TypeError):
                        self.log("Warn: Failed to convert charge current to watts for {} slot {}: {}".format(inverter_sn, slot_num, current_value_amps))  # Debug log

                # The most the slot can actually be set to, falling back to the battery limit until it is known
                max_power_watts = self.slot_power_limits(inverter_sn)["charge"] or int(self.max_charge_current.get(inverter_sn, 100) * self.get_nominal_voltage(inverter_sn))

                self.dashboard_item(
                    entity_id,
                    state=current_value_watts,
                    attributes={
                        "friendly_name": f"Solis {inverter_name} Charge Slot {slot_num} Power",
                        "unit_of_measurement": "W",
                        "min": 0,
                        "max": max_power_watts,
                        "step": self.get_nominal_voltage(inverter_sn),
                        "device_class": "power",
                        "icon": "mdi:flash",
                    },
                    app="solis"
                )

        # Publish discharge slot controls (only for slots present in decoded data)
        for slot_num in range(1, 7):
            # Get slot data from decoded windows - skip if not available
            slot_data = time_windows.get(slot_num, None)
            if slot_data is None:
                continue

            # Enable switch
            if "discharge_enable" in slot_data:
                entity_id = f"switch.{prefix}_solis_{inverter_sn_lower}_discharge_slot{slot_num}_enable"
                try:
                    discharge_enable = int(slot_data["discharge_enable"])
                except (ValueError, TypeError):
                    discharge_enable = 0
                self.dashboard_item(
                    entity_id,
                    state="on" if discharge_enable else "off",
                    attributes={
                        "friendly_name": f"Solis {inverter_name} Discharge Slot {slot_num} Enable",
                        "icon": "mdi:battery-minus",
                    },
                    app="solis"
                )

            # Start time selector
            if "discharge_start_time" in slot_data:
                entity_id = f"select.{prefix}_solis_{inverter_sn_lower}_discharge_slot{slot_num}_start_time"
                start_time = slot_data["discharge_start_time"]
                # Convert HH:MM to HH:MM:00 format
                if start_time and ":" in start_time and len(start_time.split(":")) == 2:
                    time_value = start_time + ":00"
                else:
                    time_value = start_time or "00:00:00"
                self.dashboard_item(
                    entity_id,
                    state=time_value,
                    attributes={
                        "friendly_name": f"Solis {inverter_name} Discharge Slot {slot_num} Start Time",
                        "options": OPTIONS_TIME,
                        "icon": "mdi:clock-start",
                    },
                    app="solis"
                )

            # End time selector
            if "discharge_end_time" in slot_data:
                entity_id = f"select.{prefix}_solis_{inverter_sn_lower}_discharge_slot{slot_num}_end_time"
                end_time = slot_data["discharge_end_time"]
                # Convert HH:MM to HH:MM:00 format
                if end_time and ":" in end_time and len(end_time.split(":")) == 2:
                    end_time_value = end_time + ":00"
                else:
                    end_time_value = end_time or "00:00:00"
                self.dashboard_item(
                    entity_id,
                    state=end_time_value,
                    attributes={
                        "friendly_name": f"Solis {inverter_name} Discharge Slot {slot_num} End Time",
                        "options": OPTIONS_TIME,
                        "icon": "mdi:clock-end",
                    },
                    app="solis"
                )

            # SOC target number
            if "discharge_soc" in slot_data:
                entity_id = f"number.{prefix}_solis_{inverter_sn_lower}_discharge_slot{slot_num}_soc"
                try:
                    soc_value = int(slot_data["discharge_soc"])
                except (ValueError, TypeError):
                    soc_value = 0
                self.dashboard_item(
                    entity_id,
                    state=soc_value,
                    attributes={
                        "friendly_name": f"Solis {inverter_name} Discharge Slot {slot_num} SOC",
                        "unit_of_measurement": "%",
                        "min": 0,
                        "max": 100,
                        "step": 1,
                        "icon": "mdi:battery",
                    },
                    app="solis"
                )

            # Current limit number (displayed as power in watts)
            if "discharge_current" in slot_data:
                entity_id = f"number.{prefix}_solis_{inverter_sn_lower}_discharge_slot{slot_num}_power"
                current_value_amps = slot_data["discharge_current"]

                # Convert amps to watts for display
                current_value_watts = None
                if current_value_amps is not None:
                    try:
                        current_value_watts = int(float(current_value_amps) * self.get_nominal_voltage(inverter_sn))
                    except (ValueError, TypeError):
                        self.log("Warn: Failed to convert discharge current to watts for {} slot {}: {}".format(inverter_sn, slot_num, current_value_amps))  # Debug log

                # The most the slot can actually be set to, falling back to the battery limit until it is known
                max_power_watts = self.slot_power_limits(inverter_sn)["discharge"] or int(self.max_discharge_current.get(inverter_sn, 100) * self.get_nominal_voltage(inverter_sn))

                self.dashboard_item(
                    entity_id,
                    state=current_value_watts,
                    attributes={
                        "friendly_name": f"Solis {inverter_name} Discharge Slot {slot_num} Power",
                        "unit_of_measurement": "W",
                        "min": 0,
                        "max": max_power_watts,
                        "step": self.get_nominal_voltage(inverter_sn),
                        "device_class": "power",
                        "icon": "mdi:flash",
                    },
                    app="solis"
                )


    async def publish_entities(self):
        """Publish all entities to Home Assistant"""
        prefix = self.prefix

        for inverter_sn in self.inverter_sn:
            # Get inverter details for friendly name
            detail = self.inverter_details.get(inverter_sn, {})
            inverter_name = detail.get("inverterName", inverter_sn)
            inverter_sn_lower = inverter_sn.lower()

            # Get cached values for this inverter
            values = self.cached_values.get(inverter_sn, {})

            # Inverter size - for a parallel master with its slaves folded in, the group's, as it alone stands for the group
            power = detail.get("power")
            powerStr = detail.get("powerStr", "kW")
            if self.folded_slaves_of(inverter_sn):
                group_power = self.parallel_group_inverter_size(inverter_sn)
                if group_power is not None:
                    power = group_power
            entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_inverter_size"
            self.dashboard_item(
                entity_id,
                state=power,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Inverter Size",
                    "unit_of_measurement": powerStr,
                    "device_class": "power",
                    "state_class": "measurement",
                    "icon": "mdi:solar-power",
                },
                app="solis"
            )

            # Publish sensors from inverter detail API (not CID-based)
            # Total Load Energy
            entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_total_load_energy"
            total_load = detail.get("homeLoadTotalEnergy")
            total_load_units = detail.get("homeLoadTotalEnergyStr", "kWh")
            try:
                total_load = float(total_load)
                if total_load_units == 'MWh':
                    total_load *= 1000.0
                    total_load_units = 'kWh'
            except (ValueError, TypeError):
                pass
            self.dashboard_item(
                entity_id,
                state=total_load,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Total Load Energy",
                    "unit_of_measurement": total_load_units,
                    "device_class": "energy",
                    "state_class": "total_increasing",
                    "icon": "mdi:home-lightning-bolt",
                },
                app="solis"
            )
            total_today = detail.get('homeLoadTodayEnergy')
            total_load_units = detail.get("homeLoadTodayEnergyStr", "kWh")
            entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_today_load_energy"
            self.dashboard_item(
                entity_id,
                state=total_today,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Today Load Energy",
                    "unit_of_measurement": total_load_units,
                    "device_class": "energy",
                    "state_class": "total_increasing",
                    "icon": "mdi:home-lightning-bolt",
                },
                app="solis"
            )

            # Total Export Energy
            entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_today_export_energy"
            total_export = detail.get("gridSellTodayEnergy")
            total_export_units = detail.get("gridSellTodayEnergyStr", "kWh")
            self.dashboard_item(
                entity_id,
                state=total_export,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Today Export Energy",
                    "unit_of_measurement": total_export_units,
                    "device_class": "energy",
                    "state_class": "total_increasing",
                    "icon": "mdi:transmission-tower-export",
                },
                app="solis"
            )

            # Total Import Energy
            entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_today_import_energy"
            total_import = detail.get("gridPurchasedTodayEnergy")
            total_import_units = detail.get("gridPurchasedTodayEnergyStr", "kWh")
            self.dashboard_item(
                entity_id,
                state=total_import,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Today Import Energy",
                    "unit_of_measurement": total_import_units,
                    "device_class": "energy",
                    "state_class": "total_increasing",
                    "icon": "mdi:transmission-tower-import",
                },
                app="solis"
            )

            # Home grid energy today - published for observation only, not bound to any Predbat arg. On a
            # metered AC-coupled site whose live grid power and gridPurchasedTodayEnergy both read 0, this
            # was the one grid figure moving during the day (issue #5279). What it measures is undocumented
            # - it may be net import (purchased less sold) rather than import - so yesterday's counterparts
            # ride along as attributes, letting the day's final reading be checked against them. All four
            # are in kWh, converted from MWh as the other energy totals are, so they compare directly.
            # state_class "total" rather than "total_increasing": a net figure can fall. Only published
            # when the field is there, so installs whose detail lacks it get no permanently unknown entity.
            if detail.get("homeGridTodayEnergy") is not None:
                self.dashboard_item(
                    f"sensor.{prefix}_solis_{inverter_sn_lower}_today_home_grid_energy",
                    state=self._energy_kwh(detail, "homeGridTodayEnergy"),
                    attributes={
                        "friendly_name": f"Solis {inverter_name} Today Home Grid Energy",
                        "unit_of_measurement": "kWh",
                        "device_class": "energy",
                        "state_class": "total",
                        "icon": "mdi:transmission-tower",
                        "home_grid_yesterday_energy": self._energy_kwh(detail, "homeGridYesterdayEnergy"),
                        "grid_purchased_yesterday_energy": self._energy_kwh(detail, "gridPurchasedYesterdayEnergy"),
                        "grid_sell_yesterday_energy": self._energy_kwh(detail, "gridSellYesterdayEnergy"),
                    },
                    app="solis"
                )

            # Battery state of health - published as-is, including a literal 0 (issue #4494): a 0%
            # reading here can be a flaky/unavailable API response as well as a genuinely unhealthy
            # battery, and we don't know which, so it's reported honestly rather than guessed at.
            # Inverter.__init__ is where battery_scaling itself is protected from a 0 or negative
            # reading (retains the last known-good value rather than collapsing soc_max).
            battery_soh = detail.get("batteryHealthSoh")
            try:
                battery_soh = float(battery_soh) / 100.0
            except (ValueError, TypeError):
                battery_soh = None
            entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_battery_soh"
            self.dashboard_item(
                entity_id,
                state=battery_soh,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Battery State of Health",
                    "unit_of_measurement": "*",
                    "device_class": "battery",
                    "state_class": "measurement",
                    "icon": "mdi:battery-heart",
                },
                app="solis"
            )

            # Battery Capacity SOC (from detail API, not live CID)
            entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_battery_soc"
            battery_soc = detail.get("batteryCapacitySoc")
            try:
                battery_soc = float(battery_soc)
            except (ValueError, TypeError):
                pass
            self.dashboard_item(
                entity_id,
                state=battery_soc,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Battery SOC",
                    "unit_of_measurement": "%",
                    "device_class": "battery",
                    "state_class": "measurement",
                    "icon": "mdi:battery-50",
                },
                app="solis"
            )

            # PV Energy Total
            entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_pv_energy_total"
            pv_total = detail.get("eTotal")
            pv_total_unit = detail.get("eTotalStr", "kWh")
            if pv_total_unit == 'MWh':
                try:
                    pv_total = float(pv_total) * 1000.0
                    pv_total_unit = 'kWh'
                except (ValueError, TypeError):
                    pass
            self.dashboard_item(
                entity_id,
                state=pv_total,
                attributes={
                    "friendly_name": f"Solis {inverter_name} PV Energy Total",
                    "unit_of_measurement": pv_total_unit,
                    "device_class": "energy",
                    "state_class": "total_increasing",
                    "icon": "mdi:solar-power",
                },
                app="solis"
            )

            # PV Power (Real-time AC output power)
            entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_pv_power"
            pv_power = detail.get("pac")
            pv_power_unit = detail.get("pacStr", "kW")
            self.dashboard_item(
                entity_id,
                state=pv_power,
                attributes={
                    "friendly_name": f"Solis {inverter_name} PV Power",
                    "unit_of_measurement": pv_power_unit,
                    "device_class": "power",
                    "state_class": "measurement",
                    "icon": "mdi:solar-power",
                },
                app="solis"
            )

            # PV Voltage (from detail)
            entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_pv1_voltage"
            pv_voltage = detail.get("uPv1")
            pv_voltage_unit = detail.get("pvVoltageStr", "V")
            self.dashboard_item(
                entity_id,
                state=pv_voltage,
                attributes={
                    "friendly_name": f"Solis {inverter_name} PV1 Voltage",
                    "unit_of_measurement": pv_voltage_unit,
                    "device_class": "voltage",
                    "state_class": "measurement",
                    "icon": "mdi:lightning-bolt",
                },
                app="solis"
            )

            # PV Voltage (from detail)
            entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_pv2_voltage"
            pv_voltage = detail.get("uPv2")
            pv_voltage_unit = detail.get("pvVoltageStr", "V")
            self.dashboard_item(
                entity_id,
                state=pv_voltage,
                attributes={
                    "friendly_name": f"Solis {inverter_name} PV2 Voltage",
                    "unit_of_measurement": pv_voltage_unit,
                    "device_class": "voltage",
                    "state_class": "measurement",
                    "icon": "mdi:lightning-bolt",
                },
                app="solis"
            )

            # Product Model
            entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_product_model"
            product_model = detail.get("productModel")
            self.dashboard_item(
                entity_id,
                state=product_model,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Product Model",
                    "icon": "mdi:information-outline",
                },
                app="solis"
            )

            # Inverter Temperature
            entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_inverter_temperature"
            inverter_temp = detail.get("inverterTemperature")
            self.dashboard_item(
                entity_id,
                state=inverter_temp,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Inverter Temperature",
                    "unit_of_measurement": "°C",
                    "device_class": "temperature",
                    "state_class": "measurement",
                    "icon": "mdi:thermometer",
                },
                app="solis"
            )

            # Battery Power (from detail)
            entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_battery_power"
            battery_power = detail.get("batteryPower")
            battery_power_unit = detail.get("batteryPowerStr", "kW")
            self.dashboard_item(
                entity_id,
                state=battery_power,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Battery Power",
                    "unit_of_measurement": battery_power_unit,
                    "device_class": "power",
                    "state_class": "measurement",
                    "icon": "mdi:battery-charging",
                },
                app="solis"
            )

            # Battery Daily Energy Charged (from detail)
            entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_battery_energy_charged_today"
            battery_energy_charged = detail.get("batteryTodayChargeEnergy")
            battery_energy_charged_unit = detail.get("batteryTodayChargeEnergyStr", "kWh")
            self.dashboard_item(
                entity_id,
                state=battery_energy_charged,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Battery Energy Charged Today",
                    "unit_of_measurement": battery_energy_charged_unit,
                    "device_class": "energy",
                    "state_class": "total_increasing",
                    "icon": "mdi:battery-charging",
                },
                app="solis"
            )

            # Battery Daily Energy Discharged (from detail)
            entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_battery_energy_discharged_today"
            battery_energy_discharged = detail.get("batteryTodayDischargeEnergy")
            battery_energy_discharged_unit = detail.get("batteryTodayDischargeEnergyStr", "kWh")
            self.dashboard_item(
                entity_id,
                state=battery_energy_discharged,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Battery Energy Discharged Today",
                    "unit_of_measurement": battery_energy_discharged_unit,
                    "device_class": "energy",
                    "state_class": "total_increasing",
                    "icon": "mdi:battery-minus",
                },
                app="solis"
            )

            # Battery Voltage (from detail)
            entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_battery_voltage"
            battery_voltage = detail.get("batteryVoltage")
            battery_voltage_unit = detail.get("batteryVoltageStr", "V")
            self.dashboard_item(
                entity_id,
                state=battery_voltage,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Battery Voltage",
                    "unit_of_measurement": battery_voltage_unit,
                    "device_class": "voltage",
                    "state_class": "measurement",
                    "icon": "mdi:lightning-bolt",
                },
                app="solis"
            )

            # Battery Current (from detail)
            entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_battery_current"
            battery_current = detail.get("batteryCurrent")
            battery_current_unit = detail.get("batteryCurrentStr", "A")
            self.dashboard_item(
                entity_id,
                state=battery_current,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Battery Current",
                    "unit_of_measurement": battery_current_unit,
                    "device_class": "current",
                    "state_class": "measurement",
                    "icon": "mdi:current-dc",
                },
                app="solis"
            )

            # Load Power (from detail)
            entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_load_power"
            load_power = detail.get("familyLoadPower")
            load_power_unit = detail.get("familyLoadPowerStr", "kW")
            self.dashboard_item(
                entity_id,
                state=load_power,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Load Power",
                    "unit_of_measurement": load_power_unit,
                    "device_class": "power",
                    "state_class": "measurement",
                    "icon": "mdi:home-lightning-bolt",
                },
                app="solis"
            )

            # Grid Power (from detail)
            entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_grid_power"
            grid_power = detail.get("psum")
            grid_power_unit = detail.get("psumStr", "kW")
            self.dashboard_item(
                entity_id,
                state=grid_power,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Grid Power",
                    "unit_of_measurement": grid_power_unit,
                    "device_class": "power",
                    "state_class": "measurement",
                    "icon": "mdi:transmission-tower",
                },
                app="solis"
            )

            # Data logger timestamp from inverterDetail API (shows when the data logger last reported to SolisCloud)
            data_timestamp_ms = detail.get("dataTimestamp")
            if data_timestamp_ms is not None:
                try:
                    data_timestamp_dt = datetime.fromtimestamp(int(data_timestamp_ms) / 1000, tz=UTC)
                    self.dashboard_item(
                        f"sensor.{prefix}_solis_{inverter_sn_lower}_data_timestamp",
                        state=data_timestamp_dt.isoformat(),
                        attributes={
                            "friendly_name": f"Solis {inverter_name} Data Logger Timestamp",
                            "device_class": "timestamp",
                            "icon": "mdi:clock-check-outline",
                        },
                        app="solis"
                    )
                except (ValueError, TypeError, OSError):
                    self.log(f"Warn: Failed to parse dataTimestamp for {inverter_sn}: {data_timestamp_ms}")

            if not self.is_battery_inverter(inverter_sn):
                # Everything below is backed by a storage register, and a PV-only inverter's are never read (issue #5279)
                continue

            self.publish_slot_entities(inverter_sn)

            # Storage mode selector
            entity_id = f"select.{prefix}_solis_{inverter_sn_lower}_storage_mode"
            storage_mode_value = self.get_current_solis_mode_value(inverter_sn)
            mode_enum, mode_str = get_solis_mode_enum(storage_mode_value)

            # Use dynamic storage modes if available, otherwise static
            mode_options = list(SOLIS_STORAGE_MODES.keys())
            self.dashboard_item(
                entity_id,
                state=mode_str,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Storage Mode",
                    "options": mode_options,
                    "icon": "mdi:battery-sync",
                },
                app="solis"
            )

            # Battery reserve switch
            entity_id = f"switch.{prefix}_solis_{inverter_sn_lower}_battery_reserve"
            storage_mode_int = self.get_current_solis_mode_value(inverter_sn)
            reserve_on = (storage_mode_int & (1 << SOLIS_BIT_BACKUP_MODE)) != 0
            self.dashboard_item(
                entity_id,
                state="on" if reserve_on else "off",
                attributes={
                    "friendly_name": f"Solis {inverter_name} Battery Reserve",
                    "icon": "mdi:battery-heart-outline",
                },
                app="solis"
            )

            # Allow grid charging switch
            entity_id = f"switch.{prefix}_solis_{inverter_sn_lower}_allow_grid_charging"
            storage_mode_int = self.get_current_solis_mode_value(inverter_sn)
            grid_charging_on = (storage_mode_int & (1 << SOLIS_BIT_GRID_CHARGING)) != 0
            self.dashboard_item(
                entity_id,
                state="on" if grid_charging_on else "off",
                attributes={
                    "friendly_name": f"Solis {inverter_name} Allow Grid Charging",
                    "icon": "mdi:battery-charging-outline",
                },
                app="solis"
            )

            # Time of use switch
            entity_id = f"switch.{prefix}_solis_{inverter_sn_lower}_time_of_use"
            storage_mode_int = self.get_current_solis_mode_value(inverter_sn)
            tou_on = (storage_mode_int & (1 << SOLIS_BIT_TOU_MODE)) != 0
            self.dashboard_item(
                entity_id,
                state="on" if tou_on else "off",
                attributes={
                    "friendly_name": f"Solis {inverter_name} Time of Use Mode",
                    "icon": "mdi:clock-check-outline",
                },
                app="solis"
            )

            # Allow export switch (inverted logic: "0" = allow, "1" = block)
            entity_id = f"switch.{prefix}_solis_{inverter_sn_lower}_allow_export"
            allow_export_value = values.get(SOLIS_CID_ALLOW_EXPORT, None)
            allow_export_on = (allow_export_value == SOLIS_ALLOW_EXPORT_ON) if allow_export_value is not None else None
            self.dashboard_item(
                entity_id,
                state="on" if allow_export_on else "off" if allow_export_on is not None else None,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Allow Export",
                    "icon": "mdi:transmission-tower-export",
                },
                app="solis"
            )

            # Battery SOC limit numbers
            for cid, name, friendly, icon in SOLIS_SOC_LIMITS:
                self.publish_soc_limit(inverter_sn, cid, name, friendly, icon)

            # Battery max current numbers (displayed as power in watts)
            entity_id = f"number.{prefix}_solis_{inverter_sn_lower}_max_charge_power"
            max_charge_current_amps = values.get(SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT, None)

            # Convert amps to watts for display
            max_charge_power_watts = None
            if max_charge_current_amps is not None:
                max_charge_current_number = parse_cid_number(max_charge_current_amps, minimum=0)
                if max_charge_current_number is not None:
                    max_charge_power_watts = int(max_charge_current_number * self.get_nominal_voltage(inverter_sn))
                else:
                    self.log("Warn: Failed to convert max charge current to watts for {}: {}".format(inverter_sn, max_charge_current_amps))  # Debug log

            self.dashboard_item(
                entity_id,
                state=max_charge_power_watts,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Battery Max Charge Power",
                    "unit_of_measurement": "W",
                    "min": 0,
                    "max": int(1000 * self.get_nominal_voltage(inverter_sn)),
                    "step": self.get_nominal_voltage(inverter_sn),
                    "device_class": "power",
                    "icon": "mdi:battery-arrow-down-outline",
                },
                app="solis"
            )

            entity_id = f"number.{prefix}_solis_{inverter_sn_lower}_max_discharge_power"
            max_discharge_current_amps = values.get(SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT, None)

            # Convert amps to watts for display
            max_discharge_power_watts = None
            if max_discharge_current_amps is not None:
                max_discharge_current_number = parse_cid_number(max_discharge_current_amps, minimum=0)
                if max_discharge_current_number is not None:
                    max_discharge_power_watts = int(max_discharge_current_number * self.get_nominal_voltage(inverter_sn))
                else:
                    self.log("Warn: Failed to convert max discharge current to watts for {}: {}".format(inverter_sn, max_discharge_current_amps))  # Debug log

            self.dashboard_item(
                entity_id,
                state=max_discharge_power_watts,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Battery Max Discharge Power",
                    "unit_of_measurement": "W",
                    "min": 0,
                    "max": int(1000 * self.get_nominal_voltage(inverter_sn)),
                    "step": self.get_nominal_voltage(inverter_sn),
                    "device_class": "power",
                    "icon": "mdi:battery-arrow-up-outline",
                },
                app="solis"
            )

            # What each direction's slot can actually be set to - the planner's limits, not the raw
            # battery limit registers above (issue #5187). battery_rate_max caps charge and discharge
            # alike, so it is the larger of the two; automatic_config() binds each one separately (GH#4940)
            slot_power = self.slot_power_limits(inverter_sn)
            for direction in ("charge", "discharge"):
                self.dashboard_item(
                    f"sensor.{prefix}_solis_{inverter_sn_lower}_slot_{direction}_power_max",
                    state=slot_power[direction],
                    attributes={
                        "friendly_name": f"Solis {inverter_name} Slot {direction.capitalize()} Power Max",
                        "unit_of_measurement": "W",
                        "device_class": "power",
                        "icon": "mdi:battery-arrow-down-outline" if direction == "charge" else "mdi:battery-arrow-up-outline",
                    },
                    app="solis"
                )
            known_limits = [watts for watts in slot_power.values() if watts is not None]
            self.dashboard_item(
                f"sensor.{prefix}_solis_{inverter_sn_lower}_battery_rate_max",
                state=max(known_limits) if known_limits else None,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Battery Rate Max",
                    "unit_of_measurement": "W",
                    "device_class": "power",
                    "icon": "mdi:battery-sync-outline",
                },
                app="solis"
            )

            # Power control numbers
            entity_id = f"number.{prefix}_solis_{inverter_sn_lower}_power_limit"
            power_limit_value = values.get(SOLIS_CID_POWER_LIMIT, None)
            self.dashboard_item(
                entity_id,
                state=power_limit_value,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Power Limit",
                    "unit_of_measurement": "%",
                    "min": 0,
                    "max": 110,
                    "step": 1,
                    "icon": "mdi:transmission-tower-export",
                },
                app="solis"
            )

            entity_id = f"number.{prefix}_solis_{inverter_sn_lower}_max_output_power"
            max_output_power_value = values.get(SOLIS_CID_MAX_OUTPUT_POWER, None)
            self.dashboard_item(
                entity_id,
                state=max_output_power_value,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Max Output Power",
                    "unit_of_measurement": "%",
                    "min": 0,
                    "max": 100,
                    "step": 1,
                    "icon": "mdi:lightning-bolt-outline",
                },
                app="solis"
            )

            entity_id = f"number.{prefix}_solis_{inverter_sn_lower}_max_export_power"
            max_export_power_value = export_power_cid_to_watts(values.get(SOLIS_CID_MAX_EXPORT_POWER, None))
            if max_export_power_value is None:
                max_export_power_value = 99999  # Use large number to indicate no limit

            self.dashboard_item(
                entity_id,
                state=max_export_power_value,
                attributes={
                    "friendly_name": f"Solis {inverter_name} Max Export Power",
                    "unit_of_measurement": "W",
                    "min": 0,
                    "max": 1000000,
                    "step": 100,
                    "device_class": "power",
                    "icon": "mdi:transmission-tower-export",
                },
                app="solis"
            )

            battery_capacity_register = values.get(SOLIS_CID_BATTERY_CAPACITY, None)
            if battery_capacity_register is not None:
                battery_capacity_ah = parse_cid_number(battery_capacity_register, minimum=0)
                if battery_capacity_ah is not None:
                    # Must account for parallel batteries (issue #4493) - SOLIS_CID_BATTERY_CAPACITY
                    # is the per-battery Ah rating, same as the max charge/discharge current CIDs
                    # handled in _calculate_max_currents() above.
                    battery_count = self.parallel_battery_count.get(inverter_sn, 1)
                    # Prefer the configured nominal pack voltage. Without it, fall back to the
                    # inferred conversion voltage rather than dropping the sensor - existing
                    # installs already have this sensor published (albeit with the old, worse,
                    # hard-coded 48V figure) and losing it outright with no migration path was too
                    # disruptive. It's flagged as unreliable via the reliable/voltage_source
                    # attributes and a warning instead, matching neither "guess silently" nor "go
                    # unavailable silently" - reviewers may want a different tradeoff here.
                    capacity_voltage = self.get_capacity_voltage(inverter_sn)
                    reliable = capacity_voltage is not None
                    if not reliable:
                        capacity_voltage = self.get_nominal_voltage(inverter_sn)
                        # publish_entities() runs roughly once a minute - only warn once per
                        # inverter rather than forever, so this doesn't drown out the log for the
                        # many existing installs that haven't set solis_nominal_voltage yet.
                        if inverter_sn not in self.capacity_voltage_warned:
                            self.capacity_voltage_warned.add(inverter_sn)
                            self.log(
                                f"Warn: Solis API {inverter_name} battery capacity is estimated using an inferred pack voltage ({capacity_voltage}V), which is only within a few percent of the pack's true nominal voltage - "
                                "set solis_nominal_voltage in apps.yaml for an accurate value (this warning will not repeat)"
                            )
                    battery_capacity_kWh = battery_capacity_ah * battery_count * capacity_voltage / 1000.0
                    entity_id = f"sensor.{prefix}_solis_{inverter_sn_lower}_battery_capacity"
                    self.dashboard_item(
                        entity_id,
                        state=round(battery_capacity_kWh, 2),
                        attributes={
                            "friendly_name": f"Solis {inverter_name} Battery Capacity",
                            "unit_of_measurement": "kWh",
                            "device_class": "energy",
                            "state_class": "measurement",
                            "icon": "mdi:battery" if reliable else "mdi:battery-alert",
                            "reliable": reliable,
                            "voltage_source": "configured (solis_nominal_voltage)" if reliable else "estimated using an inferred pack voltage - set solis_nominal_voltage in apps.yaml for an accurate value",
                        },
                        app="solis"
                    )
                else:
                    self.log("Warn: Failed to convert battery capacity for {}: {}".format(inverter_sn, battery_capacity_register))  # Debug log

    @staticmethod
    def _energy_kwh(detail, field):
        """An inverterDetail energy field in kWh, converting from MWh when its <field>Str unit says so - None when absent, as-is when unparseable"""
        value = detail.get(field)
        try:
            value = float(value)
        except (ValueError, TypeError):
            return value
        if detail.get(field + "Str") == "MWh":
            value *= 1000.0
        return value

    def get_current_solis_mode_value(self, inverter_sn, unreadable=1 << SOLIS_BIT_SELF_USE):
        """Get the current solis mode value (CID 636).

        Self-Use is assumed until the register has been read. A read that is not a plain number in the register's
        range gives unreadable instead: a caller about to write a mode derived from the current one passes None,
        so it doesn't write one built on a junk value (issue #5190).

        Args:
            inverter_sn: Inverter serial number
            unreadable: Value to return when the register was read but could not be parsed

        Returns: The mode bits as an int, or unreadable
        """
        value = self.cached_values.get(inverter_sn, {}).get(SOLIS_CID_STORAGE_MODE)
        if value is None:
            return 1 << SOLIS_BIT_SELF_USE
        mode_value = parse_cid_int(value, minimum=0, maximum=SOLIS_STORAGE_MODE_MAX)
        if mode_value is None:
            # publish_entities() reads the mode several times a cycle, so warn once until it can be read again
            if inverter_sn not in self.storage_mode_unreadable_warned:
                self.storage_mode_unreadable_warned.add(inverter_sn)
                self.log(f"Warn: Failed to parse storage mode value for {inverter_sn}: {value} (this warning will not repeat until the mode can be read again)")
            return unreadable
        self.storage_mode_unreadable_warned.discard(inverter_sn)
        self.storage_mode_refused_warned.discard(inverter_sn)
        return mode_value

    # ==================== Control Methods ====================

    @writes
    async def set_storage_mode_if_needed(self, inverter_sn, mode):
        """Set storage mode (as text) if it differs from cached value"""
        try:
            # Convert mode name to value
            mode_enum = SOLIS_STORAGE_MODES.get(mode)
            if mode_enum is None:
                self.log(f"Error: Unknown storage mode '{mode}' for {inverter_sn}")
                return
            cached_mode = self.get_current_solis_mode_value(inverter_sn, unreadable=None)
            if cached_mode is None:
                # The other bits of the register are kept as read, so a mode can't be built from a junk read
                # This runs every cycle, so only the first refusal is a warning until the mode can be read again
                level = "Info" if inverter_sn in self.storage_mode_refused_warned else "Warn"
                self.storage_mode_refused_warned.add(inverter_sn)
                self.log(f"{level}: Solis API not setting storage mode {mode} on {inverter_sn}, the current storage mode can't be read")
                return
            # TOU V2 firmware dropped bit 1 from the mode table, so asking for it there only
            # produces a write that reads back without it (issues #4707, #4774)
            # Keep the Battery Reserve bit on so the Battery Reserve SOC - Predbat's reserve - is honoured as a discharge
            # floor. set_reserve_enable only decides whether Predbat changes that SOC; with it off the user manages the
            # reserve, but it is still their reserve and Predbat plans against it, so the inverter must enforce it too.
            mode_value = compute_solis_mode_value(mode_enum, cached_mode, drop_tou_bit=self.is_tou_v2_mode(inverter_sn), battery_reserve=True)

            # Claimed unconditionally so the claim is spent by whichever write happens this cycle,
            # rather than being held over and asserting again later in the same window
            assert_for_window = self.claim_window_mode_assertion(inverter_sn)

            if cached_mode != mode_value or assert_for_window:
                await self.set_storage_mode_value(inverter_sn, mode_value)

        except Exception as e:
            self.log(f"Warn: Solis API set storage mode if needed failed for {inverter_sn}: {e}")

    @writes
    async def set_storage_mode_value(self, inverter_sn, mode_value):
        """Set storage mode numerical value directly"""
        try:
            # Write storage mode CID
            success = await self.read_and_write_cid(inverter_sn, SOLIS_CID_STORAGE_MODE, mode_value, field_description=f"storage mode to {mode_value}")
            if not success:
                self.log(f"Warn: Solis API set storage mode encountered errors for {inverter_sn}")

        except Exception as e:
            self.log(f"Warn: Solis API set storage mode failed for {inverter_sn}: {e}")

    # ==================== Event Handlers ====================

    def _calculate_toggle_value(self, service, current_value):
        """Calculate new value based on service and current value"""
        if service == "turn_on":
            return "1"
        elif service == "turn_off":
            return "0"
        elif service == "toggle":
            return "0" if current_value == "1" else "1"
        else:
            return None

    # Event stubs: queue for the Solis component loop.
    #
    # These are invoked from the HA component's loop (ha.py -> trigger_callback),
    # not this component's. Doing the API work here would issue requests from a
    # foreign loop against a ClientSession bound to ours — aiohttp raises, the
    # handler swallows it, and the user is told a write succeeded that never
    # reached the inverter. Queue instead, and let run() do the work on the loop
    # that owns the session. Same approach as Ohme and Octopus.
    #
    # Slot times, SoCs, powers and enables are the exception: their handlers only
    # change the in-memory schedule, which run() writes to the inverter later, so
    # there is no API work to protect. They are applied here, because Predbat reads
    # the entity back for about 20s after writing it and the queue is only drained
    # once a minute - a queued slot time was reported as a failed write that then
    # went through. The schedule is shared with run() on the Solis loop, so every
    # change to it goes through set_slot_schedule_field() under schedule_lock.
    SLOT_SCHEDULE_FIELDS = {"select": ("start_time", "end_time"), "number": ("soc", "power"), "switch": ("enable",)}

    def is_slot_schedule_event(self, entity_id):
        """True if entity_id is a slot schedule control of an inverter whose schedule has been decoded."""
        domain, _, name = entity_id.partition(".")
        entity_prefix = f"{self.prefix}_solis_"
        if domain not in self.SLOT_SCHEDULE_FIELDS or not name.startswith(entity_prefix):
            return False
        inverter_sn, _, field = name[len(entity_prefix):].partition("_")
        # The first run() discovers the inverter before it decodes the schedule, and the decode replaces the schedule
        # wholesale - an event applied in between would be lost, so until then it waits in the queue
        inverter_sn = self.find_inverter_by_sn(inverter_sn)
        if inverter_sn is None or inverter_sn not in self.schedules_loaded:
            return False
        direction, _, rest = field.partition("_slot")
        slot, _, suffix = rest.partition("_")
        return direction in ("charge", "discharge") and slot.isdigit() and suffix in self.SLOT_SCHEDULE_FIELDS[domain]

    async def route_event(self, handler, entity_id, value):
        """Apply a slot schedule event now, queue anything else for the Solis loop."""
        if self.is_slot_schedule_event(entity_id):
            await handler(entity_id, value)
        else:
            self.queued_events.append((handler, entity_id, value))

    @writes
    async def select_event(self, entity_id, value):
        """Handle a select change from Home Assistant."""
        await self.route_event(self.select_event_handler, entity_id, value)

    @writes
    async def number_event(self, entity_id, value):
        """Handle a number change from Home Assistant."""
        self.show_soc_limit_now(entity_id, value)
        await self.route_event(self.number_event_handler, entity_id, value)

    def publish_soc_limit(self, inverter_sn, cid, name, friendly, icon):
        """Publish one battery SOC limit number from the cached register value.

        Args:
            inverter_sn: Inverter serial number
            cid: The limit's CID
            name: Entity field, e.g. "reserve_soc"
            friendly: Friendly name suffix
            icon: Entity icon
        """
        prefix = self.base.get_arg("prefix", "predbat")
        inverter_name = self.inverter_details.get(inverter_sn, {}).get("inverterName", inverter_sn)
        value = self.cached_values.get(inverter_sn, {}).get(cid, None)
        if value is not None and parse_cid_number(value, minimum=0, maximum=100) is None:
            # Not a percentage: publish it as unknown rather than pass the junk on (issue #5190)
            value = None
        self.dashboard_item(
            f"number.{prefix}_solis_{inverter_sn.lower()}_{name}",
            state=value,
            attributes={
                "friendly_name": f"Solis {inverter_name} {friendly}",
                "unit_of_measurement": "%",
                "min": 0,
                "max": 100,
                "step": 1,
                "device_class": "battery",
                "icon": icon,
            },
            app="solis",
        )

    def show_soc_limit_now(self, entity_id, value):
        """Show a battery SOC limit change in the cache and its entity at once; the write waits in the queue.

        Predbat checks what it wrote within write_and_poll_sleep, but an event other than a slot schedule one
        is only handled at the top of the next run(), up to a minute later - so without this the reserve it
        just set reads back unchanged and the write is reported as failed. The queued handler still does the
        write, and its read-back puts what the inverter actually reports back in the cache.

        Args:
            entity_id: The number entity changed
            value: The requested value
        """
        prefix = self.base.get_arg("prefix", "predbat")
        entity_prefix = f"number.{prefix}_solis_"
        if not entity_id.startswith(entity_prefix):
            return
        inverter_sn, _, field = entity_id[len(entity_prefix):].partition("_")
        limit = next((limit for limit in SOLIS_SOC_LIMITS if limit[1] == field), None)
        inverter_sn = self.find_inverter_by_sn(inverter_sn)
        if limit is None or inverter_sn is None:
            return
        try:
            value_str = str(int(value))
        except (TypeError, ValueError):
            return
        cid, name, friendly, icon = limit
        self.cached_values.setdefault(inverter_sn, {})[cid] = value_str
        self.publish_soc_limit(inverter_sn, cid, name, friendly, icon)

    def warn_reserve_bound_to_over_discharge_soc(self):
        """Warn when the reserve is still bound to the over-discharge SOC, as automatic_config() used to bind it.

        The reserve is now the Battery Reserve SOC. A manual setup copied from the old binding would have Predbat
        raise the over-discharge SOC - a safety floor it otherwise never writes - to hold the battery.
        """
        reserve = self.base.get_arg("reserve", None, indirect=False)
        for entity_id in reserve if isinstance(reserve, list) else [reserve]:
            if isinstance(entity_id, str) and entity_id.endswith("_over_discharge_soc"):
                self.log(f"Warn: Solis API: reserve is set to {entity_id} in apps.yaml - point it at the Battery Reserve SOC (the matching _reserve_soc number) instead, or Predbat will raise the over-discharge SOC to hold the battery")

    @writes
    async def switch_event(self, entity_id, service):
        """Handle a switch service call from Home Assistant."""
        await self.route_event(self.switch_event_handler, entity_id, service)

    def set_slot_schedule_field(self, inverter_sn, slot_num, field, value):
        """Set one field of a slot in the in-memory schedule, under the lock run() copies and restores it under."""
        with self.schedule_lock:
            slot_data = self.charge_discharge_time_windows.setdefault(inverter_sn, {}).setdefault(slot_num, {})
            slot_data[field] = value
            # Predbat's own value now, no longer a placeholder for a register that could not be read
            slot_data.get("unread", set()).discard(field)

    def refuse_pv_only_event(self, inverter_sn, entity_id):
        """True, after logging it, when an entity event targets an inverter that reports no battery - its control registers are never read or written (issue #5279)"""
        if self.is_battery_inverter(inverter_sn):
            return False
        self.log(f"Warn: Solis API: Inverter {inverter_sn} reports no battery attached, ignoring {entity_id}")
        return True

    @writes
    async def select_event_handler(self, entity_id, value):
        """Handle select entity changes"""
        try:
            # Parse entity_id: select.{prefix}_solis_{sn}_{field}
            # Example: select.predbat_solis_123456_charge_slot1_start_time
            prefix = self.base.get_arg("prefix", "predbat")
            entity_prefix = f"select.{prefix}_solis_"

            if not entity_id.startswith(entity_prefix):
                return

            remainder = entity_id[len(entity_prefix):]
            parts = remainder.split("_")

            if len(parts) < 2:
                return

            inverter_sn = parts[0]
            field = "_".join(parts[1:])

            # Validate inverter exists (case-insensitive: HA normalises entity IDs to lowercase,
            # so SNs containing uppercase hex digits A-F would never match otherwise)
            inverter_sn = self.find_inverter_by_sn(inverter_sn)
            if inverter_sn is None:
                self.log(f"Warn: Solis API: Unknown inverter {parts[0]} in select_event")
                return
            if self.refuse_pv_only_event(inverter_sn, entity_id):
                return

            # Handle storage mode
            if field == "storage_mode":
                # Change mode, does a write and updates cache
                await self.set_storage_mode_if_needed(inverter_sn, value)
                # Re-publish entities
                await self.publish_entities()
                return

            # Handle charge slot times
            if field.startswith("charge_slot") and ("start_time" in field or "end_time" in field):
                # Extract slot number
                slot_match = field.replace("charge_slot", "").split("_")[0]
                try:
                    slot_num = int(slot_match)
                except (ValueError, IndexError):
                    self.log(f"Warn: Solis API: Cannot parse slot number from {field}")
                    return

                if slot_num < 1 or slot_num > 6:
                    return

                # Strip :SS from HH:MM:SS
                new_hhmm = value[:5] if len(value) >= 5 else value

                # Update charge_discharge_time_windows cache
                if "start_time" in field:
                    self.set_slot_schedule_field(inverter_sn, slot_num, "charge_start_time", new_hhmm)
                elif "end_time" in field:
                    self.set_slot_schedule_field(inverter_sn, slot_num, "charge_end_time", new_hhmm)

                # Write will happen in the main loop

                self.publish_slot_entities(inverter_sn)
                return

            # Handle discharge slot times
            if field.startswith("discharge_slot") and ("start_time" in field or "end_time" in field):
                # Extract slot number
                slot_match = field.replace("discharge_slot", "").split("_")[0]
                try:
                    slot_num = int(slot_match)
                except (ValueError, IndexError):
                    self.log(f"Warn: Solis API: Cannot parse slot number from {field}")
                    return

                if slot_num < 1 or slot_num > 6:
                    return

                # Strip :SS from HH:MM:SS
                new_hhmm = value[:5] if len(value) >= 5 else value

                # Update charge_discharge_time_windows cache
                if "start_time" in field:
                    self.set_slot_schedule_field(inverter_sn, slot_num, "discharge_start_time", new_hhmm)
                elif "end_time" in field:
                    self.set_slot_schedule_field(inverter_sn, slot_num, "discharge_end_time", new_hhmm)

                # Write will happen in the main loop

                self.publish_slot_entities(inverter_sn)
                return

        except Exception as e:
            self.log(f"Error: Solis API select_event failed for {entity_id}: {e}")

    @writes
    async def number_event_handler(self, entity_id, value):
        """Handle number entity changes"""
        try:
            # Parse entity_id: number.{prefix}_solis_{sn}_{field}
            # Example: number.predbat_solis_123456_charge_slot1_soc
            prefix = self.base.get_arg("prefix", "predbat")
            entity_prefix = f"number.{prefix}_solis_"

            if not entity_id.startswith(entity_prefix):
                return

            remainder = entity_id[len(entity_prefix):]
            parts = remainder.split("_")

            if len(parts) < 2:
                return

            inverter_sn = parts[0]
            field = "_".join(parts[1:])

            # Validate inverter exists (case-insensitive: HA normalises entity IDs to lowercase,
            # so SNs containing uppercase hex digits A-F would never match otherwise)
            inverter_sn = self.find_inverter_by_sn(inverter_sn)
            if inverter_sn is None:
                self.log(f"Warn: Solis API: Unknown inverter {parts[0]} in number_event")
                return
            if self.refuse_pv_only_event(inverter_sn, entity_id):
                return

            # Convert value to string for API
            value_str = str(int(value))

            # Handle charge slot SOC
            if field.startswith("charge_slot") and field.endswith("_soc"):
                # Extract slot number
                slot_match = field.replace("charge_slot", "").replace("_soc", "")
                try:
                    slot_num = int(slot_match)
                except (ValueError, IndexError):
                    self.log(f"Warn: Solis API: Cannot parse slot number from {field}")
                    return

                if slot_num < 1 or slot_num > 6:
                    return

                # Update charge_discharge_time_windows cache
                self.set_slot_schedule_field(inverter_sn, slot_num, "charge_soc", float(value_str))

                # Write will happen in the main loop

                self.publish_slot_entities(inverter_sn)
                return

            # Handle charge slot power (user provides watts, convert to amps)
            if field.startswith("charge_slot") and field.endswith("_power"):
                # Extract slot number
                slot_match = field.replace("charge_slot", "").replace("_power", "")
                try:
                    slot_num = int(slot_match)
                except (ValueError, IndexError):
                    self.log(f"Warn: Solis API: Cannot parse slot number from {field}")
                    return

                if slot_num < 1 or slot_num > 6:
                    return

                # Convert watts to amps for inverter
                amps = int(value / self.get_nominal_voltage(inverter_sn))

                # Update charge_discharge_time_windows cache
                self.set_slot_schedule_field(inverter_sn, slot_num, "charge_current", float(amps))

                # Write will happen in the main loop

                self.publish_slot_entities(inverter_sn)
                return

            # Handle discharge slot SOC
            if field.startswith("discharge_slot") and field.endswith("_soc"):
                # Extract slot number
                slot_match = field.replace("discharge_slot", "").replace("_soc", "")
                try:
                    slot_num = int(slot_match)
                except (ValueError, IndexError):
                    self.log(f"Warn: Solis API: Cannot parse slot number from {field}")
                    return

                if slot_num < 1 or slot_num > 6:
                    return

                # Update charge_discharge_time_windows cache
                self.set_slot_schedule_field(inverter_sn, slot_num, "discharge_soc", float(value_str))

                # Write will happen in the main loop

                self.publish_slot_entities(inverter_sn)
                return

            # Handle discharge slot power (user provides watts, convert to amps)
            if field.startswith("discharge_slot") and field.endswith("_power"):
                # Extract slot number
                slot_match = field.replace("discharge_slot", "").replace("_power", "")
                try:
                    slot_num = int(slot_match)
                except (ValueError, IndexError):
                    self.log(f"Warn: Solis API: Cannot parse slot number from {field}")
                    return

                if slot_num < 1 or slot_num > 6:
                    return

                # Convert watts to amps for inverter
                amps = round(float(value) / self.get_nominal_voltage(inverter_sn), 1)

                # Update charge_discharge_time_windows cache
                self.set_slot_schedule_field(inverter_sn, slot_num, "discharge_current", amps)

                # Write will happen in the main loop

                self.publish_slot_entities(inverter_sn)
                return

            # Handle battery SOC limits
            cid_map = {name: cid for cid, name, _, _ in SOLIS_SOC_LIMITS}
            if field in cid_map:
                cid = cid_map[field]

                # Write to inverter
                await self.read_and_write_cid(inverter_sn, cid, value_str, field_description=f"{field} to {value_str}%")

                # Re-publish entities
                await self.publish_entities()
                return

            # Handle battery max power (user provides watts, convert to amps)
            if field in ["max_charge_power", "max_discharge_power"]:
                cid_map = {
                    "max_charge_power": SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT,
                    "max_discharge_power": SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT,
                }
                cid = cid_map[field]

                # Convert watts to amps for inverter
                amps = round(float(value) / self.get_nominal_voltage(inverter_sn), 1)

                # Write to inverter
                await self.read_and_write_cid(inverter_sn, cid, amps, field_description=f"{field} to {value_str}W ({amps}A)")

                # Re-calculate max currents after change
                self._calculate_max_currents(inverter_sn)

                # Re-publish entities
                await self.publish_entities()
                return

            # Handle power controls
            if field in ["power_limit", "max_output_power", "max_export_power"]:
                cid_map = {
                    "power_limit": SOLIS_CID_POWER_LIMIT,
                    "max_output_power": SOLIS_CID_MAX_OUTPUT_POWER,
                    "max_export_power": SOLIS_CID_MAX_EXPORT_POWER,
                }
                cid = cid_map[field]

                if cid == SOLIS_CID_MAX_EXPORT_POWER:
                    try:
                        value_str = str(int(value) // 100)  # Convert watts to 100w units for inverter
                    except (ValueError, TypeError):
                        self.log(f"Warn: Solis API: Invalid value for max export power: {value}")
                        return

                # Write to inverter
                await self.read_and_write_cid(inverter_sn, cid, value_str, field_description=f"{field} to {value_str}")

                # Re-publish entities
                await self.publish_entities()
                return

        except Exception as e:
            self.log(f"Error: Solis API number_event failed for {entity_id}: {e}")

    @writes
    async def switch_event_handler(self, entity_id, service):
        """Handle switch entity changes"""
        try:
            # Parse entity_id: switch.{prefix}_solis_{sn}_{field}
            # Example: switch.predbat_solis_123456_charge_slot1_enable
            prefix = self.base.get_arg("prefix", "predbat")
            entity_prefix = f"switch.{prefix}_solis_"

            if not entity_id.startswith(entity_prefix):
                return

            remainder = entity_id[len(entity_prefix):]
            parts = remainder.split("_")

            if len(parts) < 2:
                return

            inverter_sn = parts[0]
            field = "_".join(parts[1:])

            # Validate inverter exists (case-insensitive: HA normalises entity IDs to lowercase,
            # so SNs containing uppercase hex digits A-F would never match otherwise)
            inverter_sn = self.find_inverter_by_sn(inverter_sn)
            if inverter_sn is None:
                self.log(f"Warn: Solis API: Unknown inverter {parts[0]} in switch_event")
                return
            if self.refuse_pv_only_event(inverter_sn, entity_id):
                return

            # Handle charge slot enables
            if field.startswith("charge_slot") and field.endswith("_enable"):
                # Extract slot number
                slot_match = field.replace("charge_slot", "").replace("_enable", "")
                try:
                    slot_num = int(slot_match)
                except (ValueError, IndexError):
                    self.log(f"Warn: Solis API: Cannot parse slot number from {field}")
                    return

                if slot_num < 1 or slot_num > 6:
                    self.log(f"Warn: Solis API: Slot number {slot_num} out of range in {field}")
                    return

                # Get enable CID for this slot
                enable_cid = SOLIS_CID_CHARGE_ENABLE_BASE + (slot_num - 1)

                # Determine value from service
                current_value = self.cached_values.get(inverter_sn, {}).get(enable_cid, "0")
                value = self._calculate_toggle_value(service, current_value)
                if value is None:
                    self.log(f"Warn: Solis API: Unknown service '{service}' for {entity_id}")
                    return

                # Update charge_discharge_time_windows cache
                self.set_slot_schedule_field(inverter_sn, slot_num, "charge_enable", int(value))

                # Write will happen in the main loop

                self.publish_slot_entities(inverter_sn)
                return

            # Handle discharge slot enables
            if field.startswith("discharge_slot") and field.endswith("_enable"):
                # Extract slot number
                slot_match = field.replace("discharge_slot", "").replace("_enable", "")
                try:
                    slot_num = int(slot_match)
                except (ValueError, IndexError):
                    self.log(f"Warn: Solis API: Cannot parse slot number from {field}")
                    return

                if slot_num < 1 or slot_num > 6:
                    self.log("Warn: Solis API: Slot number out of range in switch_event")
                    return

                # Get enable CID for this slot
                enable_cid = SOLIS_CID_DISCHARGE_ENABLE_BASE + (slot_num - 1)

                # Determine value from service
                current_value = self.cached_values.get(inverter_sn, {}).get(enable_cid, "0")
                value = self._calculate_toggle_value(service, current_value)
                if value is None:
                    self.log(f"Warn: Solis API: Unknown service '{service}' for {entity_id}")
                    return

                # Update charge_discharge_time_windows cache
                self.set_slot_schedule_field(inverter_sn, slot_num, "discharge_enable", int(value))

                # Write will happen in the main loop not here

                self.publish_slot_entities(inverter_sn)
                return

            # Handle battery reserve switch
            if field == "battery_reserve":
                # Get current storage mode
                if inverter_sn not in self.cached_values:
                    self.cached_values[inverter_sn] = {}

                current_mode = self.get_current_solis_mode_value(inverter_sn, unreadable=None)
                if current_mode is None:
                    self.log(f"Warn: Solis API: not changing {field} on {inverter_sn}, the current storage mode can't be read")
                    return

                # Calculate new value
                if service == "turn_on":
                    new_mode = current_mode | (1 << SOLIS_BIT_BACKUP_MODE)
                elif service == "turn_off":
                    new_mode = current_mode & ~(1 << SOLIS_BIT_BACKUP_MODE)
                elif service == "toggle":
                    new_mode = current_mode ^ (1 << SOLIS_BIT_BACKUP_MODE)
                else:
                    self.log(f"Warn: Solis API: Unknown service '{service}' for switch")
                    return

                # Write to inverter
                await self.read_and_write_cid(inverter_sn, SOLIS_CID_STORAGE_MODE, str(new_mode), field_description=f"battery reserve to {service} (mode: {current_mode} -> {new_mode})")

                # Re-publish entities
                await self.publish_entities()
                return

            # Handle allow grid charging switch
            if field == "allow_grid_charging":
                # Get current storage mode
                if inverter_sn not in self.cached_values:
                    self.cached_values[inverter_sn] = {}

                current_mode = self.get_current_solis_mode_value(inverter_sn, unreadable=None)
                if current_mode is None:
                    self.log(f"Warn: Solis API: not changing {field} on {inverter_sn}, the current storage mode can't be read")
                    return

                # Calculate new value
                if service == "turn_on":
                    new_mode = current_mode | (1 << SOLIS_BIT_GRID_CHARGING)
                elif service == "turn_off":
                    new_mode = current_mode & ~(1 << SOLIS_BIT_GRID_CHARGING)
                elif service == "toggle":
                    new_mode = current_mode ^ (1 << SOLIS_BIT_GRID_CHARGING)
                else:
                    self.log(f"Warn: Solis API: Unknown service '{service}' for switch")
                    return

                # Write to inverter
                await self.read_and_write_cid(inverter_sn, SOLIS_CID_STORAGE_MODE, str(new_mode), field_description=f"allow grid charging to {service} (mode: {current_mode} -> {new_mode})")

                # Re-publish entities
                await self.publish_entities()
                return

            # Handle time of use switch
            if field == "time_of_use":
                # Get current storage mode
                if inverter_sn not in self.cached_values:
                    self.cached_values[inverter_sn] = {}

                current_mode = self.get_current_solis_mode_value(inverter_sn, unreadable=None)
                if current_mode is None:
                    self.log(f"Warn: Solis API: not changing {field} on {inverter_sn}, the current storage mode can't be read")
                    return

                # Calculate new value
                if service == "turn_on":
                    new_mode = current_mode | (1 << SOLIS_BIT_TOU_MODE)
                elif service == "turn_off":
                    new_mode = current_mode & ~(1 << SOLIS_BIT_TOU_MODE)
                elif service == "toggle":
                    new_mode = current_mode ^ (1 << SOLIS_BIT_TOU_MODE)
                else:
                    self.log(f"Warn: Solis API: Unknown service '{service}' for switch")
                    return

                # Write to inverter
                await self.read_and_write_cid(inverter_sn, SOLIS_CID_STORAGE_MODE, str(new_mode), field_description=f"time of use to {service} (mode: {current_mode} -> {new_mode})")

                # Re-publish entities
                await self.publish_entities()
                return

            # Handle allow export switch (inverted logic)
            if field == "allow_export":
                # Get current value
                if inverter_sn not in self.cached_values:
                    self.cached_values[inverter_sn] = {}

                current_value = self.cached_values[inverter_sn].get(SOLIS_CID_ALLOW_EXPORT, SOLIS_ALLOW_EXPORT_OFF)

                # Calculate new value (inverted logic)
                if service == "turn_on":
                    new_value = SOLIS_ALLOW_EXPORT_ON  # "0" = allow export
                elif service == "turn_off":
                    new_value = SOLIS_ALLOW_EXPORT_OFF  # "1" = block export
                elif service == "toggle":
                    new_value = SOLIS_ALLOW_EXPORT_OFF if current_value == SOLIS_ALLOW_EXPORT_ON else SOLIS_ALLOW_EXPORT_ON
                else:
                    self.log(f"Warn: Solis API: Unknown service '{service}' for switch")
                    return

                # Write to inverter
                await self.read_and_write_cid(inverter_sn, SOLIS_CID_ALLOW_EXPORT, new_value, field_description=f"allow export to {service} (value: {current_value} -> {new_value})")

                # Re-publish entities
                await self.publish_entities()
                return

        except Exception as e:
            self.log(f"Error: Solis API switch_event failed for {entity_id}: {e}")

    async def fetch_inverter_details(self, sn):
        try:
            detail = await self.get_inverter_detail(sn)
            self.inverter_details[sn] = detail
            self.note_battery_state(sn)

            # Extract parallel battery count (format: "2.0" means 3 batteries total)
            parallel_battery = detail.get("parallelBattery", "0")
            try:
                self.parallel_battery_count[sn] = int(float(parallel_battery)) + 1
            except (ValueError, TypeError):
                self.parallel_battery_count[sn] = 1

            # Model, rating, firmware and pack count, logged when they change - the inputs to every
            # limit this component derives, and otherwise missing from a user's log
            summary = self.describe_inverter_detail(sn, detail)
            if self.detail_summary_logged.get(sn) != summary:
                self.detail_summary_logged[sn] = summary
                self.log(summary)
            return True

        except Exception as e:
            self.log(f"Warn: Solis API failed to load details for {sn}: {e}")
            return False

    def active_window_key(self, inverter_sn):
        """Identify the charge or discharge window Predbat has configured for right now.

        Read from charge_discharge_time_windows, which is what Predbat asked for, rather than from
        the register cache - the point of asking is to find out whether the inverter still agrees.

        The identity carries the slot and its times, so a window rewritten while it is running -
        which Predbat does whenever the plan moves - is a different window from the one before it.

        Args:
            inverter_sn: Inverter serial number

        Returns: A key identifying the window in force, or None when there is not one
        """
        # Local time, to match the windows Predbat writes (as the V1 control path does)
        current_time = self.now_utc_exact.strftime("%H:%M")
        for slot, slot_data in self.charge_discharge_time_windows.get(inverter_sn, {}).items():
            if not slot_data:
                continue
            charge_start = slot_data.get("charge_start_time", "00:00")
            charge_end = slot_data.get("charge_end_time", "00:00")
            if slot_data.get("charge_enable", 0) and time_in_window(current_time, charge_start, charge_end):
                return (slot, "charge", charge_start, charge_end)
            discharge_start = slot_data.get("discharge_start_time", "00:00")
            discharge_end = slot_data.get("discharge_end_time", "00:00")
            if slot_data.get("discharge_enable", 0) and time_in_window(current_time, discharge_start, discharge_end):
                return (slot, "discharge", discharge_start, discharge_end)
        return None

    def is_inside_active_window(self, inverter_sn):
        """True when local time falls inside a charge or discharge window Predbat has configured.

        Args:
            inverter_sn: Inverter serial number

        Returns: True when a configured window is in force right now
        """
        return self.active_window_key(inverter_sn) is not None

    def claim_window_mode_assertion(self, inverter_sn):
        """True once for each window that comes into force, so the storage mode is re-asserted there.

        The V1 control path picks its mode from the clock, so the value changes as a window opens
        and CID 636 is written at the boundary as a matter of course. The V2 path picks from
        slot1_active - whether slot 1 has a window configured at all - so the mode is written when
        the slot is programmed and nothing happens when the window actually starts. On the night in
        issue #4774 the last CID 636 write was 22 minutes before the window opened.

        Args:
            inverter_sn: Inverter serial number

        Returns: True when this window has not been asserted for yet
        """
        window = self.active_window_key(inverter_sn)
        if window is None:
            # Outside a window, so the next one to start is a fresh claim even if its times repeat
            self.mode_asserted_for.pop(inverter_sn, None)
            return False
        if self.mode_asserted_for.get(inverter_sn) == window:
            return False
        self.mode_asserted_for[inverter_sn] = window
        return True

    def is_tou_v2_mode(self, sn):
        """
        Check if Time of Use V2 mode is enabled for the given inverter serial number.
        Returns "1" if enabled, "0" otherwise.
        """
        result = self.cached_values.get(sn, {}).get(SOLIS_CID_TOU_V2_MODE, "0")
        try:
            result = int(result)
        except (ValueError, TypeError):
            result = 0
        if result == 43605:
            return True
        else:
            return False

    # ==================== Component Lifecycle ====================

    @writes
    async def startup_reset_registers(self, device_sn):
        """
        Reset the startup registers for the given device serial number.
        """
        value = await self.read_cid(device_sn, SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC)
        try:
            value = float(value)
        except (ValueError, TypeError):
            value = 0
        # If the value is above 20, reset it to 20 default
        if value > 20:
            await self.read_and_write_cid(device_sn, SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC, "20", field_description="Set over discharge soc to 20 default")

    def filter_inverter_sn(self, configured_inverter_sn, all_inverters):
        """
        Filter by configured inverter_sn if specified, otherwise use all.
        """
        if configured_inverter_sn:
            # inverter_sn was configured, filter to only those (case-insensitive: user may
            # type lowercase SNs in apps.yaml while the API returns uppercase hex digits)
            configured_lower = {sn.lower() for sn in configured_inverter_sn}
            filtered = [inv for inv in all_inverters if inv.get("sn") and inv.get("sn").lower() in configured_lower]
            # Warn about any configured SNs that were not found in the account
            found_lower = {inv.get("sn").lower() for inv in filtered if inv.get("sn")}
            for sn in configured_inverter_sn:
                if sn.lower() not in found_lower:
                    self.log(f"Warn: Solis API: Configured inverter SN '{sn}' not found in account")
            self.log(f"Solis API: Filtered to {len(filtered)} of {len(all_inverters)} inverter(s) based on config")
            inverter_sn = [inv.get("sn") for inv in filtered if inv.get("sn")]
        else:
            # No filter configured, use all discovered inverters
            inverter_sn = [inv.get("sn") for inv in all_inverters if inv.get("sn")]
            self.log(f"Solis API: Using all {len(inverter_sn)} discovered inverter(s)")
        return inverter_sn

    def schedule_control_lock(self):
        """Serialise schedule control and the explicit read-only handover on our event loop."""
        if not hasattr(self, "_schedule_control_lock"):
            self._schedule_control_lock = asyncio.Lock()
        return self._schedule_control_lock

    @writes
    def request_read_only_reset(self, timeout=SOLIS_READ_ONLY_RESET_STEP_SECONDS, max_timeout=None):
        """Wait for verified schedule cleanup on the component loop during an explicit Demo reset.

        The executor runs on another thread. A local entity acknowledgement is not a
        hardware acknowledgement, so it must wait for this operation before releasing control.
        timeout bounds the wait between completed steps rather than the whole cleanup, whose
        length grows with the number of enabled slots; max_timeout caps the total.
        Nothing is queued for a later retry after a timeout or failure.
        """
        loop = self.control_event_loop
        try:
            caller_loop = asyncio.get_running_loop()
        except RuntimeError:
            caller_loop = None
        if loop is None or not loop.is_running() or caller_loop is loop or not self.control_enable:
            self.read_only_reset_error = "Solis schedule cleanup could not reach the control component"
            return False
        if max_timeout is None:
            max_timeout = SOLIS_READ_ONLY_RESET_MAX_SECONDS * max(1, len(self.inverter_sn))
        started = time.monotonic()
        self.read_only_reset_progress = started
        future = asyncio.run_coroutine_threadsafe(self.perform_read_only_reset(), loop)
        try:
            while True:
                remaining = min(self.read_only_reset_progress + timeout, started + max_timeout) - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("no confirmed progress")
                try:
                    return future.result(timeout=remaining)
                except TimeoutError:
                    continue  # Re-check: the cleanup may have completed a step meanwhile, extending the deadline
        except Exception as exc:
            future.cancel()
            self.read_only_reset_error = "Solis schedule cleanup was not confirmed: {}".format(type(exc).__name__)
            self.log("Warn: " + self.read_only_reset_error)
            return False

    def read_only_reset_authorised(self):
        """Allow only the explicit transition reset, never a normal read-only cycle."""
        return self.control_enable and getattr(self.base, "inverter_needs_reset_force", "") == "set_read_only" and self.get_state_wrapper(f"switch.{self.prefix}_set_read_only", default="off") == "on"

    @writes
    async def perform_read_only_reset(self):
        """Stop and verify schedules once, leaving a visible error if cleanup fails."""
        try:
            # Bounded by request_read_only_reset(), which cancels this when a step stalls
            await self.clear_read_only_schedules()
            self.read_only_reset_error = ""
            self.log("Solis API: Read-only handover confirmed from inverter schedule readbacks")
            return True
        except asyncio.CancelledError:
            self.read_only_reset_error = "Solis schedule cleanup was cancelled before confirmation"
            raise
        except Exception as exc:
            self.read_only_reset_error = "Solis schedule cleanup was not confirmed: {}".format(exc)
            self.log("Warn: " + self.read_only_reset_error)
            return False

    @writes
    async def clear_read_only_schedules(self):
        """Disable timed charge/export using fresh registers, preserving battery protection limits."""
        async with self.schedule_control_lock():
            # A folded parallel slave's schedule is not Predbat's, so the handover leaves it alone too
            devices = [sn for sn in self.inverters_masters_last() if self.is_battery_inverter(sn) and not self.is_folded_parallel_slave(sn)]
            if not devices:
                raise SolisAPIError("No battery inverter available for schedule cleanup")
            for sn in devices:
                self.require_read_only_reset()
                tou, _info = await self.read_cid(sn, SOLIS_CID_TOU_V2_MODE)
                mode, _info = await self.read_cid(sn, SOLIS_CID_STORAGE_MODE)
                if not re.fullmatch(r"[0-9]+", str(tou)) or not re.fullmatch(r"[0-9]+", str(mode)):
                    raise SolisAPIError("Invalid storage/TOU mode during schedule cleanup")
                if int(tou) == 43605:
                    cids = list(range(SOLIS_CID_CHARGE_ENABLE_BASE, SOLIS_CID_DISCHARGE_ENABLE_BASE + 6))
                    values, _infos = await self.read_batch(sn, cids)
                    if any(str(values.get(cid)) not in ("0", "1") for cid in cids):
                        raise SolisAPIError("Incomplete slot-enable readback during schedule cleanup")
                    for cid in cids:
                        if str(values[cid]) == "1":
                            await self.write_read_only_reset_cid(sn, cid, "0")
                    # Verify the complete set again; missing data must not count as disabled.
                    self.require_read_only_reset()
                    values, _infos = await self.read_batch(sn, cids)
                    if any(str(values.get(cid)) != "0" for cid in cids):
                        raise SolisAPIError("Timed charge/export remains enabled after cleanup")
                    self.cached_values.setdefault(sn, {}).update(values)
                    await self.decode_time_windows_v2(sn)
                else:
                    raw, _info = await self.read_cid(sn, SOLIS_CID_CHARGE_DISCHARGE_SETTINGS)
                    fields = len(str(raw).split(","))
                    if fields not in (12, 18):
                        raise SolisAPIError("Unknown V1 schedule format during cleanup")
                    slot = ["0", "0", "00:00-00:00", "00:00-00:00"] if fields == 12 else ["0", "0", "00:00", "00:00", "00:00", "00:00"]
                    await self.write_read_only_reset_cid(sn, SOLIS_CID_CHARGE_DISCHARGE_SETTINGS, ",".join(slot * 3))
                    await self.decode_time_windows(sn)
                # Restore autonomous self-use, preserving reserve, grid-charge permission and
                # every protection bit. Do not carry a feed-in or legacy timed mode into Demo.
                idle_mode = (int(mode) | (1 << SOLIS_BIT_SELF_USE)) & ~((1 << SOLIS_BIT_TOU_MODE) | (1 << SOLIS_BIT_FEED_IN_PRIORITY))
                if idle_mode != int(mode):
                    await self.write_read_only_reset_cid(sn, SOLIS_CID_STORAGE_MODE, str(idle_mode))
            await self.publish_entities()

    def require_read_only_reset(self):
        """Abort further cleanup requests if the user has changed control mode, else record progress."""
        if not self.read_only_reset_authorised():
            raise SolisAPIError("Read-only reset is no longer authorised")
        # Each call follows a completed step (lock acquired, device read, verified write), which
        # extends the executor's wait; see request_read_only_reset().
        self.read_only_reset_progress = time.monotonic()

    @writes
    async def write_read_only_reset_cid(self, sn, cid, value):
        """Send only a cleanup write and require its physical register readback."""
        self.require_read_only_reset()
        if not await self.read_and_write_cid(sn, cid, value, field_description="read-only schedule cleanup"):
            raise SolisAPIError("Schedule cleanup rejected for CID {}".format(cid))

    async def run(self, seconds, first):
        """Serialise polling/control with the explicit stop-and-confirm handover."""
        self.control_event_loop = asyncio.get_running_loop()
        async with self.schedule_control_lock():
            return await self.run_cycle(seconds, first)

    async def run_cycle(self, seconds, first):
        """Poll and reconcile on the component loop while holding the schedule lock."""
        poll_success = True

        # One-time startup configuration
        if first:
            # Create aiohttp session. Reused across startup attempts: the component backs off and
            # re-runs this whole block on every failed start, and a fresh session each time would
            # leak the previous one - which a spent API allowance makes a routine occurrence.
            if self.session is None:
                timeout = aiohttp.ClientTimeout(total=SOLIS_REQUEST_TIMEOUT)
                self.session = self.http_session(timeout=timeout)

            # Discover inverters - always scan, filter by inverter_sn if specified
            try:
                self.log("Solis API: Discovering inverters...")
                all_inverters = await self.get_inverter_list()

                if all_inverters:
                    self.inverter_sn = self.filter_inverter_sn(self.configured_inverter_sn, all_inverters)
                    if not self.inverter_sn:
                        self.log("Warn: Solis API: No inverters found after filtering")
                else:
                    self.log("Warn: Solis API: No inverters discovered")

            except Exception as e:
                self.log(f"Error: Solis API: Inverter discovery failed: {e}")
                poll_success = False

            # Get inverter details for all inverters
            for sn in self.inverter_sn:
                # An inverter whose datalogger is in its cooldown is left to the first startup attempt after the
                # cooldown expires: early backoff re-runs this block every 2-8 minutes, well inside the cooldown,
                # and every request sent here would be refused yet still count against the 200 a day (issue #5177).
                # Failing the poll keeps the component in startup, so that later attempt does come.
                if self.datalogger_offline(sn):
                    poll_success = False
                    continue
                if not await self.fetch_inverter_details(sn):
                    # Without this attempt's detail there is no telling whether it has a battery, and
                    # is_battery_inverter() assumes one when unsure - so its register reads would go to
                    # a string inverter that refuses them (issue #5279). Its TOU mode and startup reset
                    # wait for the next attempt, which failing the poll brings round.
                    poll_success = False
                    continue
                if not self.datalogger_offline(sn) and not self.is_battery_inverter(sn):
                    # Everything Predbat uses from a PV-only inverter is in inverterDetail. A string inverter has
                    # none of the storage registers, so reading them is refused and still counts against the
                    # daily allowance (issue #5279). automatic_config() logs its own version of this, but only
                    # when auto-config is on.
                    self.log(f"Solis API: Inverter {sn} reports no battery attached, so Predbat will read its PV data only and will not read or write its control registers")
                    continue
                if not self.datalogger_offline(sn):
                    await self.poll_tou_v2_mode(sn)  # Get TOU V2 mode status, from the last read or read now
                if self.datalogger_offline(sn):
                    # Refused on this attempt, so its TOU mode and startup reset wait for the next one
                    poll_success = False
                    continue
                if self.is_tou_v2_mode(sn):
                    self.log(f"Solis API: Inverter {sn} is in Time of Use V2 mode")
                else:
                    self.log(f"Solis API: Inverter {sn} is in standard Time of Use mode")
                # A folded parallel slave is never written to, its master stands for the group (see folded_parallel_slaves())
                if self.control_enable and self.get_state_wrapper(f"switch.{self.prefix}_set_read_only", default="off") != "on" and not self.is_folded_parallel_slave(sn):
                    # Best effort: it only lowers one setting. Left to raise, a datalogger that refuses the
                    # read (B0600, B0115) aborted every startup attempt, so the inverter was never
                    # configured at all (issue #5177).
                    try:
                        await self.startup_reset_registers(sn)  # Reset registers on startup to ensure we have write access and correct initial state
                    except Exception as e:
                        self.log(f"Warn: Solis API: Startup register reset failed for inverter {sn}, continuing without it: {e}")

            # Keep the fleet for next time, or fall back to it when discovery could not run at all
            if self.inverter_sn:
                await self.save_discovery_cache()
            else:
                await self.restore_discovery_cache()

            if not self.inverter_sn:
                self.log("Error: Solis API: No inverters to manage after discovery")
                return False  # Stop further processing if no inverters

            self.warn_reserve_bound_to_over_discharge_soc()

        # Process events queued by the entity callbacks, on this loop. Drained after the
        # startup block: the handlers need the ClientSession and the discovered inverter
        # list, which only exist once the first cycle has completed. On a failed startup
        # (the return above) the queue is left intact and drained on the next attempt.
        while self.queued_events:
            handler, *args = self.queued_events.pop(0)
            try:
                await handler(*args)
            except Exception as e:
                self.log("Warn: Solis API: Event handler error: {}".format(e))

        # Frequent polling (every minute)
        if first or (seconds % 60 == 0):
            for sn in self.inverter_sn:
                if self.datalogger_offline(sn):
                    # Its datalogger is offline; the cooldown expiring is what re-probes it
                    poll_success = False
                    continue
                success = await self.fetch_inverter_details(sn)  # Get inverter details for all inverters
                if not success:
                    poll_success = False

        # A TOU mode never read, or last read over a day ago, is read every 5 minutes until one read succeeds. A read that
        # changes the mode re-reads the slot registers in the new layout, retried on the same grid until that read succeeds too
        if not first and (seconds % 300 == 0):
            for sn in self.inverters_masters_last():
                if self.datalogger_offline(sn) or not self.is_battery_inverter(sn):
                    continue
                if self.tou_v2_mode_due(sn):
                    was_v2 = self.is_tou_v2_mode(sn)
                    if await self.poll_tou_v2_mode(sn) and self.is_tou_v2_mode(sn) != was_v2:
                        self.log(f"Warn: Solis API: Inverter {sn} is in {'Time of Use V2' if not was_v2 else 'standard Time of Use'} mode, not the mode in use until now, re-reading its time windows")
                        self.time_windows_reload_pending.add(sn)
                if sn in self.time_windows_reload_pending and await self.reload_time_windows(sn):
                    self.time_windows_reload_pending.discard(sn)

        # Inverters whose slot registers were successfully read this cycle, so the in-window
        # re-read below does not read them a second time on an hour boundary
        slot_registers_polled = set()

        # Infrequent polling (every 60 minutes)
        if first or (seconds % 3600 == 0):
            for sn in self.inverters_masters_last():
                if self.datalogger_offline(sn):
                    poll_success = False
                    continue
                if not self.is_battery_inverter(sn):
                    # Every register below is a storage setting a PV-only inverter does not have (issue #5279)
                    continue
                # Ceilings learned on an earlier run, needed before the first slot write
                await self.load_slot_current_probes()
                self.log(f"Solis API: Performing infrequent data poll for inverter {sn}...")
                await self.poll_inverter_data(sn, SOLIS_CID_INFREQUENT)
                # Read separately, the batch endpoint mis-reports these (see SOLIS_CID_INFREQUENT_SINGLE)
                await self.poll_inverter_data(sn, SOLIS_CID_INFREQUENT_SINGLE, batch=False)
                # Recalculate max currents after polling infrequent data
                self._calculate_max_currents(sn)

                # Read the charge/discharge windows
                self.log(f"Solis API: Reading charge/discharge time windows for inverter {sn}...")
                if self.is_tou_v2_mode(sn):
                    success = await self.poll_inverter_data(sn, SOLIS_CID_LIST_TOU_V2)
                    if not success:
                        poll_success = False
                    # Only decode on first run to establish initial state.
                    # Subsequent polls update cached_values (for change detection in write_time_windows_if_changed)
                    # but we retain the local charge_discharge_time_windows to stop Predbat fighting with the inverter
                    # which may internally adjust CID values (e.g. actual charge current vs configured max).
                    if first:
                        await self.decode_time_windows_v2(sn)
                else:
                    self.log("Solis API: Inverter is in standard Time of Use mode, polling standard TOU data")
                    success = await self.poll_inverter_data(sn, SOLIS_CID_SINGLE, batch=False)
                    if not success:
                        poll_success = False
                    # Only decode them once, as for v1 we have to keep extra data that doesn't really exist in the windows
                    # so we retain our local cache to stop Predbat fighting with us
                    # The read itself updates the register cache so we will know if we changed anything
                    # A schedule that could not be decoded before is tried again
                    if first or sn not in self.schedules_loaded:
                        await self.decode_time_windows(sn)
                    else:
                        await self.fetch_entity_data(sn)

                # Only when the read actually refreshed the cache - a failed poll preserves the
                # old values, so the in-window re-read below should still get its turn
                if success:
                    slot_registers_polled.add(sn)

        # Inside a live window the slot registers are the ones that decide whether the battery
        # actually charges, and the hourly poll above can leave the inverter drifting from what
        # Predbat programmed for most of that window. Re-read them every 5 minutes while a window
        # is in force so write_time_windows_if_changed() below sees the drift and corrects it in
        # the same cycle (issue #4774). One batch call, and only while it matters.
        if seconds % 300 == 0:
            for sn in self.inverter_sn:
                if sn in slot_registers_polled or self.datalogger_offline(sn):
                    continue
                if not self.is_battery_inverter(sn) or not self.is_inside_active_window(sn):
                    continue
                self.log(f"Solis API: Re-reading charge/discharge slot registers for inverter {sn}, a window is in force")
                if self.is_tou_v2_mode(sn):
                    success = await self.poll_inverter_data(sn, SOLIS_CID_LIST_TOU_V2)
                else:
                    success = await self.poll_inverter_data(sn, SOLIS_CID_SINGLE, batch=False)
                if not success:
                    poll_success = False

        # Slot settings that could not be read at startup are taken from the register once it can be
        for sn in self.inverters_masters_last():
            if self.is_tou_v2_mode(sn):
                self.fill_unread_slot_fields(sn)

        # Control mode
        control_success = True
        if first or (seconds % 60 == 0):
            # Write to inverter using new function (handles both V1 and V2)
            is_readonly = self.get_state_wrapper(f'switch.{self.prefix}_set_read_only', default='off') == 'on'
            if self.control_enable and not is_readonly:
                self.read_only_reset_error = ""
                for sn in self.inverter_sn:
                    # A folded parallel slave is not planned, so its schedule is left as it is: the master's slots drive the group
                    if not self.is_battery_inverter(sn) or self.datalogger_offline(sn) or self.is_folded_parallel_slave(sn):
                        continue
                    await self.reset_charge_windows_if_needed(sn)
                    if not await self.write_time_windows_if_changed(sn):
                        control_success = False
            else:
                self.log("Solis API: Control disabled, skipping writing time windows")

        # Publish entities after polling
        if first or (seconds % 60 == 0):
            await self.publish_entities()
            self.check_export_allowed()

        # Opt in to the discovery coordinator before the cycle's report, so the coordinator configures from the first
        # report Solis files. automatic_config() never raises, and is asked again only while there is no coordinator.
        if self.automatic and self.inverter_sn and not self.automatic_config_done:
            self.automatic_config_done = bool(await self.automatic_config())

        # Filed every cycle, whatever the opt-in state: refresh_discovery() owns the compare/retry/guard loop and never
        # raises. A report that fills in later (an inverter's detail read on a later cycle) replaces the earlier one,
        # and the coordinator configures from it.
        self.refresh_discovery()

        # The control path follows the parallel fold the configuration was settled with from then on
        await self.latch_fold_when_ready()

        # Learn the slot current ceiling the inverter enforces but does not report. Last in the cycle,
        # so a first probe - a minute or two of writes - never delays the control writes, the publish
        # or auto-config; and checked every cycle, so one held back by read-only runs as soon as
        # writes are allowed. ensure_slot_current_probed() returns at once when nothing is due.
        if first or (seconds % 60 == 0):
            for sn in self.inverter_sn:
                if not self.datalogger_offline(sn) and not self.is_folded_parallel_slave(sn):
                    await self.ensure_slot_current_probed(sn)

        # Return status. A refused control write must not refresh the success timestamp:
        # components.is_alive() treats a stale timestamp as unhealthy, which surfaces as
        # "component errors: Solis" in the run status. Without this a register the inverter
        # keeps rejecting is invisible outside the log (see issue #4702).
        #
        # The run itself is still reported as successful, so a control failure does not reach
        # non_fatal_error_occurred(). That sets base.had_errors, and the had_errors branch in
        # update_pred() skips record_status() entirely, which would freeze predbat.status on
        # its last value rather than show an error.
        if poll_success and control_success:
            self.update_success_timestamp()

        # Mark API as started after first successful run
        self.log("Solis API: Run cycle complete with poll_success {} and first {}".format(poll_success, first))
        return poll_success

    async def final(self):
        """Cleanup on shutdown"""
        if self.session:
            await self.session.close()
            self.session = None
        self.log("Solis API: Component stopped")


# Solis settings as they appear in apps.yaml, mapped to the SolisAPI argument each one supplies, so
# --config can read them from a real config. Written out by hand rather than read from
# COMPONENT_LIST: components.py imports this module. test_solis_cli_config_keys_match_component
# keeps it in step with what the component declares. automatic and control_enable are left out on
# purpose - the CLI decides those itself (--write).
SOLIS_CLI_CONFIG_KEYS = {
    "api_key": "solis_api_key",
    "api_secret": "solis_api_secret",
    "auth_method": "solis_auth_method",
    "access_token": "solis_access_token",
    "token_expires_at": "solis_token_expires_at",
    "token_hash": "solis_token_hash",
    "inverter_sn": "solis_inverter_sn",
    "base_url": "solis_base_url",
    "nominal_voltage": "solis_nominal_voltage",
    "parallel_slaves": "solis_parallel_slaves",
    "parallel_slot_current_max": "solis_parallel_slot_current_max",
}

# The OAuth refresh settings, which are not Solis component args: oauth_mixin reads
# SUPABASE_URL/SUPABASE_KEY from the environment and user_id from base.args. Without them an OAuth
# run cannot refresh its token, so --config reads them too.
SOLIS_CLI_OAUTH_KEYS = {
    "user_id": "user_id",
    "supabase_url": "supabase_url",
    "supabase_key": "supabase_key",
}


def load_solis_cli_config(path):
    """
    Read the pred_bat section of an apps.yaml-format file, resolving !secret as Predbat does

    load_secrets() looks in the working directory and the Home Assistant config paths, so a copy of
    a config kept elsewhere would lose its secrets. Unless PREDBAT_SECRETS_FILE already names one,
    a secrets.yaml sitting beside the file is used.
    """
    beside = os.path.join(os.path.dirname(os.path.abspath(path)), "secrets.yaml")
    if not os.getenv("PREDBAT_SECRETS_FILE") and os.path.isfile(beside):
        os.environ["PREDBAT_SECRETS_FILE"] = beside
    config, _ = load_apps_yaml(path)
    return config


def merge_solis_cli_settings(cli, config):
    """
    Fill in any Solis setting not given on the command line from an apps.yaml pred_bat section

    An explicit command line value always wins. Returns (merged, used), where used lists the config
    keys actually taken so the caller can name them - a key the CLI does not look for otherwise
    fails silently, with an auth error several lines later as its only symptom.

    With no solis_auth_method in either place, OAuth is chosen only when there is a token and no
    API key, matching the component's own api_key default.
    """
    merged = dict(cli)
    used = []
    for mapping in (SOLIS_CLI_CONFIG_KEYS, SOLIS_CLI_OAUTH_KEYS):
        for name, config_key in mapping.items():
            if merged.get(name) not in (None, ""):
                continue
            value = config.get(config_key)
            if value not in (None, "", []):
                merged[name] = value
                used.append(config_key)
    if not merged.get("auth_method"):
        has_token = merged.get("access_token") or merged.get("token_hash")
        merged["auth_method"] = "oauth" if has_token and not merged.get("api_key") else "api_key"
    return merged, used


def print_raw_response(endpoint, payload, reply):  # pragma: no cover
    """Print one request and its whole reply, for --dump-raw."""
    print(f"RAW {endpoint} {json.dumps(payload)}")
    print(json.dumps(reply, indent=2, default=str))


async def read_limit_registers(solis_api, inverter_sn):  # pragma: no cover
    """Read the battery limit and slot current CIDs one at a time, so --dump-raw shows each single-read reply.

    run() reads these in a batch; a single read's reply may carry fields the batch reply leaves out.
    Costs one request per CID against the daily allowance.
    """
    for cid in [SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT, SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT] + SOLIS_CID_CHARGE_CURRENT + SOLIS_CID_DISCHARGE_CURRENT:
        try:
            await solis_api.read_cid(inverter_sn, cid)
        except SolisAPIError as exc:
            print(f"Single read of CID {cid} failed: {exc}")


async def test_solis_api(solis_args, write=False, user_id=None, supabase_url=None, supabase_key=None, dump_raw=False, probe_ceiling=False):  # pragma: no cover
    """
    Run a test of Solis API

    solis_args are SolisAPI keyword arguments. For OAuth, user_id and the Supabase settings are put
    where oauth_mixin looks for them: base.args and the environment.
    """
    if supabase_url:
        os.environ["SUPABASE_URL"] = supabase_url
    if supabase_key:
        os.environ["SUPABASE_KEY"] = supabase_key
    if solis_args.get("auth_method") == "oauth":
        print("Testing Solis API with OAuth")
        if not (os.getenv("SUPABASE_URL") and os.getenv("SUPABASE_KEY") and user_id):
            print("Warning: the OAuth token cannot be refreshed without supabase_url, supabase_key and user_id - expect auth failures once it expires")
    else:
        print(f"Testing Solis API with key_id: {str(solis_args.get('api_key'))[:10]}...")
    # Read-only unless asked: with control enabled run() does the startup register reset and the
    # control-path writes against the real inverter, which reprogrammed the storage mode of an
    # inverter that was only being inspected (issue #5279). The ceiling probe writes only its own
    # registers, so run() stays read-only for it.
    control_enable = write and not probe_ceiling
    print("Control writes ENABLED - this run will write to the inverter" if control_enable else "Read-only - no control writes (pass --write to enable them)")

    # Create a mock base object
    mock_base = MockBase()
    if user_id:
        mock_base.args["user_id"] = user_id

    arg_dict = dict(solis_args, automatic=True, control_enable=control_enable)
    solis_api = SolisAPI(mock_base, **arg_dict)
    if dump_raw:
        print("Raw dump ON - every reply is printed in full, including the owner's station and address details in inverterDetail; do not share it publicly")
        solis_api.response_observer = print_raw_response

    # Call run() once
    print("Calling run() once...")
    await solis_api.run(seconds=0, first=True)
    for _device_sn, _values in solis_api.cached_values.items():
        #await solis_api.read_cid(device_sn, SOLIS_CID_STORAGE_MODE)  # Ensure we have the latest value for storage mode
        #await solis_api.read_cid(device_sn, SOLIS_CID_BATTERY_RESERVE_SOC)  # Ensure we have the latest value for battery reserve SOC
        #await solis_api.read_and_write_cid(device_sn, SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC, "5", field_description="Test write discharge soc to 5")  # Test writing a value
        #await solis_api.read_cid(device_sn, SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC)  # Ensure we have the latest value for TOU V2 mode
        #await solis_api.set_storage_mode_if_needed(device_sn, "Feed-in priority")
        #await solis_api.set_storage_mode_if_needed(device_sn, "Self-Use")
        #current_mode = solis_api.get_current_solis_mode_value(device_sn)
        #new_mode = current_mode | (1 << SOLIS_BIT_BACKUP_MODE)
        #await solis_api.read_and_write_cid(device_sn, SOLIS_CID_STORAGE_MODE, str(new_mode), field_description=f"battery reserve to (mode: {current_mode} -> {new_mode})")
        #await solis_api.read_and_write_cid(device_sn, SOLIS_CID_BATTERY_RESERVE_SOC, "5", field_description="Test write reserve SOC to 5%")
        #new_mode = current_mode & ~(1 << SOLIS_BIT_BACKUP_MODE)
        #await solis_api.read_and_write_cid(device_sn, SOLIS_CID_STORAGE_MODE, str(new_mode), field_description=f"battery reserve to (mode: {current_mode} -> {new_mode})")
        pass
    # The raw inverterDetail fields that decide battery detection and grid/load power, from the details
    # run() already fetched - no extra requests. Filtered by name so the owner's station and address
    # details stay out of a log that gets shared with support.
    field_pattern = re.compile(r"battery|batt|psum|grid|meter|load|pac|type|model", re.IGNORECASE)
    for device_sn, detail in solis_api.inverter_details.items():
        print(f"DETAIL: {device_sn} is_battery_inverter={solis_api.is_battery_inverter(device_sn)}")
        for key in sorted(detail):
            if field_pattern.search(key):
                print(f"  {key} = {detail[key]!r}")
        if solis_api.is_battery_inverter(device_sn):
            if dump_raw:
                print(f"Reading the limit and slot current CIDs on {device_sn} one at a time...")
                await read_limit_registers(solis_api, device_sn)
            print("  " + solis_api.describe_slot_current_limits(device_sn, solis_api.slot_current_limits(device_sn, group=True)))

    if probe_ceiling:
        # The same probe Predbat runs on discovery, with only its own writes enabled; the CLI has no
        # storage, so the result is shown rather than saved
        for sn in [sn for sn in solis_api.inverter_sn if solis_api.is_battery_inverter(sn)]:
            solis_api.slot_current_probed.pop(sn, None)
            solis_api.control_enable = True
            try:
                await solis_api.ensure_slot_current_probed(sn)
            finally:
                solis_api.control_enable = False
            print(f"CEILING: {sn} {solis_api.slot_current_probed.get(sn) or 'nothing learned'}")
            print("  " + solis_api.describe_slot_current_limits(sn, solis_api.slot_current_limits(sn, group=True)))
    print("Run completed successfully")

    await solis_api.final()


def main():  # pragma: no cover
    """
    Main function for command line execution
    """
    parser = argparse.ArgumentParser(description="Test Solis Cloud API")
    parser.add_argument("--config", help="Read settings from an apps.yaml-format file, resolving !secret as Predbat does (a secrets.yaml beside the file is used unless PREDBAT_SECRETS_FILE is set). Reads " + ", ".join(list(SOLIS_CLI_CONFIG_KEYS.values()) + list(SOLIS_CLI_OAUTH_KEYS.values())) + ". Anything also given on the command line wins")
    parser.add_argument("--key-id", help="Solis Cloud API Key ID")
    parser.add_argument("--secret", help="Solis Cloud API Secret")
    parser.add_argument("--auth-method", choices=["api_key", "oauth"], help="api_key (HMAC) or oauth (default: oauth only when there is a token and no API key)")
    parser.add_argument("--access-token", help="OAuth access token")
    parser.add_argument("--token-hash", help="OAuth token hash, echoed to the refresh function")
    parser.add_argument("--token-expires-at", help="OAuth token expiry (ISO timestamp)")
    parser.add_argument("--user-id", help="predbat.com instance id, for an OAuth token refresh")
    parser.add_argument("--supabase-url", help="Supabase URL, for an OAuth token refresh")
    parser.add_argument("--supabase-key", help="Supabase key, for an OAuth token refresh")
    parser.add_argument("--inverter-sn", help="Only use this inverter serial number")
    parser.add_argument("--write", action="store_true", help="Allow control writes to the inverter (default: read-only)")
    parser.add_argument("--dump-raw", action="store_true", help="Print every request and its whole reply, and read the battery limit and slot current CIDs one at a time (14 extra requests) so their single-read replies are shown too. The inverter detail reply includes the owner's station and address")
    parser.add_argument("--probe-ceiling", action="store_true", help="With --write: run Predbat's own slot current ceiling probe (on a disabled slot, restored afterwards) and show what it learns. run() stays read-only")

    args = parser.parse_args()
    cli = {
        "api_key": args.key_id,
        "api_secret": args.secret,
        "auth_method": args.auth_method,
        "access_token": args.access_token,
        "token_hash": args.token_hash,
        "token_expires_at": args.token_expires_at,
        "inverter_sn": args.inverter_sn,
        "user_id": args.user_id,
        "supabase_url": args.supabase_url,
        "supabase_key": args.supabase_key,
    }
    config = {}
    if args.config:
        try:
            config = load_solis_cli_config(args.config)
        except (yaml.YAMLError, KeyError, OSError) as exc:
            parser.error(f"could not read Solis settings from {args.config}: {exc}")
    settings, used = merge_solis_cli_settings(cli, config)
    if args.config:
        # Names only - never the values, which are credentials
        print("Read from {}: {}".format(args.config, ", ".join(used) if used else "nothing - no keys the CLI looks for"))

    if settings["auth_method"] == "oauth":
        if not (settings.get("access_token") or settings.get("token_hash")):
            parser.error("OAuth needs --access-token or --token-hash, or --config pointing at an apps.yaml holding solis_access_token or solis_token_hash")
    elif not (settings.get("api_key") and settings.get("api_secret")):
        parser.error("no Solis credentials: pass --key-id and --secret, or --config pointing at an apps.yaml holding solis_api_key and solis_api_secret")
    if args.probe_ceiling and not args.write:
        parser.error("--probe-ceiling writes to the inverter, so it needs --write as well")

    oauth_settings = {name: settings.pop(name, None) for name in SOLIS_CLI_OAUTH_KEYS}
    solis_args = {name: value for name, value in settings.items() if value not in (None, "")}

    # Run the test
    asyncio.run(test_solis_api(solis_args, write=args.write, dump_raw=args.dump_raw, probe_ceiling=args.probe_ceiling, **oauth_settings))


if __name__ == "__main__":
    main()
