# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------


"""GivEnergy Cloud API integration.

Direct cloud API client for GivEnergy inverters, providing real-time
status monitoring, meter data collection, and inverter control settings
management via the GivEnergy Cloud REST API.
"""

import copy
import hashlib
import re
import aiohttp
import pytz
from datetime import timedelta, datetime, timezone
from utils import str2time, dp1, dp2, dp4, givenergy_model_is_hybrid
from const import GE_CLOUD_STATUS_POLL_MINUTES, GE_CLOUD_STATUS_POLL_MINUTES_ALLOWED, PREDICT_STEP
from car_charger_control import CarChargerControl, parse_control_setting
from predbat_metrics import record_api_call
import asyncio
import math
import json
import random
from urllib.parse import urlsplit
from component_base import ComponentBase, writes
from bindings import BINDING_SETTINGS, INVERT_SETTINGS, SITE_SETTINGS, SUMMED_SETTINGS, slot_value
from coordinator import ONLINE_MAX_AGE, charger_with_stub_car, inverter_record
from mock_base import CoordinatorHarness, MockBase as SharedMockBase
from oauth_mixin import OAuthMixin
from givenergy_ems import EMS_REPAIR_BACKOFF_MAX_SECONDS, EMS_REPAIR_BACKOFF_SECONDS, EMS_SLOT_FULL_DAY_END, EMS_SLOT_FULL_DAY_START, GEE_CAPABILITIES, EMSLoadReset

"""
GE Cloud data download
"""

GE_API_URL = "https://api.givenergy.cloud/v1/"
GE_API_ACCOUNT = "account"
GE_API_INVERTER_STATUS = "inverter/{inverter_serial_number}/system-data/latest"
GE_API_INVERTER_METER = "inverter/{inverter_serial_number}/meter-data/latest"
GE_API_INVERTER_SETTINGS = "inverter/{inverter_serial_number}/settings"
GE_API_INVERTER_READ_SETTING = "inverter/{inverter_serial_number}/settings/{setting_id}/read"
GE_API_INVERTER_WRITE_SETTING = "inverter/{inverter_serial_number}/settings/{setting_id}/write"
GE_API_DEVICES = "communication-device"
GE_API_SITE = "site/{uuid}"
GE_API_DEVICE_INFO = "communication-device"
GE_API_SMART_DEVICES = "smart-device"
GE_API_SMART_DEVICE = "smart-device/{uuid}"
GE_API_SMART_DEVICE_DATA = "smart-device/{uuid}/data"
GE_API_EVC_DEVICES = "ev-charger"
GE_API_EVC_DEVICE = "ev-charger/{uuid}"
GE_API_EVC_DEVICE_DATA = "ev-charger/{uuid}/meter-data?start_time={start_time}&end_time={end_time}&meter_ids[]={meter_ids}&page=1"
GE_API_EVC_COMMANDS = "ev-charger/{uuid}/commands"
GE_API_EVC_COMMAND_DATA = "ev-charger/{uuid}/commands/{command}"
GE_API_EVC_SEND_COMMAND = "ev-charger/{uuid}/commands/{command}"
GE_API_EVC_SESSIONS = "ev-charger/{uuid}/charging-sessions?start_time={start_time}&end_time={end_time}&pageSize=32"

GE_REGISTER_BATTERY_CUTOFF_LIMIT = 75

# How long the cached customer account details stay valid for before they are fetched again
ACCOUNT_MAX_AGE_MINUTES = 24 * 60
# How long to wait before retrying a failed account fetch
ACCOUNT_RETRY_MINUTES = 30

# How long the cached site details (including its export limit) stay valid for before they are fetched again
SITE_MAX_AGE_MINUTES = 12 * 60
# How long to wait before retrying a failed site fetch
SITE_RETRY_MINUTES = 30

# GivEnergy charges for API use over a monthly limit, and reading every register one call at a time was
# most of Predbat's calls. Registers are now read by what they are for:
#  - control registers, the ones Predbat drives (named in apps.yaml, by ge_cloud_automatic or by hand),
#    at start-up and then on this cadence, so a change made outside Predbat is picked up within it;
CONTROL_SETTINGS_REFRESH_SECONDS = 12 * 60 * 60
#  - every register, only when there is no full read in storage younger than this;
FULL_SETTINGS_REFRESH_SECONDS = 7 * 24 * 60 * 60
#  - the control registers again straight away when the control monitor reports Predbat's commands not
#    taking effect, but at most once in this long, so a standing failure does not read them every cycle.
CONTROL_FAILURE_REREAD_HOLD_OFF_SECONDS = 4 * 60 * 60
#  - and once more this long after a failure if it is still failing, hold-off or not: a register can revert
#    after the first read, and the monitor counts a failed slot only once however long it goes on failing.
CONTROL_FAILURE_FOLLOW_UP_SECONDS = 30 * 60
# Under EMS control the battery inverters' own slot 1 windows are not driven by Predbat but are watched,
# as a slot changed behind Predbat's back silently overrides the EMS (#5103), so they are read with the
# control registers.
# How often the inverter status, meter and EV charger data are polled by default (ge_cloud_status_poll_minutes
# overrides it). The default is 5 minutes, as the plan runs. GivEnergy's daily allowance for a personal API key
# (#6471, about 333 calls) is less than half what that uses, so the docs advise 15 or 30 minutes on a personal key;
# a partner (OAuth) connection is not limited the same way. The interval must divide a 30-minute slot, and polls
# are made by the clock, one minute before each interval boundary (:04, :09, ... at 5 minutes; :14, :29, :44 and
# :59 at 15), so the plan at each slot boundary starts from a reading about a minute old.
STATUS_POLL_SECONDS = GE_CLOUD_STATUS_POLL_MINUTES * 60
STATUS_POLL_MINUTES_ALLOWED = GE_CLOUD_STATUS_POLL_MINUTES_ALLOWED
# How far an inverter's own clock is trusted when dating a load reading, and the slack on how long a load reading counts
# as current - see load_reading_time() and note_load_reading()
STATUS_TIME_CARRY_MARGIN_SECONDS = 5 * 60
# EV charger control is ticked this often, by the clock, so a car plan window starting on a slot edge is acted on at once
CHARGER_TICK_MINUTES = 5
# Since 1 December 2026 GivEnergy gives personal API keys a daily allowance (about 333 calls a day with paid
# Premium, 48 with Premium given through a partner) and answers HTTP 429 once it is used up, until the next
# day (#6471). A 429 can also be a short burst limit, so after one every GivEnergy API call is held off -
# a retry can't succeed, and only spends time - starting at this long, or the server's Retry-After when that
# is longer, and doubling up to the maximum while the probe after each hold is refused again. The maximum
# means a fresh allowance is picked up within an hour of it starting.
RATE_LIMIT_INITIAL_SECONDS = 60
RATE_LIMIT_MAX_SECONDS = 60 * 60
# A 429 this soon after a hold ended carries on from that hold (doubling it) rather than starting again at
# RATE_LIMIT_INITIAL_SECONDS: one answered call between refusals is not the limit lifting. Without it a
# partner (OAuth) connection refused on and off, with a Retry-After of a few seconds, retried every minute.
RATE_LIMIT_COOLDOWN_SECONDS = 30 * 60
# Refusals lasting this long are reported in Predbat's status, once per episode: by then it is an
# allowance used up rather than a burst limit.
RATE_LIMIT_REPORT_SECONDS = 15 * 60
# A 429 whose message says the daily allowance is used up ("You've used today's fair usage allowance of 333
# calls on your personal API keys. It resets at midnight UK time.") is held until that midnight instead,
# plus a random few minutes so every Predbat on the allowance does not call at the same second.
RATE_LIMIT_ALLOWANCE_TEXT = "fair usage allowance"
RATE_LIMIT_RESET_TZ = "Europe/London"
RATE_LIMIT_RESET_SPREAD_SECONDS = 10 * 60
# An allowance refusal within this long after the reset is backed off and probed instead, see start_rate_limit_hold()
RATE_LIMIT_AFTER_RESET_SECONDS = 60 * 60
# A saved 429 hold ending later than this from now is not one GivEnergy could have asked for (the longest runs to the
# next midnight, on a 25-hour day), so the clock has moved: it is ignored rather than keeping Predbat off the API
RATE_LIMIT_SAVED_MAX_SECONDS = 26 * 60 * 60
# Device info (battery size, charge rate, model and battery health) hardly changes, so it is fetched when the device
# check finds the hardware has changed, and otherwise once a day; it is kept in storage, so a restart does not fetch it.
DEVICE_INFO_REFRESH_SECONDS = 24 * 60 * 60
# How often the device list is re-read, so an inverter, EMS, Gateway or EV charger added to or removed
# from the account is picked up without a restart (#5294). Every 6 hours rather than hourly, as each
# re-read costs two calls (inverters and EV chargers) from GivEnergy's daily allowance (#6471). Must be a
# multiple of 60, as run() is only called once a minute; a cycle that finds a change polls and reads
# settings whatever else is due.
DEVICE_REFRESH_SECONDS = 6 * 60 * 60
# A device refresh whose read failed for a reason other than HTTP 429 is tried again this much later - the hourly
# cadence the refresh had before #6471 - rather than at the next DEVICE_REFRESH_SECONDS mark
DEVICE_REFRESH_RETRY_SECONDS = 60 * 60
# How long an inverter's GivEnergy status must stay at Error before the component reports unhealthy. An inverter
# in Error can stop charging and discharging altogether, and without this Predbat keeps planning with a clean status
# while the house runs from the grid; the delay keeps a brief fault that clears itself out of the run status.
INVERTER_ERROR_UNHEALTHY_AFTER_SECONDS = 30 * 60

# An inverter under EMS control is expected to leave its own slot 1 windows spanning the whole day so
# that they never override a command from the EMS (see #3781). Anything else is reported.
EMS_SLOT_FAMILIES = ("ac_charge_1", "dc_discharge_1")
# The EMS's own discharge slot 1, which must span the whole day as well: Predbat does not use it as an idle window
EMS_DISCHARGE_SLOT_1 = {"discharge_start_time_slot_1": EMS_SLOT_FULL_DAY_START, "discharge_end_time_slot_1": EMS_SLOT_FULL_DAY_END}
# The EMS's slots Predbat does not use, turned off: the EMS runs whatever is set in them, on its own schedule and to their own
# targets, whatever Predbat's plan
EMS_SPARE_SLOT_KINDS = ("charge", "discharge", "export")
EMS_SPARE_SLOTS = (2, 3, 4)
EMS_SLOT_OFF = "00:00"
# What a battery inverter under an EMS is held at besides its slot 1 windows: eco off, and its AC charge upper limit at 100%
# with the limit switched off (the EMS's charge target is the limit). Predbat writes only its rates.
EMS_LEAF_SETTINGS = {
    "enable_eco_mode": False,
    "ac_charge_upper_percent_limit": 100,
    "ac_charge_1_upper_soc_percent_limit": 100,
    "enable_ac_charge_upper_percent_limit": False,
    "enable_ac_charge_1_upper_soc_percent_limit": False,
}
# The sensors publish_meter() makes from a device's meter-data/latest read: under an EMS a device behind it is read
# for its meter only while something in apps.yaml names one of its own (see meter_read_wanted(), #6702)
GE_CLOUD_METER_ENTITY_SUFFIXES = tuple("_{}_{}".format(name, period) for period in ("today", "total") for name in ("solar", "consumption", "battery_charge", "battery_discharge", "grid_import", "grid_export"))

# 0	Current.Export	Instantaneous current flow from EV
# 1	Current.Import	Instantaneous current flow to EV
# 2	Current.Offered	Maximum current offered to EV
# 3	Energy.Active.Export.Register	Energy exported by EV (Wh or kWh)
# 4	Energy.Active.Import.Register	Energy imported by EV (Wh or kWh)
# 5	Energy.Reactive.Export.Register	Reactive energy exported by EV (varh or kvarh)
# 6	Energy.Reactive.Import.Register	Reactive energy imported by EV (varh or kvarh)
# 7	Energy.Active.Export.Interval	Energy exported by EV (Wh or kWh)
# 8	Energy.Active.Import.Interval	Energy imported by EV (Wh or kWh)
# 9	Energy.Reactive.Export.Interval	Reactive energy exported by EV. (varh or kvarh)
# 10 Energy.Reactive.Import.Interval	Reactive energy imported by EV. (varh or kvarh)
# 11 Frequency	Instantaneous reading of powerline frequency
# 12 Power.Active.Export	Instantaneous active power exported by EV. (W or kW)
# 13 Power.Active.Import	Instantaneous active power imported by EV. (W or kW)
# 14 Power.Factor	Instantaneous power factor of total energy flow
# 15 Power.Offered	Maximum power offered to EV
# 16 Power.Reactive.Export	Instantaneous reactive power exported by EV. (var or kvar)
# 17 Power.Reactive.Import	Instantaneous reactive power imported by EV. (var or kvar)
# 19 SoC	State of charge of charging vehicle in percentage
# 18 RPM	Fan speed in RPM
# 20 Temperature	Temperature reading inside Charge Point.
# 21 Voltage	Instantaneous AC RMS supply voltage
EVC_DATA_POINTS = {
    0: "Current.Export",
    1: "Current.Import",
    2: "Current.Offered",
    3: "Energy.Active.Export.Register",
    4: "Energy.Active.Import.Register",
    5: "Energy.Reactive.Export.Register",
    6: "Energy.Reactive.Import.Register",
    7: "Energy.Active.Export.Interval",
    8: "Energy.Active.Import.Interval",
    9: "Energy.Reactive.Export.Interval",
    10: "Energy.Reactive.Import.Interval",
    11: "Frequency",
    12: "Power.Active.Export",
    13: "Power.Active.Import",
    14: "Power.Factor",
    15: "Power.Offered",
    16: "Power.Reactive.Export",
    17: "Power.Reactive.Import",
    18: "RPM",
    19: "SoC",
    20: "Temperature",
    21: "Voltage",
}

# 0	EV Charger	These readings are taken by the EV charger internally
# 1	Grid Meter	These readings are taken by the EM115 meter monitoring the grid, if there is one installed
# 2	PV 1 Meter	These readings are taken by the EM115 meter monitoring PV generation source 1, if there is one installed
# 3	PV 2 Meter	These readings are taken by the EM115 meter monitoring PV generation source 2, if there is one installed
EVC_METER_CHARGER = 0
EVC_METER_GRID = 1
EVC_METER_PV1 = 2
EVC_METER_PV2 = 3

# The charger statuses that mean a car is physically plugged in. GivEnergy reports the
# OCPP vocabulary, where every stage of a session from Preparing to Finishing has a car
# on the end of the cable - only Available and the fault states do not.
EVC_CONNECTED_STATUSES = {"preparing", "charging", "suspendedev", "suspendedevse", "finishing", "connected", "plugged_in", "charge_complete"}

# The statuses that mean no car. Listed rather than inferred from the set above so an
# unrecognised value can be reported instead of silently reading as "nothing plugged in",
# which would look exactly like a working charger that Predbat quietly ignores.
EVC_DISCONNECTED_STATUSES = {"available", "idle", "offline", "unavailable", "faulted", "reserved", "unknown"}

# The subset of those that positively mean nothing is plugged in, rather than that the charger
# cannot say - used to end guest charging, which a comms blip must not do
EVC_EMPTY_STATUSES = {"available", "idle"}


def evc_status_key(status):
    """Normalise a charger status into the form the status tables use.

    The API has been seen returning both 'charging' and 'SuspendedEV', and a status is
    only ever compared here, never displayed, so case and separator differences are
    flattened rather than every spelling being listed in the tables.
    """
    return str(status or "").strip().lower().replace(" ", "_").replace("-", "_")


# Commands
# ['start-charge', 'stop-charge', 'adjust-charge-power-limit', 'set-plug-and-go', 'set-session-energy-limit', 'set-schedule', 'unlock-connector', 'delete-charging-profile', 'change-mode', 'restart-charger', 'change-randomised-delay-duration', 'add-id-tags', 'delete-id-tags', 'rename-id-tag', 'installation-mode', 'setup-version', 'set-active-schedule', 'set-max-import-capacity', 'enable-front-panel-led', 'configure-inverter-control', 'perform-factory-reset', 'configuration-mode', 'enable-local-control']
# Command adjust-charge-power-limit  {'min': 6, 'max': 32, 'value': 32, 'unit': 'A'}
# Command set-plug-and-go  {'value': False, 'disabled': False, 'message': None}
# Command {'min': 0.1, 'max': 250, 'value': None, 'unit': 'kWh'}
# Command set-schedule  {'schedules': []}
# Command unlock-connector  []
# Command delete-charging-profile data None response None
# Command change-mode  [{'active': False, 'available': True, 'image_path': '/images/dashboard/cards/ev/modes/eco-with-sun.png', 'title': 'Solar', 'key': 'SuperEco', 'description': 'Your vehicle will only charge when there is >1.4kW excess solar power available.'}, {'active': False, 'available': True, 'image_path': '/images/dashboard/cards/ev/modes/eco-with-sun-grid.png', 'title': 'Hybrid', 'key': 'Eco', 'description': 'Your vehicle will start charging using grid or solar at >1.4kW. As excess power becomes available, the charge rate will adjust automatically to maximise self consumption.'}, {'active': True, 'available': True, 'image_path': '/images/dashboard/cards/ev/modes/eco-with-grid.png', 'title': 'Grid', 'key': 'Boost', 'description': 'Your vehicle will charge using whichever power source is available up to the current limit you set.'}, {'active': False, 'available': False, 'image_path': '/images/dashboard/cards/ev/modes/eco-with-inverter.png', 'title': 'Inverter Control', 'key': 'ModbusSlave', 'description': 'Your vehicle will charge based upon instructions that it has been given by the GivEnergy Inverter.'}]
# Command restart-charger  []
# Command change-randomised-delay-duration  []
# Command add-id-tags  {'id_tags': [], 'maximum_id_tags': 200}
# Command delete-id-tags  []
# Command rename-id-tag  []
# Command installation-mode ct_meter
# Command setup-version 1
# Command set-active-schedule {'schedule': None}
# Command set-max-import-capacity {'value': '80', 'min': 40, 'max': 100}
# Command enable-front-panel-led {'value': True}
# Command configure-inverter-control {'inverter_battery_export_split': 0, 'max_battery_discharge_power_to_evc': 0, 'mode': 'SuperEco'}
# Command perform-factory-reset []
# Command configuration-mode {'value': 'C'}
# Command enable-local-control {'value': True}
EVC_COMMAND_NAMES = {
    "start-charge": "Start Charge",
    "stop-charge": "Stop Charge",
    "adjust-charge-power-limit": "Adjust Charge Power Limit",
    "set-plug-and-go": "Set Plug and Go",
    "set-session-energy-limit": "Set Session Energy Limit",
    "set-schedule": "Set Schedule",
    "unlock-connector": "Unlock Connector",
    "delete-charging-profile": "Delete Charging Profile",
    "change-mode": "Change Mode",
    "restart-charger": "Restart Charger",
    "change-randomised-delay-duration": "Change Randomised Delay Duration",
    "add-id-tags": "Add ID Tags",
    "delete-id-tags": "Delete ID Tags",
    "rename-id-tag": "Rename ID Tag",
    "installation-mode": "Installation Mode",
    "setup-version": "Setup Version",
    "set-active-schedule": "Set Active Schedule",
    "set-max-import-capacity": "Set Max Import Capacity",
    "enable-front-panel-led": "Enable Front Panel LED",
    "configure-inverter-control": "Configure Inverter Control",
    "perform-factory-reset": "Perform Factory Reset",
    "configuration-mode": "Configuration Mode",
    "enable-local-control": "Enable Local Control",
}
EVC_SELECT_VALUE_KEY = {
    "change-mode": "mode",
    "adjust-charge-power-limit": "limit",
    "set-session-energy-limit": "limit",
    "change-randomised-delay-duration": "delay",
    "set-plug-and-go": "enabled",
}

# The two commands Predbat-led charge control drives a charger between. They are commands
# rather than modes, so there is nothing to restore on release - see charger_control_release_one().
EVC_COMMAND_START = "start-charge"
EVC_COMMAND_STOP = "stop-charge"

# Where the EVC control switch is persisted, so an off survives a restart
EVC_STORAGE_MODULE = "gecloud"
EVC_CONTROL_STATE = "evc_control_state"
# A charger with no fresh data point for this long publishes its import power as unknown. GE Cloud is read in a 10 minute window
# and the last reading is kept when it returns none, so a charger that went offline mid-charge would otherwise keep
# reading as charging (car_charging_now) and hold the house battery until it came back.
EVC_DATA_STALE_MINUTES = 20

# Unsupported commands
EVC_BLACKLIST_COMMANDS = ["installation-mode", "perform-factory-reset", "rename-id-tag", "delete-id-tags", "change-randomised-delay-duration"]

TIMEOUT = 240
RETRIES = 10
RETRY_FACTOR = 1
MAX_THREADS = 2
MAX_START_TIME = 10 * 60


# GivEnergy setting read/write result codes. "retry" mirrors the API documentation's own
# "Potentially Successful?" column - a code marked False never clears on a repeat attempt, so
# retrying it only burns the retry budget and its backoff (issue #4896). "reason" is the label
# the failure is recorded under in the API metrics. -2 is documented as not potentially
# successful too, but an offline device does come back, so it stays retryable as it always was.
GE_SETTING_ERROR_CODES = {
    -1: {"retry": True, "reason": "device_timeout", "text": "the device did not respond before the request timed out"},
    -2: {"retry": True, "reason": "device_offline", "text": "the device is offline"},
    -3: {"retry": False, "reason": "device_not_found", "text": "the device does not exist or your account does not have access to it"},
    -4: {"retry": False, "reason": "validation_error", "text": "there were one or more validation errors"},
    -5: {"retry": True, "reason": "server_error", "text": "there was a server error"},
    -6: {"retry": True, "reason": "no_response", "text": "there was no response from the server the device was last connected to"},
    -7: {"retry": False, "reason": "inverter_locked", "text": "inverter locked - the device is currently locked and cannot be modified"},
}
GE_SETTING_RETRY_CODES = [code for code, info in GE_SETTING_ERROR_CODES.items() if info["retry"]]
# Codes that describe the device rather than the request: -2 offline, -6 no response from the comms
# server it was last connected to, -7 locked. Measured across Predbat Cloud over a day, a retry seconds
# later almost never cleared them (-6 never, -2 in 2% of retry bursts, -7 kept failing for hours), so
# retrying each setting 10 times and every write again each cycle only spent API calls - several
# thousand a day for one locked or offline inverter. One of these codes holds off that device's setting
# reads and writes, which then fail at once without a call, for DEVICE_HOLD_INITIAL_SECONDS, doubling
# up to DEVICE_HOLD_MAX_SECONDS while the device keeps answering with one. The first request after a
# hold is the probe, and any successful setting read or write clears it.
GE_DEVICE_HOLD_CODES = [-2, -6, -7]
DEVICE_HOLD_INITIAL_SECONDS = 5 * 60
DEVICE_HOLD_MAX_SECONDS = 30 * 60
# -1 (the device did not answer in time) does clear on a retry, nearly always by the third attempt, so it
# keeps its retries but stops after this many timeouts instead of using the whole RETRIES budget.
DEVICE_TIMEOUT_ATTEMPTS = 3
# The endpoints whose "value" carries a result code rather than a reading
GE_SETTING_ENDPOINTS = [GE_API_INVERTER_READ_SETTING, GE_API_INVERTER_WRITE_SETTING]

# The behaviour of the two GE Cloud inverter types, for the discovery record's `capabilities`: the
# seven INVERTER_DEF behaviour keys, valued as the "GEC" and "GEE" rows state them today
# (support_feedin_first is absent from both rows and defaults to False in inverter.py). Literal on
# purpose - reading the rows back would make the discovery completeness test prove nothing.
# The percentage charge rate registers, as their HA-style names carry them
GE_CHARGE_RATE_PERCENT_REGISTERS = ["inverter_charge_power_percentage", "charge_power_rate"]


def is_charge_rate_percent_register(ha_name):
    """Whether an HA-style register name is a percentage charge rate - "discharge_power_rate" contains "charge_power_rate" and is not one."""
    if "discharge_power_rate" in ha_name:
        return False
    return any(candidate in ha_name for candidate in GE_CHARGE_RATE_PERCENT_REGISTERS)


def charge_rate_grid_only(ha_names):
    """
    Whether a device with these HA-style register names can only limit charging from the grid.

    True for the 3-phase class (GIV-3HY): it has no Battery Pause and no battery charge power
    register, only the percentage charge rate, which limits AC (grid) charging and leaves PV
    charging the battery at full power. Freeze Export cannot be carried out there (#5082).
    """
    has_percent = any(is_charge_rate_percent_register(ha_name) for ha_name in ha_names)
    has_power = any("battery_charge_power" in ha_name for ha_name in ha_names)
    has_pause = any("pause_battery" in ha_name for ha_name in ha_names)
    return has_percent and not has_power and not has_pause


GE_CLOUD_CAPABILITIES = {
    "GEC": {
        "support_charge_freeze": True,
        "support_discharge_freeze": True,
        "support_feedin_first": False,
        "can_span_midnight": True,
        "charge_discharge_with_rate": False,
        "charge_control_immediate": False,
        "target_soc_used_for_discharge": False,
    },
    "GEE": GEE_CAPABILITIES,
}

# Settings async_automatic_config() binds that inverter.py replaces with a dummy entity for the type
# (the row's presence flag is False), so the discovery record leaves them out. Behind an EMS the
# battery inverters' own charge/discharge enables, pause and eco switches are never driven.
GE_CLOUD_DUMMIED_SETTINGS = {
    "GEC": frozenset(),
    "GEE": frozenset({"scheduled_charge_enable", "scheduled_discharge_enable", "pause_mode", "inverter_mode"}),
}

# Settings where the user's own apps.yaml value wins over the automatic configuration: what async_automatic_config()
# binds through set_arg_auto(..., overwrite=False), and what it passes the coordinator as keep_user_settings
GE_CLOUD_KEEP_USER_SETTINGS = ("inverter_mode", "export_limit")

# The per-inverter settings the previous automatic configuration wrote (_legacy_bindings()), less the kept and summed ones
# and inverter_type. It wrote each for every device, None where a device lacks the register, so discovery clears these at
# a slot whose record does not bind them (allow_automatic_config's reset_settings): a GivTCP template's entity for a
# control the device lacks does not stay bound. Every other setting keeps the user's own apps.yaml value, as before.
GE_CLOUD_RESET_SETTINGS = (
    "battery_power",
    "battery_rate_max",
    "battery_scaling",
    "battery_temperature",
    "charge_end_time",
    "charge_limit",
    "charge_limit_enable",
    "charge_rate",
    "charge_rate_percent",
    "charge_start_time",
    "discharge_end_time",
    "discharge_rate",
    "discharge_rate_percent",
    "discharge_start_time",
    "discharge_target_soc",
    "grid_power",
    "inverter_limit",
    "inverter_time",
    "load_power",
    "pause_end_time",
    "pause_mode",
    "pause_start_time",
    "reserve",
    "scheduled_charge_enable",
    "scheduled_discharge_enable",
    "soc_max",
    "soc_percent",
)

# Where the configuration the coordinator builds from the discovery records knowingly differs from the one
# _legacy_bindings() gives, with the reason. check_automatic_config() logs these at Info, never as a warning.
# Only differences a coordinator run really shows belong here (test_ge_cloud.py _test_known_differences_are_real):
# the percentage rate controls are bound per device by both, so they are not listed.
GE_CLOUD_FLEET_GATED = "the previous automatic configuration binds it for every device when any device has the register, discovery only for a device that has it (spec D10)"
GE_CLOUD_KNOWN_DIFFERENCES = {
    "pause_mode": GE_CLOUD_FLEET_GATED,
    "pause_start_time": GE_CLOUD_FLEET_GATED,
    "pause_end_time": GE_CLOUD_FLEET_GATED,
    "discharge_target_soc": GE_CLOUD_FLEET_GATED,
    "givtcp_rest": "the previous automatic configuration deletes the whole key, discovery never writes it (component startup and restart read it)",
}

# Why the review expects an invert setting the previous automatic configuration left unset to be all-False now. Not a
# GE_CLOUD_KNOWN_DIFFERENCES entry: the legacy plan never binds the invert settings, so the checker never compares them
GE_CLOUD_INVERT_UNSET = "discovery writes False for each slot whose record marks nothing inverted, where the previous automatic configuration left it unset; inverter.py reads both as False"

# Settings the old configuration deletes outright, so whatever another inverter's slot holds is a (known) difference
GE_CLOUD_DELETED_SETTINGS = frozenset({"givtcp_rest"})

# publish_registers() publishes every "date_format:H:i" register as a select whose options and state
# are HH:MM:SS
GE_CLOUD_TIME_SELECT_FORMAT = "HH:MM:SS"

# The format of the inverter_time sensor: publish_status() publishes the API's ISO timestamp
# ("2025-02-09T15:00:03Z") unchanged. The GEC/GEE rows keep "%H:%M:%S" for installs that do not use
# this component (spec D13), so the discovery record describes the sensor, not the row.
GE_CLOUD_CLOCK_FORMAT = "%Y-%m-%dT%H:%M:%S%z"

# The whole inverter configuration: what the command-line review prints and compares, old against new
GE_CLOUD_CONFIGURATION_SETTINGS = ("num_inverters", "inverter_type") + tuple(sorted(BINDING_SETTINGS | SITE_SETTINGS))


def status_fresh(status, now):
    """Whether a device's last status (async_get_inverter_status()) is fresh: its time no older than ONLINE_MAX_AGE before now; False when missing or unparsable."""
    if not isinstance(status, dict) or not isinstance(status.get("time"), str):
        return False
    try:
        stamp = datetime.fromisoformat(status["time"].replace("Z", "+00:00"))
    except ValueError:
        return False
    if stamp.tzinfo is None:
        return False
    return now - stamp <= ONLINE_MAX_AGE


def apply_legacy_bindings(bound, args, apps_yaml):
    """
    A copy of args with _legacy_bindings() output applied by the rules the previous automatic configuration wrote it with.

    A GE_CLOUD_KEEP_USER_SETTINGS setting is left alone where apps_yaml (the snapshot) sets it to something else,
    as set_arg_auto(..., overwrite=False) did; every other setting is written as set_arg() did, None deleting the
    key. Pure: neither args nor bound is changed.
    """
    result = copy.deepcopy(args or {})
    snapshot = apps_yaml or {}
    for setting, value in bound.items():
        if setting in GE_CLOUD_KEEP_USER_SETTINGS:
            raw_value = snapshot.get(setting)
            if raw_value is not None and raw_value != value:
                continue
        if value is None:
            result.pop(setting, None)
        else:
            result[setting] = copy.deepcopy(value)
    return result


def _review_value(value):
    """A configuration value as the review compares it: trailing None entries dropped, and absent, None or all-None all None."""
    if isinstance(value, (list, tuple)):
        value = list(value)
        while value and value[-1] is None:
            value.pop()
        return value or None
    return value


def discovery_review_lines(report, bindings, args, legacy_args, checker_lines=(), hybrid=None):
    """
    The command-line review of one discovery configuration, as a list of lines. Pure.

    report is GE Cloud's discovery report, bindings the coordinator's last bindings, args the configuration it
    left, legacy_args apply_legacy_bindings() of the same starting args, checker_lines what
    check_automatic_config() logged and hybrid the coordinator's hybrid_decision() - a (value, device_ids) pair,
    None when there is none. Six sections: the inverter records, the bindings slot by slot, the final inverter
    configuration, the site settings discovery decides (inverter_hybrid on, off or unchanged, with the device_ids
    that decide it), the settings where the old and new configurations differ (a known difference, a setting the
    inverter type dummies, or an invert setting left unset before and all-False now is marked expected) and the
    checker's lines.
    """
    args = args or {}
    legacy_args = legacy_args or {}
    lines = ["GE Cloud inverter records:"]
    records = (report or {}).get("inverters", [])
    for record in records:
        serials = record.get("serials") or [(record.get("hardware_ids") or {}).get("serial")]
        lines.append("  {} inverter_type={} composition={} serials={}".format(record.get("device_id"), record.get("inverter_type") or "-", record.get("composition") or "-", ", ".join(str(serial) for serial in serials if serial)))
        for name, descriptor in sorted((record.get("entities") or {}).items()):
            lines.append("    {}: {}".format(name, descriptor.get("entity_id", descriptor.get("value")) if isinstance(descriptor, dict) else descriptor))
    if not records:
        lines.append("  (none)")

    lines.append("Bindings:")
    entries = (bindings or {}).get("inverters", [])
    for entry in entries:
        lines.append("  slot {} origin={} source={} device_id={} inverter_type={}".format(entry.get("slot"), entry.get("origin"), entry.get("source") or "-", entry.get("device_id") or "-", entry.get("inverter_type") or "-"))
    if not entries:
        lines.append("  (none)")

    lines.append("Inverter configuration:")
    lines.append("  num_inverters: {}".format(args.get("num_inverters")))
    lines.append("  inverter_type: {}".format(args.get("inverter_type")))
    for setting in sorted(BINDING_SETTINGS | SITE_SETTINGS):
        if args.get(setting) is not None:
            lines.append("  {}: {}".format(setting, args[setting]))

    lines.append("Site settings:")
    value, device_ids = hybrid if hybrid else (None, [])
    if value is None:
        lines.append("  inverter_hybrid: unchanged (no automatic inverter record says whether it is hybrid)")
    else:
        lines.append("  inverter_hybrid: {} ({})".format("on" if value else "off", ", ".join(str(device_id) for device_id in device_ids)))

    lines.append("Old against new:")
    types = set()
    for value in (legacy_args.get("inverter_type"), args.get("inverter_type")):
        types.update(entry for entry in (value if isinstance(value, (list, tuple)) else [value]) if isinstance(entry, str))
    differences = 0
    for setting in GE_CLOUD_CONFIGURATION_SETTINGS:
        old, new = _review_value(legacy_args.get(setting)), _review_value(args.get(setting))
        if old == new:
            continue
        differences += 1
        dummied = sorted(inverter_type for inverter_type in types if setting in GE_CLOUD_DUMMIED_SETTINGS.get(inverter_type, ()))
        if setting in GE_CLOUD_KNOWN_DIFFERENCES:
            note = "expected: {}".format(GE_CLOUD_KNOWN_DIFFERENCES[setting])
        elif setting in INVERT_SETTINGS and old is None and all(entry is False or entry is None for entry in (new if isinstance(new, list) else [new])):
            note = "expected: {}".format(GE_CLOUD_INVERT_UNSET)
        elif dummied:
            note = "expected: inverter.py replaces it with a dummy for {}".format(", ".join(dummied))
        else:
            note = "UNEXPECTED"
        lines.append("  {}: old {!r} new {!r} ({})".format(setting, old, new, note))
    if not differences:
        lines.append("  no difference")

    lines.append("Checker:")
    lines.extend("  " + line for line in checker_lines)
    if not checker_lines:
        lines.append("  (no line logged)")
    return lines


def ge_code_message(data, code):
    """Describe a GivEnergy result code, preferring the plain-English message the API returned."""
    message = data.get("message", None) if isinstance(data, dict) else None
    if not message:
        info = GE_SETTING_ERROR_CODES.get(code, None)
        message = info["text"] if info else "unknown error"
    return message


def classify_ge_failure(data, endpoint=None):
    """Classify a response body that reports a device-level failure.

    GivEnergy reports these with HTTP 200, either flagging the body with success=false or just
    returning a negative result code in "value" alongside a plain-English "message" (for example
    -7 "Inverter Locked"); the setting endpoints use both shapes. Returns None when the body
    reports no failure, otherwise a dict holding the code, its message, the metrics reason and
    whether the code is worth retrying.
    """
    if not isinstance(data, dict):
        return None
    code = data.get("value", None)
    if not isinstance(code, int) or isinstance(code, bool):
        code = None
    known = GE_SETTING_ERROR_CODES.get(code, None) if code is not None else None
    # A bare code only means failure on the setting endpoints, where the table applies -
    # anywhere else a negative "value" could be a genuine reading
    if data.get("success", True) and not (known and endpoint in GE_SETTING_ENDPOINTS):
        return None
    # An unrecognised failure keeps the caller's existing retry behaviour rather than giving up
    reason = known["reason"] if known else "api_error"
    retry = known["retry"] if known else True
    return {"code": code, "message": ge_code_message(data, code), "reason": reason, "retry": retry}


def register_ids_to_int(registers):
    """
    A device's registers with their ids back as the integers the GE Cloud API uses.

    The settings are stored as JSON, which can only hold string keys, so a restored "17" would
    never match the API's register id 17: the control registers would never be read again, and
    a full read would add a second entry beside each one rather than replace it.
    """
    if not isinstance(registers, dict):
        return {}
    result = {}
    for key, register in registers.items():
        try:
            result[int(key)] = register
        except (TypeError, ValueError):
            result[key] = register
    return result


def format_ge_endpoint(endpoint, serial="", setting_id="", uuid="", meter_ids="", start_time="", end_time="", command=""):
    """Fill an endpoint template's placeholders, giving the request path that is sent and logged (#5777)."""
    return endpoint.format(inverter_serial_number=serial, setting_id=setting_id, uuid=uuid, start_time=start_time, end_time=end_time, meter_ids=meter_ids, command=command)


class EVCCommandFailed(Exception):
    """An EV charger command GivEnergy Cloud refused or never confirmed.

    async_send_evc_command() reports failure by returning None; charger control raises this
    instead so the command is not recorded as done and is tried again next cycle.
    """


class GECloudTerminalError(Exception):
    """Raised when the GE Cloud API reports a failure that no retry can clear.

    Only codes GivEnergy documents as never succeeding on a repeat attempt (-3, -4 and -7) are
    raised. A retryable failure (-1, -2, -5, -6) is recorded but its body is handed back to the
    caller, so a caller that catches this can give up immediately without re-checking the code.
    """

    def __init__(self, code, message, reason, quiet=False):
        """Record the GivEnergy result code, its message and the metrics failure reason.

        quiet marks a failure already reported elsewhere, so the caller need not log it again.
        """
        super().__init__(message)
        self.code = code
        self.message = message
        self.reason = reason
        self.quiet = quiet


def status_poll_seconds_from(minutes, log):
    """The status poll interval in seconds for ge_cloud_status_poll_minutes, or STATUS_POLL_SECONDS when unset.

    The interval must divide a 30-minute slot (STATUS_POLL_MINUTES_ALLOWED), so a poll falls just before
    every slot boundary. Any other number is logged and the next allowed interval up used (30 at most), as a
    value set to save API calls should not fall back to the costlier default; anything else uses the default.
    """
    if minutes is None:
        return STATUS_POLL_SECONDS
    try:
        value = float(minutes)
    except (TypeError, ValueError):
        value = None
    if value is not None and value in STATUS_POLL_MINUTES_ALLOWED:
        return int(value) * 60
    if value is None or math.isnan(value):
        used = STATUS_POLL_SECONDS // 60
    else:
        used = next((item for item in STATUS_POLL_MINUTES_ALLOWED if item >= value), STATUS_POLL_MINUTES_ALLOWED[-1])
    log("GECloud: Warn: ge_cloud_status_poll_minutes must be one of {} - got {}, using {}".format(", ".join(str(item) for item in STATUS_POLL_MINUTES_ALLOWED), minutes, used))
    return used * 60


def response_retry_after(response):
    """The Retry-After header of an HTTP 429 response, or None."""
    return response.headers.get("Retry-After") if response.status == 429 else None


def last_clock_mark(now, interval_minutes, offset_minutes):
    """The latest time at or before now whose minute of the day is offset_minutes past a multiple of interval_minutes, to the minute."""
    minute_of_day = now.hour * 60 + now.minute
    mark_minute = ((minute_of_day - offset_minutes) // interval_minutes) * interval_minutes + offset_minutes
    return now.replace(second=0, microsecond=0) - timedelta(minutes=minute_of_day - mark_minute)


def allowance_hold_until(now, message):
    """
    When to call GivEnergy again after an HTTP 429 with this message, or None to treat it as a burst limit.

    A message saying the daily allowance is used up holds until the reset at midnight UK time, plus a random
    minute up to RATE_LIMIT_RESET_SPREAD_SECONDS so every Predbat on the allowance does not call at once - unless
    it came in the first RATE_LIMIT_AFTER_RESET_SECONDS after a reset (a clock a little out, or GivEnergy resetting
    late), when holding to the next midnight would cost a whole day.
    """
    if not isinstance(message, str) or RATE_LIMIT_ALLOWANCE_TEXT not in message.lower():
        return None
    if (now - last_allowance_reset(now)).total_seconds() < RATE_LIMIT_AFTER_RESET_SECONDS:
        return None
    return next_allowance_reset(now) + timedelta(seconds=random.randint(60, RATE_LIMIT_RESET_SPREAD_SECONDS))


def last_allowance_reset(now):
    """The last midnight in GivEnergy's reset timezone (RATE_LIMIT_RESET_TZ) at or before now, as a UTC datetime."""
    tz = pytz.timezone(RATE_LIMIT_RESET_TZ)
    local = now.astimezone(tz)
    return tz.localize(datetime(local.year, local.month, local.day)).astimezone(timezone.utc)


def next_allowance_reset(now):
    """The next midnight in GivEnergy's reset timezone (RATE_LIMIT_RESET_TZ) after now, as a UTC datetime.

    Built from the next calendar date rather than by adding 24 hours, so the 23 and 25-hour days at the clock changes are right.
    """
    tz = pytz.timezone(RATE_LIMIT_RESET_TZ)
    local = now.astimezone(tz)
    return tz.localize(datetime(local.year, local.month, local.day) + timedelta(days=1)).astimezone(timezone.utc)


def saved_time(value):
    """A time read back from storage as a timezone-aware datetime, or None when it is missing or unusable."""
    try:
        stamp = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return stamp if stamp.tzinfo is not None else None


def saved_devices_valid(devices):
    """Whether a device list read back from storage has the shape async_get_devices() returns, so start-up can rely on it."""
    if not isinstance(devices, dict):
        return False
    for key in ("battery", "pv"):
        if not isinstance(devices.get(key), list) or not all(isinstance(serial, str) for serial in devices[key]):
            return False
    for key in ("ems", "gateway"):
        if key not in devices or not (devices[key] is None or isinstance(devices[key], str)):
            return False
    return all(isinstance(devices.get(key), dict) for key in ("battery_meters", "site_ids"))


class GECloudRateLimited(GECloudTerminalError):
    """Raised for an HTTP 429 from GivEnergy, and for every call made while the hold-off after one runs.

    It is terminal so every retry loop gives up at once rather than spending its retries on calls that
    will be refused. The 429 that starts or extends a hold is logged where it is received; a call
    stopped by a running hold makes no request and is raised quiet.
    """


class GEHistoryAuthFailure:
    """Explicit GECloudData.get_ge_url() result for a partner (OAuth) history read that cannot be authorised.

    Returned in place of the page data, so download_ge_data() can tell it apart from both a valid
    empty page ([]) and the "no data for today yet" result (None), abandon the batch and keep the last
    good history. reason is the sanitised cause for logs and the health message; it never holds a token.
    """

    def __init__(self, reason):
        """Record why the history read could not be authorised."""
        self.reason = reason


attribute_table = {
    "time": {"friendly_name": "Time", "icon": "mdi:clock", "unit_of_measurement": "Time", "state_class": "timestamp"},
    "status": {"friendly_name": "Status", "icon": "mdi:alert", "unit_of_measurement": "Status"},
    "solar_power": {"friendly_name": "Solar Power", "icon": "mdi:solar-power", "unit_of_measurement": "W", "device_class": "power"},
    "consumption_power": {"friendly_name": "Consumption", "icon": "mdi:flash", "unit_of_measurement": "W", "device_class": "power"},
    "battery_power": {"friendly_name": "Battery Power", "icon": "mdi:battery", "unit_of_measurement": "W", "device_class": "power"},
    "battery_percent": {"friendly_name": "Battery Percent", "icon": "mdi:battery", "unit_of_measurement": "%", "device_class": "battery"},
    "battery_temperature": {"friendly_name": "Battery Temperature", "icon": "mdi:thermometer", "unit_of_measurement": "°C", "device_class": "temperature"},
    "inverter_temperature": {"friendly_name": "Inverter Temperature", "icon": "mdi:thermometer", "unit_of_measurement": "°C", "device_class": "temperature"},
    "inverter_power": {"friendly_name": "Inverter Power", "icon": "mdi:flash", "unit_of_measurement": "W", "device_class": "power"},
    "inverter_voltage": {"friendly_name": "Inverter Voltage", "icon": "mdi:flash", "unit_of_measurement": "V", "device_class": "voltage"},
    "inverter_frequency": {"friendly_name": "Inverter Frequency", "icon": "mdi:flash", "unit_of_measurement": "Hz", "device_class": "frequency"},
    "grid_power": {"friendly_name": "Grid Power", "icon": "mdi:transmission-tower", "unit_of_measurement": "W", "device_class": "power"},
    "grid_voltage": {"friendly_name": "Grid Voltage", "icon": "mdi:transmission-tower", "unit_of_measurement": "V", "device_class": "voltage"},
    "grid_current": {"friendly_name": "Grid Current", "icon": "mdi:transmission-tower", "unit_of_measurement": "A", "device_class": "current"},
    "grid_frequency": {"friendly_name": "Grid Frequency", "icon": "mdi:transmission-tower", "unit_of_measurement": "Hz", "device_class": "frequency"},
    "solar_today": {"friendly_name": "Solar Today", "icon": "mdi:solar-power", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    "consumption_today": {"friendly_name": "Consumption Today", "icon": "mdi:flash", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    "battery_charge_today": {"friendly_name": "Battery Charge Today", "icon": "mdi:battery", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    "battery_discharge_today": {"friendly_name": "Battery Discharge Today", "icon": "mdi:battery", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    "grid_import_today": {"friendly_name": "Grid Import Today", "icon": "mdi:transmission-tower", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    "grid_export_today": {"friendly_name": "Grid Export Today", "icon": "mdi:transmission-tower", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    "solar_total": {"friendly_name": "Solar Total", "icon": "mdi:solar-power", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    "consumption_total": {"friendly_name": "Consumption Total", "icon": "mdi:flash", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    "consumption_derived_today": {"friendly_name": "Consumption Today (Energy Balance)", "icon": "mdi:flash", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    "battery_charge_total": {"friendly_name": "Battery Charge Total", "icon": "mdi:battery", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    "battery_discharge_total": {"friendly_name": "Battery Discharge Total", "icon": "mdi:battery", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    "grid_import_total": {"friendly_name": "Grid Import Total", "icon": "mdi:transmission-tower", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    "grid_export_total": {"friendly_name": "Grid Export Total", "icon": "mdi:transmission-tower", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    "max_charge_rate": {"friendly_name": "Max Charge Rate", "icon": "mdi:battery", "unit_of_measurement": "W", "device_class": "power"},
    "max_inverter_rate": {"friendly_name": "Max Inverter Rate", "icon": "mdi:flash", "unit_of_measurement": "W", "device_class": "power"},
    "export_limit": {"friendly_name": "Export Limit", "icon": "mdi:transmission-tower-export", "unit_of_measurement": "W", "device_class": "power"},
    "battery_size": {"friendly_name": "Battery Size", "icon": "mdi:battery", "unit_of_measurement": "kWh", "device_class": "energy"},
    "battery_dod": {"friendly_name": "Battery Depth of Discharge", "icon": "mdi:battery", "unit_of_measurement": "*", "device_class": "battery"},
    "battery_soh": {"friendly_name": "Battery State of Health", "icon": "mdi:battery", "unit_of_measurement": "*", "device_class": "battery"},
    "battery_dod_soh": {"friendly_name": "Battery Depth of Discharge Adjusted for State of Health", "icon": "mdi:battery", "unit_of_measurement": "*", "device_class": "battery"},
    "model": {"friendly_name": "Model", "icon": "mdi:information", "unit_of_measurement": None},
    "account": {"friendly_name": "GE Cloud Account", "icon": "mdi:account", "unit_of_measurement": None},
    "timezone": {"friendly_name": "GE Cloud Account Timezone", "icon": "mdi:map-clock", "unit_of_measurement": None},
}

BASE_TIME = datetime.strptime("00:00", "%H:%M")
OPTIONS_TIME = [((BASE_TIME + timedelta(seconds=minute * 60)).strftime("%H:%M")) for minute in range(0, 24 * 60, 1)]
OPTIONS_TIME_FULL = [((BASE_TIME + timedelta(seconds=minute * 60)).strftime("%H:%M") + ":00") for minute in range(0, 24 * 60, 1)]


def regname_to_ha(name):
    """
    Convert register name to HA style
    """
    name = name.lower().replace(" ", "_").replace("%", "percent").replace("-", "_")
    return name


def register_switch_on(value):
    """
    Is a switch register value on, read the same way publish_registers() reads it for the HA entity
    """
    if isinstance(value, bool):
        return value
    return isinstance(value, str) and value in ["on", "true", "True"]


def register_exact_value(validation_rules):
    """
    The only value a register accepts, from an "exact:<value>" validation rule, or None when it has none
    """
    for validation_rule in validation_rules or []:
        if isinstance(validation_rule, str) and validation_rule.startswith("exact:"):
            return validation_rule.split(":", 1)[1]
    return None


def register_min_value(validation_rules):
    """
    The least value a register accepts, from a "between:<min>,<max>" validation rule, or None when it has none
    """
    for validation_rule in validation_rules or []:
        if isinstance(validation_rule, str) and validation_rule.startswith("between:"):
            try:
                return float(validation_rule.split(":", 1)[1].split(",")[0])
            except ValueError:
                return None
    return None


VALIDATION_OPTIONS_PREFIX = "Value must be one of:"


def parse_validation_options(validation):
    """
    Return the option labels from a 'Value must be one of: (a, b, c)' validation string, or None when it cannot be parsed
    """
    if not isinstance(validation, str) or not validation.startswith(VALIDATION_OPTIONS_PREFIX) or "(" not in validation:
        return None
    # Split on the first '(' and drop only the final ')' so option labels that contain brackets survive intact
    post = validation.split("(", 1)[1]
    post = post.rsplit(")", 1)[0]
    if not post.strip():
        return None
    # Split only on commas outside brackets so a label such as 'Pause (Battery, Grid)' stays whole
    options = []
    label = ""
    depth = 0
    for char in post:
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(depth - 1, 0)
        elif char == "," and depth == 0:
            options.append(label)
            label = ""
            continue
        label += char
    options.append(label)
    return [option[1:] if index > 0 and option.startswith(" ") else option for index, option in enumerate(options)]


def normalise_register_time(value):
    """
    Return a register time value as an HH:MM string, or None when it is not a time
    """
    if not isinstance(value, str):
        return None
    parts = value.strip().split(":")
    if len(parts) < 2:
        return None
    try:
        return "{:02d}:{:02d}".format(int(parts[0]), int(parts[1]))
    except ValueError:
        return None


def ems_today_counters(today):
    """
    The daily counters an EMS meter's 'today' section reports, keyed import, export, solar, discharge and
    charge, or None when the section has no grid counters to balance. A counter it leaves out counts as 0.
    """
    if not isinstance(today, dict) or not isinstance(today.get("grid"), dict):
        return None
    grid = today["grid"]
    battery = today.get("battery") if isinstance(today.get("battery"), dict) else {}
    values = {"import": grid.get("import"), "export": grid.get("export"), "solar": today.get("solar"), "discharge": battery.get("discharge"), "charge": battery.get("charge")}
    counters = {}
    for name, value in values.items():
        try:
            counters[name] = float(value) if value is not None else 0.0
        except (TypeError, ValueError):
            return None
    return counters


def find_ems_slot_repairs(registers, ems=False):
    """
    Return the slot 1 window registers that do not span the whole day, keyed by register key, as
    (HA name, current value, the value that spans the day): a battery inverter's own charge/DC discharge
    slot 1, or with ems=True the EMS's own discharge slot 1
    """
    repairs = {}
    for key in registers:
        entry = registers[key]
        if not isinstance(entry, dict):
            continue
        ha_name = regname_to_ha(entry.get("name", None) or "")
        value = normalise_register_time(entry.get("value", None))
        if value is None:
            continue
        if ems:
            expected = EMS_DISCHARGE_SLOT_1.get(ha_name)
            if expected is not None and value != expected:
                repairs[key] = (ha_name, value, expected)
            continue
        for family in EMS_SLOT_FAMILIES:
            if "{}_start_time".format(family) in ha_name:
                expected = EMS_SLOT_FULL_DAY_START
            elif "{}_end_time".format(family) in ha_name:
                expected = EMS_SLOT_FULL_DAY_END
            else:
                continue
            if value != expected:
                repairs[key] = (ha_name, value, expected)
    return repairs


def find_ems_slot_overrides(registers):
    """
    Return the slot 1 charge/DC discharge window registers that do not span the whole day, keyed by HA name
    """
    return {ha_name: value for ha_name, value, _ in find_ems_slot_repairs(registers).values()}


def find_ems_spare_slots(registers):
    """
    Return the EMS's charge, discharge and export slots 2-4 that are not off (00:00-00:00), keyed (kind, slot), each as
    ((start register key, start time), (end register key, end time)). A slot with either time not read is left out.
    """
    times = {}
    for key, entry in registers.items():
        if isinstance(entry, dict):
            value = normalise_register_time(entry.get("value", None))
            if value is not None:
                times[regname_to_ha(entry.get("name", None) or "")] = (key, value)
    slots = {}
    for kind in EMS_SPARE_SLOT_KINDS:
        for slot in EMS_SPARE_SLOTS:
            window = tuple(times.get("{}_{}_time_slot_{}".format(kind, end, slot)) for end in ("start", "end"))
            if all(window) and any(value != EMS_SLOT_OFF for _, value in window):
                slots[(kind, slot)] = window
    return slots


def ems_slot_off_end_first(start, end, now):
    """
    Whether to write a slot's end before its start when turning it off, all as HH:MM in the register's own timezone.

    Between the two writes the slot runs from start to midnight (end written) or from midnight to end (start written).
    Prefer the one that does not contain now, then the shorter.
    """
    start, end, now = (int(value[:2]) * 60 + int(value[3:5]) for value in (start, end, now))
    return (now >= start, 24 * 60 - start) <= (now < end, end)


def ems_discharge_slot_whole_day(registers):
    """
    Whether the EMS's own discharge slot 1 is reported and spans the whole day
    """
    names = {regname_to_ha(entry.get("name", None) or "") for entry in registers.values() if isinstance(entry, dict) and normalise_register_time(entry.get("value", None)) is not None}
    return names.issuperset(EMS_DISCHARGE_SLOT_1) and not find_ems_slot_repairs(registers, ems=True)


def find_ems_leaf_setting_repairs(registers):
    """
    Return a battery inverter's registers that are not what it is held at under an EMS (EMS_LEAF_SETTINGS), keyed by
    register key, as (HA name, current value, the value it is held at). A register with no value is left out.
    """
    repairs = {}
    for key in registers:
        entry = registers[key]
        if not isinstance(entry, dict):
            continue
        ha_name = regname_to_ha(entry.get("name", None) or "")
        if ha_name not in EMS_LEAF_SETTINGS:
            continue
        value = entry.get("value", None)
        if value is None:
            continue
        expected = EMS_LEAF_SETTINGS[ha_name]
        if isinstance(expected, bool):
            if register_switch_on(value) != expected:
                repairs[key] = (ha_name, value, expected)
        else:
            try:
                same = float(value) == expected
            except (TypeError, ValueError):
                same = False
            if not same:
                repairs[key] = (ha_name, value, expected)
    return repairs


def coerce_watts(value):
    """Return a non-negative power in watts taken from an API value, or None when it is not one."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except (TypeError, ValueError):
            return None
    if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return float(value)


def parse_site_export_limit(limits):
    """
    Read a site's enforced grid export power limit, in watts, from the GivEnergy site metadata.

    The published API schema says a site carries import/export limits but not how one is
    encoded, so every shape GivEnergy plausibly returns is accepted - a bare number, a numeric
    string, or a nested object - and anything else is reported as not understood rather than
    guessed at, leaving the configured/default limit in place.

    The object's "enabled" flag separates an enforced curtailment from a merely declared
    connection capacity, and only an enforced one is applied - confirmed across a fleet survey.
    A site reports its supply rating the same way it reports a limit, so
    {"import": {"enabled": False, "power": {"watts": 46000, "amps": 200}},
     "export": {"enabled": True, "power": {"watts": 4500, "amps": 19.6}}} is a 200A supply whose
    export really is curtailed to 4.5kW, while a disabled export at 6kW is the connection's
    declared capacity and no restriction on Predbat. A site with no limit at all reports a null
    import/export, which is what the published examples show.

    An enforced zero is a real zero-export connection and is applied as one.

    Returns:
        A (watts, reason) tuple. watts is a float when an enforced limit was found and None
        otherwise, with reason saying why for the log.
    """
    if not isinstance(limits, dict):
        return None, "the site data carries no limits"

    export = limits.get("export", None)
    if export is None:
        return None, "the site has no export limit"

    if isinstance(export, dict):
        enabled = export.get("enabled", True)
        if isinstance(enabled, str):
            enabled = enabled.strip().lower() not in ("false", "0", "no", "off", "")
        if not enabled:
            return None, "the site export limit is not enforced, so it states the connection capacity rather than a curtailment"
        power = export.get("power", None)
        candidates = [power.get("watts", None), power.get("value", None)] if isinstance(power, dict) else [power]
        candidates += [export.get("watts", None), export.get("value", None), export.get("limit", None)]
    else:
        candidates = [export]

    for candidate in candidates:
        watts = coerce_watts(candidate)
        if watts is not None:
            return watts, ""
    return None, "the site export limit {} was not understood".format(export)


def merge_non_null(fresh, previous):
    """
    Overlay a fresh API reading onto the previous one, ignoring null leaves.

    GE Cloud (notably on Gateway devices) intermittently answers with HTTP 200 and a well-formed
    envelope whose leaf values are explicitly null. Those nulls mean "no fresh datalog sample this
    poll", not "zero" - coercing them to 0 is indistinguishable from a real idle inverter or a flat
    battery, and passing None through poisons every downstream consumer.

    A null leaf keeps the last good value for that field. With no previous reading to fall back on
    the null is kept as None rather than dropped, so the field carries on reporting "no value" as it
    does today instead of a fabricated zero (dropping the key would let a .get(field, 0) default
    invent one).
    """
    if fresh is None:
        return previous
    if not isinstance(fresh, dict):
        return fresh
    merged = dict(previous) if isinstance(previous, dict) else {}
    for key, value in fresh.items():
        if value is None:
            if key not in merged:
                # Never had a good reading for this field - report no value rather than a fake zero
                merged[key] = None
            continue
        merged[key] = merge_non_null(value, merged.get(key))
    return merged


class GECloudDirect(ComponentBase, CarChargerControl, OAuthMixin, EMSLoadReset):
    """
    GivEnergy Cloud Direct API interface
    """

    EMS_LOAD_STORAGE_MODULE = "gecloud"
    EMS_LOAD_LOG_NAME = "GECloud"

    # GivEnergy refusing calls (HTTP 429) ends a charger control cycle at once rather than being retried per step
    charger_control_fatal_errors = (GECloudRateLimited,)

    # GivEnergy's cloud applies a write some seconds after accepting it; the GEC and GEE rows wait 10
    WRITE_AND_POLL_SLEEP = 10

    def initialize(self, ge_cloud_direct, api_key, automatic, automatic_evc=False, evc_control=False, inverter_control=True, evc_direct=False, poll_settings=False, status_poll_minutes=None, auth_method=None, token_expires_at=None, token_hash=None):
        """Initialise the GE Cloud Direct component"""
        self.api_key = api_key
        self._init_oauth(auth_method, api_key, token_expires_at if api_key else None, "givenergy_cloud")
        self.token_hash = token_hash or ""
        # ge_cloud_poll_settings: read every register every 10 minutes, as before register reads were budgeted
        self.poll_settings = bool(poll_settings)
        # ge_cloud_status_poll_minutes: how often status, meter and EV charger data are polled
        self.status_poll_seconds = status_poll_seconds_from(status_poll_minutes, self.log)
        self.last_status_poll = None
        self.last_charger_tick = None
        # {device: (status time string, when it was first seen)}, to carry the inverter clock forward between polls
        self.status_time_seen = {}
        # {device: the clock reading last written to its _time sensor}, so publish_status_time_carried() does not write an unchanged one again
        self.status_time_carried_published = {}
        # {device: seconds of 429 holds since its clock reading was seen, already over}, see status_time_hold_seconds()
        self.status_time_held = {}
        # {device: time} the latest complete load reading (a new status and a fresh meter) was taken, see note_load_reading()
        self.load_read_at = {}
        # {device: whether its latest meter call brought a new house load reading}, see meter_has_load_reading()
        self.meter_new = {}
        # {uuid: time} of the last EV charger status poll and the last command sent, see evc_status_current()
        self.evc_status_polled_at = {}
        self.evc_command_at = {}
        # The hold-off on every API call after an HTTP 429 - see RATE_LIMIT_INITIAL_SECONDS
        self.rate_limit_until = None
        self.rate_limit_seconds = 0
        self.rate_limit_since = None
        self.rate_limit_reported = False
        # Whether the hold running (or just over) is the daily allowance one, see start_rate_limit_hold()
        self.rate_limit_allowance = False
        # The last burst hold and until when a 429 carries on from it, see RATE_LIMIT_COOLDOWN_SECONDS
        self.rate_limit_cooldown_until = None
        self.rate_limit_cooldown_seconds = 0
        # The status text last reported for the hold, so a restart part-way through it can report it again
        self.rate_limit_status = None
        self.rate_limit_restored = False
        # Calls refused or held off after an HTTP 429, so a pass of reads can tell whether any was lost
        self.rate_limit_refusals = 0
        # Reads that gave up without data (refused, or failed after their retries), so a pass can tell whether one failed
        self.failed_reads = 0
        # A device refresh that fell due during a 429 hold, made once the hold is over; one whose read failed
        # for another reason is tried again at device_refresh_retry_at
        self.device_refresh_pending = False
        self.device_refresh_retry_at = None
        self.automatic = automatic
        # Each role has a monitor switch and a control switch, so neither has to know about the other.
        # Inverter: ge_cloud_direct monitors it, ge_cloud_inverter_control also lets Predbat control it -
        # wire it up with ge_cloud_automatic and write its default settings. Off, a change the user makes
        # to one of its entities is still sent; Predbat just adds no write of its own.
        # EV charger: ge_cloud_direct or ge_cloud_evc_direct monitors it, ge_cloud_evc_control drives it.
        # ge_cloud_evc_direct alone is for a site whose inverter is run by something else (GivTCP, the
        # GivEnergy app): the inverters are then never read, written or reported.
        self.inverter_monitor = bool(ge_cloud_direct)
        self.inverter_control = bool(inverter_control) and self.inverter_monitor
        # evc_direct needs nothing further here: it is one of the settings that start this component at all
        # Kept apart from automatic, which existing users already have on: wiring the
        # chargers into the car planning registers a car and moves num_cars, so it has to
        # be something a user turns on rather than something an upgrade does to them.
        self.automatic_evc = automatic_evc
        self.evc_control = parse_control_setting(evc_control)
        # Remembering what each charger was last asked to do means a poll that changes nothing
        # sends nothing - every command goes through async_send_evc_command's retry loop.
        self.charger_control_setup("GECloud", "EV charger", EVC_STORAGE_MODULE, EVC_CONTROL_STATE, "evc_control_enabled", control=self.evc_control, switch_prefix="gecloud", control_setting="ge_cloud_evc_control")
        self.register_list = {}
        self.settings = {}
        self.status = {}
        self.live_display_samples = {}  # unmerged measured samples, never sensor defaults
        self.meter = {}
        self.info = {}
        self.register_entity_map = {}
        self.long_poll_active = False
        self.pending_writes = {}
        # {device: set(setting ids)} whose last read failed, so the cached value was kept but may not be what
        # the inverter holds; rewrite_unconfirmed_settings() writes a control register's cached value back
        self.unconfirmed_settings = {}
        self.evc_device = {}
        self.evc_data = {}
        self.evc_data_fresh = {}
        self.evc_sessions = {}
        self.evc_status_unknown = set()
        self.evc_start_skipped = set()
        self.api_fatal = False
        self.api_auth_failed = False
        self.auth_denied_reported = False
        # Battery inverters already reported as overriding the EMS, so a standing misconfiguration
        # raises the Predbat status once rather than on every settings refresh
        self.ems_slot_warned = set()
        # {device: {register key: {"until": datetime, "seconds": int}}} for slot 1 repair writes that failed, so
        # a register GivEnergy keeps refusing is retried with a growing backoff rather than on every settings cycle
        self.ems_repair_backoff = {}
        # {EMS: {(kind, slot): {"until": datetime, "seconds": int}}}, the same for a spare slot that could not be turned off
        self.ems_spare_slot_hold = {}
        # {device: when its GivEnergy status was first seen at Error}, cleared once the status leaves Error, kept in storage
        self.inverter_error_since = {}
        self.inverter_error_restored = False
        # (device, key) registers whose option validation text could not be parsed, so the warning is logged once
        self.validation_parse_warned = set()
        # Hybrid model names whose inverter rating could not be parsed, so the fallback warning is logged once
        self.model_rate_warned = set()
        self.devices_dict = {}
        self.device_list = []
        self.ems_device = None
        # Per EMS device, the daily counters behind its energy-balance load and the state of the midnight reset
        self.ems_load_state = {}
        self.gateway_device = None
        self.evc_devices_dict = {}
        self.evc_device_list = []
        self.settings_from_cache = False
        # When the device list was last read, or None when it must be read again at the next start-up rather than started from
        self.device_list_read_at = None
        # Whether the EV charger list has been read (or restored) - one whose read failed is not saved as having no chargers
        self.evc_list_read = False
        # {file name: what storage holds}, so save_restart_state() writes only what has changed
        self.saved_state = {}
        # Fingerprints of the credentials used by this process, see credential_fingerprints()
        self.credentials_seen = set()
        # When each device's info was last fetched
        self.info_stamp = {}
        # When each device's registers were last read in full and last read for control, {device: {"full": dt, "control": dt}}
        self.settings_read_stamps = {}
        # Why the registers being read now are being read, for the log
        self.settings_read_reason = ""
        # Set when something calls for the control registers to be read before the 12 hour cadence
        self.control_reread_reason = None
        self.control_failures_seen = None
        self.control_failure_reread_stamp = None
        # Set with control_reread_reason when Predbat has just left read only, for the eco check after the read
        self.control_reread_left_read_only = False
        # When to re-read once more if a control failure is still failing
        self.control_failure_follow_up_at = None
        self.read_only_seen = None
        self.default_options_stamp = None
        # Devices found by the periodic device check still waiting for their default options, kept across
        # cycles so a device found while read only is set up once read only ends
        self.pending_default_options = set()
        # Every line check_automatic_config() has logged, so each is logged once for the life of the process
        self.automatic_check_logged = set()
        # Whether async_automatic_config() has warned that there is no discovery coordinator to configure the inverters
        self.automatic_unavailable_warned = False
        self.no_coordinator_warned = False
        # Whether the discovery coordinator has accepted the EV chargers
        self.evc_opted_in = False

        # Customer account details, including the timezone the inverter register times are expressed in
        self.account = {}
        self.account_timezone = None
        self.account_timezone_name = None
        self.account_stamp = None
        self.account_fetch_stamp = None

        # Site details, including the grid export limit, cached in storage between restarts
        self.site = {}
        self.site_id = None
        self.site_export_limit = None
        self.site_inverters = []
        self.site_stamp = None
        self.site_fetch_stamp = None

        # API request metrics for monitoring
        self.requests_total = 0
        self.failures_total = 0
        # Devices whose setting reads and writes are held off after a device-level failure, {serial: {"until": dt, "seconds": n, "code": c}}
        self.device_hold = {}

    def set_account_timezone(self, account):
        """
        Record the customer timezone taken from the GE Cloud account details.

        The inverter start/end time registers are held in the account timezone, which is not
        necessarily the timezone Predbat is running in, so it is stored here to translate them.
        """
        tz_name = account.get("standard_timezone", None) or account.get("timezone", None)
        if not tz_name:
            self.log("GECloud: Warn: No timezone found in account details, using the Predbat timezone for register times")
            return
        if tz_name == self.account_timezone_name:
            return

        try:
            account_tz = pytz.timezone(tz_name)
        except pytz.exceptions.UnknownTimeZoneError:
            self.log("GECloud: Warn: Unknown account timezone {}, using the Predbat timezone for register times".format(tz_name))
            return

        self.account_timezone = account_tz
        self.account_timezone_name = tz_name
        self.log("GECloud: Account timezone is {}, offset from the Predbat timezone is {} minutes".format(tz_name, self.get_timezone_offset_minutes()))

    def get_timezone_offset_minutes(self):
        """
        Return how many minutes ahead of the Predbat timezone the customer account timezone is right now.

        Returns 0 when the account timezone is unknown, so times are left as-is.
        """
        if self.account_timezone is None or self.local_tz is None:
            return 0

        now = datetime.now(timezone.utc)
        account_offset = now.astimezone(self.account_timezone).utcoffset()
        local_offset = now.astimezone(self.local_tz).utcoffset()
        if account_offset is None or local_offset is None:
            return 0
        return int((account_offset - local_offset).total_seconds() // 60)

    def shift_time_string(self, value, offset_minutes):
        """
        Shift a HH:MM or HH:MM:SS register time string by the given number of minutes, wrapping at midnight.
        """
        if not offset_minutes or not isinstance(value, str):
            return value

        parts = value.strip().split(":")
        if len(parts) < 2:
            return value
        try:
            total = int(parts[0]) * 60 + int(parts[1])
        except ValueError:
            return value

        total = (total + offset_minutes) % (24 * 60)
        shifted = "{:02d}:{:02d}".format(total // 60, total % 60)
        if len(parts) > 2:
            shifted += ":" + parts[2]
        return shifted

    def register_time_to_local(self, value):
        """
        Convert a time register value from the customer account timezone into the Predbat timezone.
        """
        return self.shift_time_string(value, -self.get_timezone_offset_minutes())

    def local_time_to_register(self, value):
        """
        Convert a time from the Predbat timezone into the customer account timezone for writing to a register.
        """
        return self.shift_time_string(value, self.get_timezone_offset_minutes())

    @writes
    async def switch_event(self, entity_id, service):
        """
        Switch event
        """
        if entity_id.endswith("_gecloud_evc_control"):
            await self.charger_control_set_enabled(service == "turn_on")
            return
        if await self.charger_control_guest_event(entity_id, service):
            return

        mapping = self.register_entity_map.get(entity_id, None)
        if mapping:
            device = mapping.get("device", None)
            key = mapping.get("key", None)
            if device and key:
                setting = self.settings.get(device, {}).get(key, None)
                if setting:
                    value = register_switch_on(setting.get("value", None))

                    new_value = value
                    if service == "turn_on":
                        new_value = True
                    elif service == "turn_off":
                        new_value = False
                    elif service == "toggle":
                        new_value = not value

                    validation_rules = setting.get("validation_rules", None) or []
                    if "writeonly" in validation_rules:
                        # A write-only register is an action (Restart Inverter is
                        # ["writeonly", "exact:100"]) - it has no state to turn off, and the
                        # API rejects anything but its exact value with -4, so True never worked
                        if service == "turn_off":
                            return
                        new_value = register_exact_value(validation_rules)
                        if new_value is None:
                            new_value = True

                    result = await self.async_write_inverter_setting(device, key, new_value)

                    if result and ("value" in result):
                        setting["value"] = result["value"]
                        await self.publish_registers(device, self.settings[device], select_key=key)
                        # Starting a force charge only imports if the AC charge gate is also on (GH#5269)
                        if new_value is True and regname_to_ha(setting.get("name", "")) == "enable_force_charge":
                            await self.ensure_ac_charge_gate(device)
                    else:
                        self.log("GECloud: Warn: Failed to write setting {} {} to {}".format(device, key, new_value))

    def ac_charge_gate_keys(self, device):
        """
        Return the enable_ac_charge register keys that gate grid charging alongside enable_force_charge.

        Only a device that also exposes enable_force_charge has the two-switch gate (GH#5040); on any
        other device enable_ac_charge is itself the scheduled charge control, so an empty list is
        returned. The AC charge upper limit switches share the prefix but are a different control, so
        they are excluded as enable_default_options() does. A write-only register is cached as off on
        every settings read, so its state cannot be checked and it is left to enable_default_options().
        """
        registers = self.settings.get(device, {})
        ha_names = {key: regname_to_ha(registers[key].get("name", "")) for key in registers}
        if "enable_force_charge" not in ha_names.values():
            return []
        return [key for key, ha_name in ha_names.items() if ("enable_ac_charge" in ha_name) and ("limit" not in ha_name) and ("writeonly" not in (registers[key].get("validation_rules", None) or []))]

    def force_charge_is_charge_control(self, device):
        """
        Is this device's enable_force_charge switch the one Predbat drives as scheduled_charge_enable

        Only then is enable_ac_charge a static gate; if scheduled_charge_enable was bound to
        enable_ac_charge by hand, Predbat turns it off to end a charge and must not turn it back on.
        """
        scheduled_charge_enable = self.get_arg("scheduled_charge_enable", default=None, indirect=False)
        if not isinstance(scheduled_charge_enable, list):
            scheduled_charge_enable = [scheduled_charge_enable] if scheduled_charge_enable else []
        force_entity = "switch.{}_gecloud_{}_enable_force_charge".format(self.prefix, device).lower()
        return force_entity in {str(entity).lower() for entity in scheduled_charge_enable if entity}

    def force_charge_on(self, device):
        """
        Is the device's enable_force_charge register on in the cached settings
        """
        registers = self.settings.get(device, {})
        return any(regname_to_ha(register.get("name", "")) == "enable_force_charge" and register_switch_on(register.get("value", None)) for register in registers.values())

    @writes
    async def ensure_ac_charge_gate(self, device):
        """
        Turn the AC charge gate back on for a device that is force charging, if something else turned it off.

        enable_default_options() holds the gate on only once every 24 hours, so an Axle event, the
        GivEnergy app or another integration clearing it in between left every planned grid charge
        importing nothing (GH#5269). Reads the cached settings, so costs no API call when the gate is
        already on. Returns True if a write was made.

        Uses the live read only attribute, not just the switch, because an active Axle VPP event
        forces read only through the attribute alone and the gate must be left to Axle then.
        """
        if not self.inverter_control or self.read_only_now() or not self.force_charge_is_charge_control(device):
            return False
        registers = self.settings.get(device, {})
        changed = False
        for key in self.ac_charge_gate_keys(device):
            value = registers[key].get("value", None)
            if register_switch_on(value):
                continue
            ha_name = regname_to_ha(registers[key].get("name", ""))
            self.log("GECloud: Warn: {} is off for {} while force charge is on, so grid charging would import nothing - turning it back on".format(ha_name, device))
            result = await self.async_write_inverter_setting(device, key, True)
            if result and ("value" in result):
                registers[key]["value"] = result["value"]
                await self.publish_registers(device, registers, select_key=key)
                changed = True
            else:
                self.log("GECloud: Warn: Failed to enable AC charge for {}".format(device))
        return changed

    @writes
    async def number_event(self, entity_id, value):
        """
        Number event
        """
        mapping = self.register_entity_map.get(entity_id, None)
        if mapping:
            device = mapping.get("device", None)
            key = mapping.get("key", None)
            if device and key:
                setting = self.settings.get(device, {}).get(key, None)
                if setting:
                    try:
                        new_value = float(value)
                    except (ValueError, TypeError):
                        self.log("GECloud: Warn: Failed to convert {} to float".format(value))
                        return
                    validation_rules = setting.get("validation_rules", [])
                    if validation_rules:
                        for validation_rule in validation_rules:
                            if validation_rule.startswith("between:"):
                                range_min, range_max = validation_rule.split(":")[1].split(",")
                                if new_value < float(range_min):
                                    new_value = float(range_min)
                                if new_value > float(range_max):
                                    new_value = float(range_max)

                    result = await self.async_write_inverter_setting(device, key, new_value)
                    if result and ("value" in result):
                        setting["value"] = result["value"]
                        await self.publish_registers(device, self.settings[device], select_key=key)
                    else:
                        self.log("GECloud: Warn: Failed to write setting {} {} to {}".format(device, key, new_value))

    @writes
    async def select_event(self, entity_id, value):
        """
        Select event
        """
        mapping = self.register_entity_map.get(entity_id, None)
        if mapping:
            device = mapping.get("device", None)
            key = mapping.get("key", None)
            if device and key:
                setting = self.settings.get(device, {}).get(key, None)
                if setting:
                    new_value = value
                    validation_rules = setting.get("validation_rules", [])
                    validation = setting.get("validation", None)
                    options_text = None
                    options_values = None

                    if validation_rules:
                        for validation_rule in validation_rules:
                            if validation_rule.startswith("in:"):
                                options_values = validation_rule.split(":")[1].split(",")

                    if isinstance(validation, str) and validation.startswith(VALIDATION_OPTIONS_PREFIX):
                        options_text = parse_validation_options(validation)
                        if options_text is None:
                            self.log("GECloud: Warn: Unable to parse options for setting {} {} from validation '{}'".format(device, key, validation))

                    if options_text is not None:
                        if new_value not in options_text:
                            self.log("GECloud: Error: Invalid option {} for setting {} {}, valid values are {}".format(new_value, device, key, options_text))
                            return
                    elif options_values is not None:
                        if new_value not in options_values:
                            self.log("GECloud: Error: Invalid option {} for setting {} {}, valid values are {}".format(new_value, device, key, options_values))
                            return

                    is_time = mapping.get("time", False)
                    if is_time:
                        # The register is held in the customer account timezone, the value we are given is in the Predbat timezone
                        new_value = self.local_time_to_register(new_value)
                        # We actually write as HH:MM
                        new_value = new_value[:5]

                    result = await self.async_write_inverter_setting(device, key, new_value)
                    if result and ("value" in result):
                        setting["value"] = result["value"]
                        await self.publish_registers(device, self.settings[device], select_key=key)
                    else:
                        self.log("GECloud: Warn: Failed to write setting {} {} to {}".format(device, key, new_value))

    def get_max_inverter_rate_from_model(self, model, max_charge_rate=None):
        """
        GivEnergy models (descriptive names):
        - All-In-One  - 6kW inverter with integrated battery, should use the max_charge_rate value as the inverter rating
        - Gateway     - Not an inverter, should use the individual inverter values
        - GIV-AC3.0.  - 3kW inverter
        - GIV-AIO-AC-13.5-12.0  - 12kW inverter (last decimal number is the inverter power)
        - GIV-HY-10.0-G3-HV - 10kW inverter (decimal number is mid-string)
        - GIV-HY3.6         - 3.6kW inverter
        - GIV-HY5.0         - 5.0kW inverter
        - GIV-HY-8.0-G3-HV. - 8kW inverter
        - GIV-3HY-11        - 11kW 3-phase hybrid (integer rating as its own segment after 3HY)
        - GIV-AIO-GW2       - Gateway variant, the trailing 2 is not a rating
        - Plant EMS   - Not an inverter, should use the individual inverter values
        """

        # GE Cloud can send an explicit null model, which would crash every regex below
        if not isinstance(model, str):
            return max_charge_rate

        # Trailing whitespace or a trailing '.' (GIV-HY-8.0-G3-HV.) must not defeat the segment anchors below
        model_clean = model.strip().rstrip(".")

        # Integer rating only as a whole segment straight after the 3-phase hybrid token (GIV-3HY-11),
        # bounded by '-' or end of string so suffixes such as GW2 / G3 are never read as a rating.
        # Checked before the decimal pass so a later decimal segment cannot hide the explicit 3HY rating
        match = re.search(r"(?:^|-)3HY-(\d{1,2})(?=-|$)", model_clean, re.IGNORECASE)
        if match:
            return int(match.group(1)) * 1000

        # Find all decimal numbers anywhere in the model string (e.g. 3.6, 10.0, 12.0)
        # Use the last match so that e.g. GIV-AIO-AC-13.5-12.0 resolves to 12kW not 13.5kW
        matches = re.findall(r"\d+\.\d+", model_clean)
        if matches:
            try:
                max_inverter_rate = int(float(matches[-1]) * 1000)
                return max_inverter_rate
            except ValueError:
                pass

        # A hybrid with no parseable rating is using a battery rate as its AC rating, warn once per model
        if "HY" in model_clean.upper() and model not in self.model_rate_warned:
            fallback = "max charge rate {}W".format(max_charge_rate) if max_charge_rate is not None else "no rating"
            self.log("GECloud: Warn: Unable to determine inverter rating from model '{}', using {} instead - set inverter_limit in apps.yaml if this is wrong".format(model, fallback))
            self.model_rate_warned.add(model)
        return max_charge_rate

    async def publish_account(self, account):
        """
        Publish the customer account details and the account timezone as sensors.

        The account sensor uses the account name as its state; the timezone sensor uses the timezone name as its state. All remaining values are stored in a 'data' attribute.
        """
        if not account:
            return

        entity_name = f"sensor.{self.prefix}_gecloud".lower()

        account_data = {key: value for key, value in account.items() if key != "name"}
        attributes = dict(attribute_table.get("account", {}))
        attributes["data"] = account_data
        self.dashboard_item(entity_name + "_account", state=account.get("name", "unknown"), attributes=attributes, app="gecloud")

        timezone_name = self.account_timezone_name or account.get("standard_timezone", None) or account.get("timezone", None)
        timezone_data = {
            "timezone": account.get("timezone", None),
            "standard_timezone": account.get("standard_timezone", None),
            "predbat_timezone": str(self.local_tz) if self.local_tz else None,
            "offset_minutes": self.get_timezone_offset_minutes(),
        }
        attributes = dict(attribute_table.get("timezone", {}))
        attributes["data"] = timezone_data
        self.dashboard_item(entity_name + "_timezone", state=timezone_name if timezone_name else "unknown", attributes=attributes, app="gecloud")

    async def publish_info(self, device, device_info):
        """
        Publish the device info

        {'serial': 'SA2243G277',
         'status': 'UNKNOWN',
         'last_online': '2025-02-09T17:46:32Z',
         'last_updated': '2025-02-09T17:46:32Z',
         'commission_date': '2022-12-14T00:00:00Z',
         'info': {'battery_type': 'LITHIUM', 'battery': {'nominal_capacity': 186, 'nominal_voltage': 51.2, 'depth_of_discharge': 1}, 'model': 'GIV-HY3.6', 'max_charge_rate': 2600},
         'warranty': {'type': 'Standard Legacy', 'expiry_date': '2027-12-14T00:00:00Z'},
         'firmware_version': {'ARM': 193, 'DSP': 190},
         'connections': {'batteries': [{'module_number': 1, 'serial': 'DF2228G115', 'firmware_version': 3017, 'capacity': {'full': 184.82, 'design': 186}, 'cell_count': 16, 'has_usb': True, 'nominal_voltage': 51.2}], 'meters': []},
         'flags': ['full-power-discharge-in-eco-mode']}
        """

        entity_name = f"sensor.{self.prefix}_gecloud_{device}"
        entity_name = entity_name.lower()

        # Calculate battery state of health (SOH) from the battery capacity information in the connections section of the device info, if available.
        # SOH is calculated as the ratio of full capacity to design capacity, expressed as a percentage. If this information is not available, SOH defaults to 1.0 (100%).
        batteries = device_info.get("connections", {}).get("batteries", [])
        soh = 1.0
        full_capacity = 0
        design_capacity = 0
        for battery in batteries:
            full_this = battery.get("capacity", {}).get("full", None)
            design_this = battery.get("capacity", {}).get("design", None)
            if full_this and design_this:
                full_capacity += full_this
                design_capacity += design_this
        if full_capacity > 0 and design_capacity > 0:
            soh = min(full_capacity / design_capacity, 1.0)
        self.dashboard_item(entity_name + "_battery_soh", dp4(soh), attributes=attribute_table.get("battery_soh", {}), app="gecloud")

        # Device device info
        info = device_info.get("info", {})
        if info:
            last_updated = device_info.get("last_updated", None)
            cap = info.get("battery", {}).get("nominal_capacity", None)
            volt = info.get("battery", {}).get("nominal_voltage", None)
            dod = info.get("battery", {}).get("depth_of_discharge", 1.0)
            model = info.get("model", "Unknown")
            max_charge_rate = info.get("max_charge_rate", 3600)
            max_inverter_rate = self.get_max_inverter_rate_from_model(model, max_charge_rate)

            capacity = None
            if cap and volt:
                try:
                    capacity = dp2(cap * volt / 1000.0)
                except (ValueError, TypeError):
                    pass

            self.log("GECloud: Updated data for device {}: battery capacity {}kWh, max charge rate {}W, max inverter rate {}W".format(device, capacity, max_charge_rate, max_inverter_rate))

            self.dashboard_item(entity_name + "_battery_size", capacity, attributes=attribute_table.get("battery_size", {}), app="gecloud")
            self.dashboard_item(entity_name + "_max_charge_rate", max_charge_rate, attributes=attribute_table.get("max_charge_rate", {}), app="gecloud")
            self.dashboard_item(entity_name + "_battery_dod", dp4(dod), attributes=attribute_table.get("battery_dod", {}), app="gecloud")
            self.dashboard_item(entity_name + "_battery_dod_soh", dp4(dod * soh), attributes=attribute_table.get("battery_dod_soh", {}), app="gecloud")
            model_attr = attribute_table.get("model", {}).copy()
            model_attr["details"] = device_info
            self.dashboard_item(entity_name + "_model", model, attributes=model_attr, app="gecloud")
            self.dashboard_item(entity_name + "_max_inverter_rate", max_inverter_rate, attributes=attribute_table.get("max_inverter_rate", {}), app="gecloud")
            self.dashboard_item(entity_name + "_last_updated", last_updated, attributes=attribute_table.get("time", {}), app="gecloud")

    async def publish_site_export_limit(self, device):
        """
        Publish this inverter's share of the site grid export limit.

        Predbat sums export_limit across its logical inverters, so the site budget is divided between
        them - including the single logical controller a Gateway presents. Nothing is published until
        the site has actually reported an enabled limit, so the sensor never invents one.
        """
        if self.site_export_limit is None or device not in self.site_inverters:
            return

        share = self.site_export_limit / len(self.site_inverters)
        entity_name = "sensor.{}_gecloud_{}_export_limit".format(self.prefix, device).lower()
        self.dashboard_item(entity_name, dp2(share), attributes=attribute_table.get("export_limit", {}), app="gecloud")

    def evc_car_connected(self, status):
        """Is a car plugged into the charger, judged from its status string.

        An unrecognised status counts as no car - the safe way round, since a false
        'connected' would have Predbat plan charging slots for a car that is not there.
        It is reported once per distinct value rather than every poll, because the only
        way a status missing from the tables gets added is somebody seeing the log line.
        """
        key = evc_status_key(status)
        if key in EVC_CONNECTED_STATUSES:
            return True
        if key not in EVC_DISCONNECTED_STATUSES and key not in self.evc_status_unknown:
            self.evc_status_unknown.add(key)
            self.log("GECloud: Warn: Unrecognised EV charger status '{}', treating it as no car connected - please report it so it can be added".format(status))
        return False

    def evc_car_plugged(self, status):
        """
        binary_sensor.<prefix>_evc_car_plugged, for car_charging_plugged: on with a car connected, off only when the
        status positively says nothing is plugged in, and unavailable otherwise (offline, faulted, a status not known).

        Unlike _evc_car_connected, a charger dropping offline is no reading rather than an unplug, so it does not reset
        the manual car SoC.
        """
        key = evc_status_key(status)
        if key in EVC_CONNECTED_STATUSES:
            return "on"
        if key in EVC_EMPTY_STATUSES:
            return "off"
        return "unavailable"

    async def publish_evc_device(self, serial, evc_device):
        """Publish the charger's own status, and whether a car is connected.

        The status arrives on every device poll and used to be dropped - only the meter
        measurands were published. It goes out raw for visibility, and again reduced to a
        binary sensor for planning: that sensor answers 'on', which the default
        car_charging_planned_response already matches, so automatic configuration works
        without the user having to extend a response list written around other vendors'
        status vocabulary.
        """
        status = evc_device.get("status", None)
        if not status:
            return
        entity_name = "{}_gecloud_{}".format(self.prefix, serial).lower()
        self.dashboard_item("sensor." + entity_name + "_evc_status", state=status, attributes={"friendly_name": "EV Charger Status", "icon": "mdi:ev-station"}, app="gecloud")
        self.dashboard_item(
            "binary_sensor." + entity_name + "_evc_car_connected",
            state="on" if self.evc_car_connected(status) else "off",
            attributes={"friendly_name": "EV Charger Car Connected", "icon": "mdi:ev-plug-type2"},
            app="gecloud",
        )
        self.dashboard_item(
            "binary_sensor." + entity_name + "_evc_car_plugged",
            state=self.evc_car_plugged(status),
            attributes={"friendly_name": "EV Charger Car Plugged In", "icon": "mdi:ev-plug-type2"},
            app="gecloud",
        )

    def evc_point_time(self, point, now):
        """
        When an EV charger data point was taken, from its own timestamp, so staleness runs from the charger's last data
        and not from the poll that saw it (the query covers the last 10 minutes). A missing or unreadable timestamp is
        taken as now, and one ahead of the clock is capped at now.
        """
        try:
            stamp = datetime.fromisoformat(str(point.get("timestamp", "")).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            return min(stamp.astimezone(timezone.utc), now)
        except (TypeError, ValueError):
            return now

    def evc_data_stale(self, uuid):
        """
        Whether charger uuid has had no fresh data point for EVC_DATA_STALE_MINUTES (or none yet), so its last
        reading is no evidence of what it is doing now.
        """
        fresh = self.evc_data_fresh.get(uuid)
        if fresh is None:
            return True
        return self.now_utc_exact.astimezone(timezone.utc) - fresh > timedelta(minutes=EVC_DATA_STALE_MINUTES)

    def publish_evc_import_power(self, entity_name, state):
        """
        Publish an EV charger's import power (W) - car_charging_now for GE Cloud chargers.
        """
        self.dashboard_item(
            entity_name + "_evc_power_active_import",
            state=state,
            attributes={"friendly_name": "EV Charger Import Power", "icon": "mdi:ev-station", "unit_of_measurement": "W", "device_class": "power"},
            app="gecloud",
        )

    async def publish_evc_data(self, serial, evc_data, stale=False):
        """
        Data passed in is a dictionary of measurands according to EVC_DATA_POINTS

        stale: no fresh data point for EVC_DATA_STALE_MINUTES - the import power, which is car_charging_now, is
        published unknown (no evidence) rather than as the last reading
        """
        if stale and not any(EVC_DATA_POINTS.get(key) == "Power.Active.Import" for key in evc_data):
            # The last data point carried no import power, so the loop below would leave the old reading in place
            self.publish_evc_import_power(f"sensor.{self.prefix}_gecloud_{serial}".lower(), "unknown")
        for key in evc_data:
            entity_name = f"sensor.{self.prefix}_gecloud_{serial}"
            entity_name = entity_name.lower()
            measurand = EVC_DATA_POINTS.get(key, None)
            if measurand:
                state = evc_data[key]  # added conversion of state values to match the unit of measure, dividing energy sensors by 1000, multiplying power by 1000
                if measurand == "Current.Export":
                    self.dashboard_item(entity_name + "_evc_current_export", state=state, attributes={"friendly_name": "EV Charger Current Export", "icon": "mdi:ev-station", "unit_of_measurement": "A", "device_class": "current"}, app="gecloud")
                elif measurand == "Current.Import":
                    self.dashboard_item(entity_name + "_evc_current_import", state=state, attributes={"friendly_name": "EV Charger Current Import", "icon": "mdi:ev-station", "unit_of_measurement": "A", "device_class": "current"}, app="gecloud")
                elif measurand == "Current.Offered":
                    self.dashboard_item(entity_name + "_evc_current_offered", state=state, attributes={"friendly_name": "EV Charger Current Offered", "icon": "mdi:ev-station", "unit_of_measurement": "A", "device_class": "current"}, app="gecloud")
                elif measurand == "Energy.Active.Export.Register":
                    self.dashboard_item(
                        entity_name + "_evc_energy_active_export_register", state=dp1(state / 1000), attributes={"friendly_name": "EV Charger Total Export", "icon": "mdi:ev-station", "unit_of_measurement": "kWh", "device_class": "energy"}, app="gecloud"
                    )
                elif measurand == "Energy.Active.Import.Register":
                    self.dashboard_item(
                        entity_name + "_evc_energy_active_import_register", state=dp1(state / 1000), attributes={"friendly_name": "EV Charger Total Import", "icon": "mdi:ev-station", "unit_of_measurement": "kWh", "device_class": "energy"}, app="gecloud"
                    )
                elif measurand == "Frequency":
                    self.dashboard_item(entity_name + "_evc_frequency", state=state, attributes={"friendly_name": "EV Charger Frequency", "icon": "mdi:ev-station", "unit_of_measurement": "Hz", "device_class": "frequency"}, app="gecloud")
                elif measurand == "Power.Active.Export":
                    self.dashboard_item(entity_name + "_evc_power_active_export", state=(state * 1000), attributes={"friendly_name": "EV Charger Export Power", "icon": "mdi:ev-station", "unit_of_measurement": "W", "device_class": "power"}, app="gecloud")
                elif measurand == "Power.Active.Import":
                    self.publish_evc_import_power(entity_name, "unknown" if stale else state * 1000)
                elif measurand == "Power.Factor":
                    self.dashboard_item(entity_name + "_evc_power_factor", state=state, attributes={"friendly_name": "EV Charger Power Factor", "icon": "mdi:ev-station", "unit_of_measurement": "*", "device_class": "power_factor"}, app="gecloud")
                elif measurand == "Power.Offered":
                    self.dashboard_item(entity_name + "_evc_power_offered", state=(state * 1000), attributes={"friendly_name": "EV Charger Power Offered", "icon": "mdi:ev-station", "unit_of_measurement": "W", "device_class": "power"}, app="gecloud")
                elif measurand == "SoC":
                    self.dashboard_item(entity_name + "_evc_soc", state=state, attributes={"friendly_name": "EV Charger State of Charge", "icon": "mdi:ev-station", "unit_of_measurement": "%", "device_class": "battery"}, app="gecloud")
                elif measurand == "Temperature":
                    self.dashboard_item(entity_name + "_evc_temperature", state=state, attributes={"friendly_name": "EV Charger Temperature", "icon": "mdi:ev-station", "unit_of_measurement": "°C", "device_class": "temperature"}, app="gecloud")
                elif measurand == "Voltage":
                    self.dashboard_item(entity_name + "_evc_voltage", state=state, attributes={"friendly_name": "EV Charger Voltage", "icon": "mdi:ev-station", "unit_of_measurement": "V", "device_class": "voltage"}, app="gecloud")
                elif measurand == "RPM":
                    self.dashboard_item(entity_name + "_evc_rpm", state=state, attributes={"friendly_name": "EV Charger Fan Speed", "icon": "mdi:ev-station", "unit_of_measurement": "RPM"}, app="gecloud")

    async def publish_status(self, device, status):
        """
        Publish the status

        Status {'time': '2025-02-09T15:00:03Z', 'status': 'Normal', 'solar':
               {'power': 131, 'arrays': [{'array': 1, 'voltage': 251.7, 'current': 0.3, 'power': 77},
               {'array': 2, 'voltage': 144.2, 'current': 0.3, 'power': 54}]},
               'grid': {'voltage': 237.1, 'current': 4.2, 'power': 151, 'frequency': 50.05},
               'battery': {'percent': 60, 'power': 902, 'temperature': 12},
               'inverter': {'temperature': 27.2, 'power': 1029, 'output_voltage': 237.8, 'output_frequency': 50.06, 'eps_power': 10}, 'consumption': 878}

        """

        if not status and self.api_auth_failed:
            # No fresh status because the API denied access (e.g. GivEnergy Premium now required).
            # Mark the time sensor unavailable so downstream skew detection treats it as "no reading"
            # instead of misreading a frozen timestamp as inverter clock skew.
            entity_name = f"sensor.{self.prefix}_gecloud_{device}".lower()
            self.dashboard_item(entity_name + "_time", state="unavailable", attributes=attribute_table.get("time", {}), app="gecloud")
            self.status_time_carried_published[device] = "unavailable"
            return

        for key in status:
            entity_name = f"sensor.{self.prefix}_gecloud_{device}"
            entity_name = entity_name.lower()
            # attributes = {}
            if status[key] is None:
                # Skip bad values
                continue

            if key == "time":
                seen = self.status_time_seen.get(device)
                if seen is None or seen[0] != status[key]:
                    self.status_time_seen[device] = (status[key], self.now_utc_exact)
                    self.status_time_held.pop(device, None)
                # A poll during a hold hands back the previous status, so this may be an old reading carried forward
                state = self.status_time_to_publish(device)
                self.status_time_carried_published[device] = state
                self.dashboard_item(entity_name + "_time", state=state, attributes=attribute_table.get("time", {}), app="gecloud")
            elif key == "status":
                self.dashboard_item(entity_name + "_status", state=status[key], attributes=attribute_table.get("status", {}), app="gecloud")
            elif key == "solar":
                self.dashboard_item(entity_name + "_solar_power", state=status[key].get("power", 0), attributes=attribute_table.get("solar_power", {}), app="gecloud")
            elif key == "consumption":
                self.dashboard_item(entity_name + "_consumption_power", state=status[key], attributes=attribute_table.get("consumption_power", {}), app="gecloud")
            elif key == "battery":
                self.dashboard_item(entity_name + "_battery_power", state=status[key].get("power", 0), attributes=attribute_table.get("battery_power", {}), app="gecloud")
                self.dashboard_item(entity_name + "_battery_percent", state=status[key].get("percent", 0), attributes=attribute_table.get("battery_percent", {}), app="gecloud")
                self.dashboard_item(entity_name + "_battery_temperature", state=status[key].get("temperature", 0), attributes=attribute_table.get("battery_temperature", {}), app="gecloud")
            elif key == "grid":
                self.dashboard_item(entity_name + "_grid_power", state=status[key].get("power", 0), attributes=attribute_table.get("grid_power", {}), app="gecloud")
                self.dashboard_item(entity_name + "_grid_voltage", state=status[key].get("voltage", 0), attributes=attribute_table.get("grid_voltage", {}), app="gecloud")
                self.dashboard_item(entity_name + "_grid_current", state=status[key].get("current", 0), attributes=attribute_table.get("grid_current", {}), app="gecloud")
                self.dashboard_item(entity_name + "_grid_frequency", state=status[key].get("frequency", 0), attributes=attribute_table.get("grid_frequency", {}), app="gecloud")
            elif key == "inverter":
                self.dashboard_item(entity_name + "_inverter_temperature", state=status[key].get("temperature", 0), attributes=attribute_table.get("inverter_temperature", {}), app="gecloud")
                self.dashboard_item(entity_name + "_inverter_power", state=status[key].get("power", 0), attributes=attribute_table.get("inverter_power", {}), app="gecloud")
                self.dashboard_item(entity_name + "_inverter_voltage", state=status[key].get("output_voltage", 0), attributes=attribute_table.get("inverter_voltage", {}), app="gecloud")
                self.dashboard_item(
                    entity_name + "_inverter_frequency", state=status[key].get("output_frequency", 0), attributes={"friendly_name": "Inverter Output Frequency", "icon": "mdi:flash", "unit_of_measurement": "Hz", "device_class": "frequency"}, app="gecloud"
                )

    async def publish_meter(self, device, meter):
        """
        Publish the meter data

        {'time': '2025-02-09T15:20:10Z',
        'today':
            {'solar': 1.7,
             'grid': {'import': 36.9, 'export': 0.8},
             'battery': {'charge': 10.2, 'discharge': 5.4},
             'consumption': 32.4,
             'ac_charge': 10.6
             },
        'total':
            {'solar': 6539.5,
             'grid': {'import': 19508.4, 'export': 3230.3},
             'battery': {'charge': 7290.95, 'discharge': 7290.95},
             'consumption': 21566.6,
             'ac_charge': 6350.8},
        'is_metered': True}

        """
        for key in meter:
            if key == "today":
                if device == self.ems_device:
                    await self.publish_ems_load_today(device, meter[key])
                for subkey in meter[key]:
                    entity_name = f"sensor.{self.prefix}_gecloud_{device}"
                    entity_name = entity_name.lower()
                    # attributes = {}
                    if subkey == "solar":
                        self.dashboard_item(entity_name + "_solar_today", state=meter[key][subkey], attributes=attribute_table.get("solar_today", {}), app="gecloud")
                    elif subkey == "consumption":
                        self.dashboard_item(entity_name + "_consumption_today", state=meter[key][subkey], attributes=attribute_table.get("consumption_today", {}), app="gecloud")
                    elif subkey == "battery":
                        self.dashboard_item(entity_name + "_battery_charge_today", state=meter[key][subkey].get("charge", 0), attributes=attribute_table.get("battery_charge_today", {}), app="gecloud")
                        self.dashboard_item(entity_name + "_battery_discharge_today", state=meter[key][subkey].get("discharge", 0), attributes=attribute_table.get("battery_discharge_today", {}), app="gecloud")
                    elif subkey == "grid":
                        self.dashboard_item(entity_name + "_grid_import_today", state=meter[key][subkey].get("import", 0), attributes=attribute_table.get("grid_import_today", {}), app="gecloud")
                        self.dashboard_item(entity_name + "_grid_export_today", state=meter[key][subkey].get("export", 0), attributes=attribute_table.get("grid_export_today", {}), app="gecloud")
            elif key == "total":
                for subkey in meter[key]:
                    entity_name = f"sensor.{self.prefix}_gecloud_{device}"
                    entity_name = entity_name.lower()
                    # attributes = {}
                    if subkey == "solar":
                        self.dashboard_item(entity_name + "_solar_total", state=meter[key][subkey], attributes=attribute_table.get("solar_total", {}), app="gecloud")
                    elif subkey == "consumption":
                        self.dashboard_item(entity_name + "_consumption_total", state=meter[key][subkey], attributes=attribute_table.get("consumption_total", {}), app="gecloud")
                    elif subkey == "battery":
                        self.dashboard_item(entity_name + "_battery_charge_total", state=meter[key][subkey].get("charge", 0), attributes=attribute_table.get("battery_charge_total", {}), app="gecloud")
                        self.dashboard_item(entity_name + "_battery_discharge_total", state=meter[key][subkey].get("discharge", 0), attributes=attribute_table.get("battery_discharge_total", {}), app="gecloud")
                    elif subkey == "grid":
                        self.dashboard_item(entity_name + "_grid_import_total", state=meter[key][subkey].get("import", 0), attributes=attribute_table.get("grid_import_total", {}), app="gecloud")
                        self.dashboard_item(entity_name + "_grid_export_total", state=meter[key][subkey].get("export", 0), attributes=attribute_table.get("grid_export_total", {}), app="gecloud")

    async def publish_ems_load_today(self, device, today, now=None):
        """
        Publish sensor.<prefix>_gecloud_<ems>_consumption_derived_today, the house load so far today worked out
        from the EMS's daily grid, solar and battery counters by energy balance (ems_load_balance), as the
        Predbat hub does. The EMS's own consumption counters cannot be used for load_today: consumption_total
        counts battery charging from the grid as house load, and consumption_today reads low and can fall.

        The five counters do not reset together at midnight, so the load is held at 0 across the split (ems_load_step()).
        """
        counters = ems_today_counters(today)
        if counters is None:
            return
        load = await self.ems_load_update(device, counters, now if now is not None else self.now_utc_exact)
        entity_name = f"sensor.{self.prefix}_gecloud_{device}".lower()
        self.dashboard_item(entity_name + "_consumption_derived_today", state=round(load, 2), attributes=attribute_table.get("consumption_derived_today", {}), app="gecloud")

    def check_ems_inverter_slots(self, device, registers):
        """
        Report a battery inverter under EMS control whose own slot 1 window would override the EMS
        """
        if not self.ems_device or device == self.ems_device or device == self.gateway_device:
            return
        if device not in self.devices_dict.get("battery", []):
            return

        overrides = find_ems_slot_overrides(registers)
        if not overrides:
            self.ems_slot_warned.discard(device)
            return

        detail = ", ".join("{} is {}".format(ha_name, overrides[ha_name]) for ha_name in sorted(overrides))
        message = "Inverter {} slot 1 is not {}-{} ({}), it will override the EMS and can stop charging or discharging early".format(device, EMS_SLOT_FULL_DAY_START, EMS_SLOT_FULL_DAY_END, detail)
        self.log("GECloud: Warn: " + message)
        # Reported once per episode, like the auth-denied status above, so a standing misconfiguration
        # does not inflate error_count on every refresh
        if device not in self.ems_slot_warned and getattr(self.base, "record_status", None):
            self.base.record_status("Warn: GE Cloud: " + message, had_errors=True)
        self.ems_slot_warned.add(device)

    @writes
    async def repair_ems_baseline(self, device, registers):
        """
        Put an EMS site back to the state the EMS needs: a battery inverter's own charge and DC discharge slot 1 to the
        whole day (00:00-23:59), its eco off and its AC charge upper limit at 100% and off, and the EMS's own
        discharge slot 1 to the whole day and its slots 2-4 off (clear_ems_spare_slots()).

        A battery inverter's slot 1 window shorter than the day overrides the EMS and can stop the battery
        charging or discharging early (check_ems_inverter_slots reports it), and the EMS's discharge slot 1 bars
        the plant from discharging outside it. Predbat drives the EMS through its charge and export slots, rates
        and reserve, never these registers, so putting them back takes no control from it. Older versions did
        write the EMS discharge slot as an idle window, which this also undoes. The caller only runs this while
        Predbat is in control and not read only. A failed write backs off for EMS_REPAIR_BACKOFF_SECONDS,
        doubling to EMS_REPAIR_BACKOFF_MAX_SECONDS, and nothing is tried while the device is held off, so a
        register GivEnergy keeps refusing does not cost API calls on every settings cycle. Returns True when
        anything was written.
        """
        if not self.ems_device or device == self.gateway_device:
            return False
        is_ems = device == self.ems_device
        if not is_ems and device not in self.devices_dict.get("battery", []):
            return False
        if self.device_held(device):
            # GivEnergy is refusing this device for now; async_write_inverter_setting would skip every write
            return False
        repairs = find_ems_slot_repairs(registers, ems=is_ems)
        if not is_ems:
            repairs.update(find_ems_leaf_setting_repairs(registers))
        backoff = self.ems_repair_backoff.setdefault(device, {})
        for key in list(backoff):
            if key not in repairs:
                # Now at its baseline (put back by hand, or by a write that landed late)
                backoff.pop(key)
        now = self.now_utc_exact
        changed = False
        for key, (ha_name, value, expected) in repairs.items():
            hold = backoff.get(key)
            if hold and now < hold["until"]:
                continue
            self.log("GECloud: Setting {} to {} for {} under the EMS, previous value was {}".format(ha_name, expected, device, value))
            result = await self.async_write_inverter_setting(device, key, expected)
            if result and ("value" in result):
                registers[key]["value"] = result["value"]
                await self.publish_registers(device, registers, select_key=key)
                backoff.pop(key, None)
                changed = True
            else:
                seconds = min(hold["seconds"] * 2, EMS_REPAIR_BACKOFF_MAX_SECONDS) if hold else EMS_REPAIR_BACKOFF_SECONDS
                backoff[key] = {"until": now + timedelta(seconds=seconds), "seconds": seconds}
                self.log("GECloud: Warn: Failed to set {} for {}, will try again in {} minutes".format(ha_name, device, seconds // 60))
        if not backoff:
            self.ems_repair_backoff.pop(device, None)
        if is_ems and await self.clear_ems_spare_slots(device, registers):
            changed = True
        return changed

    @writes
    async def clear_ems_spare_slots(self, device, registers):
        """
        Turn off (00:00-00:00) the EMS's charge, discharge and export slots 2-4: Predbat drives slot 1 only, and the EMS
        runs any other slot that is set on its own schedule, so it would charge from the grid or export against the plan.

        Called by repair_ems_baseline(), so only while Predbat is in control and not read only. A charge slot is turned off
        only while Predbat controls the charge window and an export slot only while it controls the export window: in Control
        charge mode it leaves export, slot 1 included, to the owner. The discharge slots go with either, as the reserve does,
        once discharge slot 1 spans the whole day, as the plant can only discharge inside one.

        A slot's start and end are separate writes (see ems_slot_off_end_first()). When the second is refused the first is put
        back, as the half-written slot can be longer than the owner's, and the slot is held off as in repair_ems_baseline().
        A refusal that has the whole device held off (hold_device()) stops there, as nothing more can be sent: the slot is
        finished on the first settings cycle after that hold. Returns True when a slot was turned off.
        """
        controlled = {"charge": self.charge_window_controlled, "export": self.export_window_controlled}
        controlled["discharge"] = any(controlled.values())
        slots = find_ems_spare_slots(registers)
        holds = {slot: hold for slot, hold in self.ems_spare_slot_hold.get(device, {}).items() if slot in slots}
        now = self.now_utc_exact
        register_now = self.local_time_to_register(now.strftime("%H:%M"))
        changed = False
        for (kind, slot), ((start_key, start), (end_key, end)) in slots.items():
            if not controlled[kind]:
                continue
            hold = holds.get((kind, slot))
            if hold and now < hold["until"]:
                continue
            if kind == "discharge" and not ems_discharge_slot_whole_day(registers):
                continue
            if self.device_held(device):
                break
            self.log("GECloud: Turning off EMS {} {} slot {}, which Predbat does not use, previous window was {}-{}".format(device, kind, slot, start, end))
            order = [(start_key, start), (end_key, end)]
            if ems_slot_off_end_first(start, end, register_now):
                order.reverse()
            written = []
            for key, value in order:
                if value == EMS_SLOT_OFF:
                    continue
                if not await self.write_ems_slot_time(device, registers, key, EMS_SLOT_OFF):
                    break
                written.append((key, value))
            else:
                holds.pop((kind, slot), None)
                changed = True
                continue
            if self.device_held(device):
                if written:
                    left = [normalise_register_time(registers[key]["value"]) for key in (start_key, end_key)]
                    self.log("GECloud: Warn: EMS {} {} slot {} is half turned off, at {}-{}, until the device takes writes again".format(device, kind, slot, *left))
                break
            for key, value in written:
                if not await self.write_ems_slot_time(device, registers, key, value):
                    self.log("GECloud: Warn: EMS {} {} slot {} is left half changed, set it to 00:00-00:00 by hand".format(device, kind, slot))
            seconds = min(hold["seconds"] * 2, EMS_REPAIR_BACKOFF_MAX_SECONDS) if hold else EMS_REPAIR_BACKOFF_SECONDS
            holds[(kind, slot)] = {"until": now + timedelta(seconds=seconds), "seconds": seconds}
            self.log("GECloud: Warn: Failed to turn off EMS {} {} slot {}, will try again in {} minutes - the EMS will run it until then".format(device, kind, slot, seconds // 60))
        if holds:
            self.ems_spare_slot_hold[device] = holds
        else:
            self.ems_spare_slot_hold.pop(device, None)
        return changed

    @writes
    async def write_ems_slot_time(self, device, registers, key, value):
        """
        Write one of the EMS's slot times and publish it; whether it was taken
        """
        result = await self.async_write_inverter_setting(device, key, value)
        if not result or "value" not in result:
            return False
        registers[key]["value"] = result["value"]
        await self.publish_registers(device, registers, select_key=key)
        return True

    async def track_inverter_error(self, device, status):
        """
        Note when a device's GivEnergy status (system-data/latest) is first seen at Error, and forget it once it reads anything else.

        A missing, empty or "Unknown" status says nothing about the fault - Gateway systems answer some polls with every
        value null and status "Unknown" - so it leaves the record as it is. The record is kept in storage, so a restart
        reports a standing error straight away with its original start rather than 30 minutes later.
        """
        if not self.inverter_error_restored:
            self.inverter_error_restored = True
            await self.restore_inverter_errors()
        state = status.get("status") if isinstance(status, dict) else None
        state = state.strip().lower() if isinstance(state, str) else ""
        if state in ("", "unknown"):
            return
        if state == "error":
            if device in self.inverter_error_since:
                return
            self.inverter_error_since[device] = self.now_utc_exact
            self.log("GECloud: Warn: Inverter {} reports status Error, it may not charge or discharge until the fault clears".format(device))
        elif device in self.inverter_error_since:
            self.inverter_error_since.pop(device)
            self.log("GECloud: Inverter {} no longer reports status Error".format(device))
        else:
            return
        await self.save_inverter_errors()

    async def save_inverter_errors(self):
        """Keep when each device was first seen at Error in storage; an empty map when there are none."""
        storage = self.storage
        if not storage:
            return
        await storage.save("gecloud", "inverter_error_since", {device: since.isoformat() for device, since in list(self.inverter_error_since.items())}, format="json", expiry=None)

    async def restore_inverter_errors(self):
        """Take back the Error start times stored before the component last stopped, skipping any entry that cannot be read."""
        storage = self.storage
        if not storage:
            return
        stored = await storage.load("gecloud", "inverter_error_since")
        if not isinstance(stored, dict):
            return
        for device, since in stored.items():
            try:
                since = datetime.fromisoformat(since)
            except (TypeError, ValueError):
                continue
            if since.tzinfo is None:
                continue
            self.inverter_error_since.setdefault(device, since)
            self.log("GECloud: Warn: Inverter {} reported status Error before the restart, first seen {}".format(device, since))

    def inverter_errors(self):
        """Return {device: since} for the polled devices whose status has been Error for INVERTER_ERROR_UNHEALTHY_AFTER_SECONDS or more."""
        now = self.now_utc_exact
        # A copy, as is_alive() and health_message() are read from other threads while run() updates the record
        return {device: since for device, since in list(self.inverter_error_since.items()) if device in self.device_list and (now - since).total_seconds() >= INVERTER_ERROR_UNHEALTHY_AFTER_SECONDS}

    def is_alive(self):
        """Report unhealthy while an inverter has been in Error for a while, so the run status shows it rather than a clean plan."""
        return super().is_alive() and not self.inverter_errors()

    def health_message(self):
        """Name the inverters GivEnergy reports in Error, so the run status says more than 'component errors: GivEnergy Cloud'."""
        errors = self.inverter_errors()
        if not errors:
            return None
        return "; ".join("inverter {} has reported Error since {}, check the inverter".format(device.upper(), self.format_error_since(since)) for device, since in sorted(errors.items()))

    def format_error_since(self, since):
        """When an error was first seen, in local time with the day, e.g. "3 Dec 09:26", as a standing fault can be days old."""
        local = since.astimezone(self.local_tz) if self.local_tz else since
        return "{} {}".format(local.day, local.strftime("%b %H:%M"))

    @writes
    async def enable_default_options(self, device, registers):
        """Enable default options for the device."""
        changed = False
        # Under an EMS a battery inverter is held at its baseline by repair_ems_baseline and is otherwise mostly left
        # alone: no reserve floor or lower limits (the EMS discharge target is the reserve), and no slots 2-10, AC charge
        # gate or real-time control (EMS firmware drives those). The caps that would clamp the rates Predbat still writes
        # to it - the rate percentages, charge up to % and max output % - are raised to 100% as on any inverter.
        leaf = self.ems_leaf(device)
        # When both a direct power register and its percentage equivalent exist, the power register
        # is used as the rate control, so the percentage register must be left at 100% to avoid it
        # clamping the power setting.
        device_ha_names = {regname_to_ha(registers[key].get("name", "")) for key in registers}
        has_charge_power = "battery_charge_power" in device_ha_names
        has_discharge_power = "battery_discharge_power" in device_ha_names
        # When this device exposes both charge switches, async_automatic_config binds
        # enable_force_charge as scheduled_charge_enable, so enable_ac_charge is a second gate that
        # must be held on or the timed grid charge silently imports nothing (GH#5040).
        has_force_charge = "enable_force_charge" in device_ha_names
        # Predbat drives the export target register itself (discharge_target_soc, the DC discharge
        # lower SoC limit) and tracks the minimum reserve SoC there, so leave that one alone rather
        # than resetting it and fighting adjust_force_export.
        # On an EMS the reserve is driven the same way (the EMS discharge slot 1 target), so that is left alone too.
        discharge_target = []
        for setting in ("discharge_target_soc", "reserve"):
            entities = self.get_arg(setting, default=None, indirect=False)
            if not isinstance(entities, list):
                entities = [entities] if entities else []
            discharge_target.extend(entities)
        discharge_target = {str(entity).lower() for entity in discharge_target if isinstance(entity, str)}
        for key in registers:
            reg_name = registers[key].get("name", "")
            value = registers[key].get("value", None)
            ha_name = regname_to_ha(reg_name)

            if "number.{}_gecloud_{}_{}".format(self.prefix, device, ha_name).lower() in discharge_target:
                continue

            if not leaf and (("export_soc_percent_limit" in ha_name) or ("discharge_soc_percent_limit" in ha_name) or ("lower_soc_percent_limit" in ha_name)):
                if not value or value > 4:
                    self.log("GECloud: Setting {} to 4% for {}, previous value was {}".format(ha_name, device, value))
                    result = await self.async_write_inverter_setting(device, key, 4)
                    if result and ("value" in result):
                        registers[key]["value"] = result["value"]
                        await self.publish_registers(device, self.settings[device], select_key=key)
                        changed = True
                    else:
                        self.log("GECloud: Warn: Failed to set {} for {}".format(ha_name, device))
            if ("inverter_max_output_active_power_percent" in ha_name) or ("ac_charge_upper_percent_limit" in ha_name) or ("_upper_soc_percent_limit" in ha_name):
                if "enable_" in ha_name:
                    continue

                if not value or value < 100:
                    self.log("GECloud: Setting {} to 100% for {}, previous value was {}".format(ha_name, device, value))
                    result = await self.async_write_inverter_setting(device, key, 100)
                    if result and ("value" in result):
                        registers[key]["value"] = result["value"]
                        await self.publish_registers(device, self.settings[device], select_key=key)
                        changed = True
                    else:
                        self.log("GECloud: Warn: Failed to set {} for {}".format(ha_name, device))
            if "charge_up_to_percent" in ha_name:
                if not value or value < 100:
                    self.log("GECloud: Setting {} to 100% for {}, previous value was {}".format(ha_name, device, value))
                    result = await self.async_write_inverter_setting(device, key, 100)
                    if result and ("value" in result):
                        registers[key]["value"] = result["value"]
                        await self.publish_registers(device, self.settings[device], select_key=key)
                        changed = True
                    else:
                        self.log("GECloud: Warn: Failed to set {} for {}".format(ha_name, device))
            if "discharge_down_to_percent" in ha_name and not leaf:
                # 4%, or the inverter's own minimum when that is higher: a 3-phase accepts no less than 5, and keeps 5
                # when 4 is written, so writing 4 there is repeated on every pass
                floor = register_min_value(registers[key].get("validation_rules", None))
                target = int(floor) if floor is not None and floor > 4 else 4
                if not value or value > target:
                    self.log("GECloud: Setting {} to {}% for {}, previous value was {}".format(ha_name, target, device, value))
                    result = await self.async_write_inverter_setting(device, key, target)
                    if result and ("value" in result):
                        registers[key]["value"] = result["value"]
                        await self.publish_registers(device, self.settings[device], select_key=key)
                        changed = True
                    else:
                        self.log("GECloud: Warn: Failed to set {} for {}".format(ha_name, device))
            # Reset the charge/discharge power percentage to 100% when a direct power register is
            # present, so that the power register (not the percentage) controls the rate. Match
            # discharge first as "discharge_power_rate" also contains the "charge_power_rate" substring.
            if ("inverter_discharge_power_percentage" in ha_name) or ("discharge_power_rate" in ha_name):
                if has_discharge_power and (not value or value < 100):
                    self.log("GECloud: Setting {} to 100% for {} as direct power register present, previous value was {}".format(ha_name, device, value))
                    result = await self.async_write_inverter_setting(device, key, 100)
                    if result and ("value" in result):
                        registers[key]["value"] = result["value"]
                        await self.publish_registers(device, self.settings[device], select_key=key)
                        changed = True
                    else:
                        self.log("GECloud: Warn: Failed to set {} for {}".format(ha_name, device))
            elif ("inverter_charge_power_percentage" in ha_name) or ("charge_power_rate" in ha_name):
                if has_charge_power and (not value or value < 100):
                    self.log("GECloud: Setting {} to 100% for {} as direct power register present, previous value was {}".format(ha_name, device, value))
                    result = await self.async_write_inverter_setting(device, key, 100)
                    if result and ("value" in result):
                        registers[key]["value"] = result["value"]
                        await self.publish_registers(device, self.settings[device], select_key=key)
                        changed = True
                    else:
                        self.log("GECloud: Warn: Failed to set {} for {}".format(ha_name, device))
            # Reset AC charge start and end times to 00:00 to disable
            for charge_id in range(2, 11) if not leaf else ():
                if (
                    ("ac_charge_{}_start_time".format(charge_id) in ha_name)
                    or ("ac_charge_{}_end_time".format(charge_id) in ha_name)
                    or ("dc_discharge_{}_start_time".format(charge_id) in ha_name)
                    or ("dc_discharge_{}_end_time".format(charge_id) in ha_name)
                ):
                    if value and value != "00:00":
                        self.log("GECloud: Setting {} to 00:00 for {}, previous value was {}".format(ha_name, device, value))
                        result = await self.async_write_inverter_setting(device, key, "00:00")
                        if result and ("value" in result):
                            registers[key]["value"] = result["value"]
                            await self.publish_registers(device, self.settings[device], select_key=key)
                            changed = True
                        else:
                            self.log("GECloud: Warn: Failed to set {} for {}".format(ha_name, device))
            # Matched by substring as GE spells this family inconsistently across firmware, but the
            # AC charge *upper limit* switch shares the prefix under at least three names
            # (enable_ac_charge_upper_percent_limit, enable_ac_charge_1_upper_soc_percent_limit and
            # enable_ac_charge_upper_limit) and is a different control, so limit registers are excluded.
            if ("enable_ac_charge" in ha_name) and ("limit" not in ha_name) and has_force_charge and not leaf:
                if value:
                    # Already on, so nothing was written and there is no change to report.
                    continue
                self.log("GECloud: Enabling AC charge for {} as enable_force_charge is the scheduled charge control, current value is {}".format(device, value))
                result = await self.async_write_inverter_setting(device, key, True)
                if result and ("value" in result):
                    registers[key]["value"] = result["value"]
                    await self.publish_registers(device, self.settings[device], select_key=key)
                    changed = True
                else:
                    self.log("GECloud: Warn: Failed to enable AC charge for {}".format(device))
                continue
            if "real_time_control" in ha_name:
                if self.ems_device:
                    # RTC is on the EMS, not the individual inverters — skip
                    continue
                if value:
                    self.log("GECloud: Real-time control already enabled for {}".format(device))
                    changed = True
                    continue
                else:
                    self.log("GECloud: Enabling real-time control for {} as current value is {}".format(device, value))
                result = await self.async_write_inverter_setting(device, key, True)
                if result and ("value" in result):
                    registers[key]["value"] = result["value"]
                    await self.publish_registers(device, self.settings[device], select_key=key)
                    changed = True
                else:
                    self.log("GECloud: Warn: Failed to enable real-time control for {}".format(device))
        changed |= await self.ensure_full_power_eco(device)
        return changed

    def full_power_eco_keys(self, device):
        """The Enable Eco Mode register keys of an inverter GE Cloud flags as exporting at full power in eco mode (none otherwise)"""
        if not self.full_power_discharge_eco(device) or self.ems_leaf(device):
            # Under an EMS a battery inverter's eco is held off instead (repair_ems_baseline)
            return []
        registers = self.settings.get(device, {})
        return [key for key in registers if regname_to_ha(registers[key].get("name", "") or "") == "enable_eco_mode"]

    async def ensure_full_power_eco(self, device):
        """
        Turn eco mode back on for an inverter that exports at full power in eco mode, if something turned it off.

        Such an inverter has no inverter_mode (see async_automatic_config), so Predbat never turns its eco off itself;
        this puts it back after anything else did - run with the default options and on leaving read only. Reads the
        cached settings, so costs no API call when eco is already on. Returns True if a write was made.
        """
        if not self.inverter_control or self.read_only_now():
            return False
        registers = self.settings.get(device, {})
        changed = False
        for key in self.full_power_eco_keys(device):
            if register_switch_on(registers[key].get("value", None)):
                continue
            self.log("GECloud: Turning eco mode back on for {}, which exports at full power in eco mode".format(device))
            result = await self.async_write_inverter_setting(device, key, True)
            if result and ("value" in result):
                registers[key]["value"] = result["value"]
                await self.publish_registers(device, registers, select_key=key)
                changed = True
            else:
                self.log("GECloud: Warn: Failed to turn eco mode back on for {}".format(device))
        return changed

    async def publish_registers(self, device, registers, select_key=None):
        """
        Publish the registers
        """
        grid_only = charge_rate_grid_only([regname_to_ha(registers[key].get("name", None) or "") for key in registers])
        for key in registers:
            if select_key and key != select_key:
                continue
            reg_name = registers[key].get("name", None)
            validation_rules = registers[key].get("validation_rules", None)
            validation = registers[key].get("validation", None)
            value = registers[key].get("value", None)
            ha_name = regname_to_ha(reg_name)
            attributes = {}
            attributes["friendly_name"] = reg_name

            is_select_time = False
            is_select_options = False
            is_number = False
            is_switch = False
            options_text = []

            for validation_rule in validation_rules:
                if validation_rule.startswith("date_format:H:i"):
                    is_select_time = True
                    options_text = OPTIONS_TIME_FULL
                    # The register is held in the customer account timezone, publish it in the Predbat timezone
                    value = self.register_time_to_local(value)
                    if isinstance(value, str) and len(value) == 5:
                        value = value + ":00"
                    attributes["device_class"] = "time"
                    attributes["state_class"] = "measurement"

                if validation_rule.startswith("boolean"):
                    is_switch = True
                if validation_rule == "writeonly":
                    is_switch = True

                if validation_rule.startswith("in:"):
                    is_select_options = True
                    options_text = validation_rule.split(":")[1].split(",")
                    attributes["state_class"] = "measurement"

                if validation_rule.startswith("between:"):
                    is_number = True
                    range_min, range_max = validation_rule.split(":")[1].split(",")
                    attributes["min"] = range_min
                    attributes["max"] = range_max
                    attributes["state_class"] = "measurement"
                    if "%" in reg_name:
                        attributes["device_class"] = "battery"
                        attributes["unit_of_measurement"] = "%"
                    elif "_power_percent" in ha_name or "_power_rate" in ha_name:
                        attributes["device_class"] = "power_factor"
                        attributes["unit_of_measurement"] = "%"
                    elif "_power" in ha_name:
                        attributes["device_class"] = "power"
                        attributes["unit_of_measurement"] = "W"
                    # Tells Predbat this rate cannot stop solar charging, so no Freeze Export (#5082)
                    if grid_only and is_charge_rate_percent_register(ha_name):
                        attributes["grid_charge_only"] = True

            if isinstance(validation, str) and validation.startswith(VALIDATION_OPTIONS_PREFIX):
                validation_options = parse_validation_options(validation)
                if validation_options is None:
                    # Warn once per register, this runs on every settings refresh
                    if (device, key) not in self.validation_parse_warned:
                        self.log("GECloud: Warn: Unable to parse options for setting {} {} from validation '{}'".format(device, key, validation))
                        self.validation_parse_warned.add((device, key))
                else:
                    options_text = validation_options

            if is_select_time or is_select_options:
                entity_name = f"select.{self.prefix}_gecloud_{device}"
                entity_id = entity_name + "_" + ha_name
                entity_id = entity_id.lower()
                attributes["options"] = options_text
                self.dashboard_item(entity_id, state=value, attributes=attributes, app="gecloud")
                self.register_entity_map[entity_id] = {"device": device, "key": key, "time": is_select_time}
            elif is_number:
                entity_name = f"number.{self.prefix}_gecloud_{device}"
                entity_id = entity_name + "_" + ha_name
                entity_id = entity_id.lower()
                self.dashboard_item(entity_id, state=value, attributes=attributes, app="gecloud")
                self.register_entity_map[entity_id] = {"device": device, "key": key}
            elif is_switch:
                entity_name = f"switch.{self.prefix}_gecloud_{device}"
                entity_id = entity_name + "_" + ha_name
                entity_id = entity_id.lower()
                state = register_switch_on(value)
                self.dashboard_item(entity_id, state="on" if state else "off", attributes=attributes, app="gecloud")
                self.register_entity_map[entity_id] = {"device": device, "key": key}

    async def async_automatic_config(self, devices):
        """
        Automatically configure predbat using GE Cloud auto-detected devices.
        'devices' is a dict with keys:
          - "ems": the EMS device serial
          - "gateway": the gateway serial
          - "battery": list of battery inverter serials (for battery-specific sensors)

        GE Cloud never writes an inverter binding itself: it opts in to the discovery coordinator, which
        configures the inverters from this component's discovery report, and check_automatic_config() then
        compares that with _legacy_bindings(). With no coordinator (a bare base) it logs one warning and
        configures nothing. The rest is the log. ge_cloud_serial and ge_cloud_data are not written: GE Cloud Data
        takes its serial, and whether the site is behind an EMS, from this component's discovery records
        (GECloudData.resolve_serial() / behind_ems()). The inverter_hybrid switch is discovery's: the records report hybrid from each
        device's model (build_discovery()) and the coordinator sets the switch from them.
        """
        if not devices or not devices["battery"]:
            self.log("GECloud: Warn: No battery devices found, cannot auto-configure")
            return

        bound, facts = self._legacy_plan(devices)
        batteries = facts["batteries"]
        num_inverters = facts["num_inverters"]
        features = facts["features"]

        self.log("GECloud: Discovery configures the inverters from this component's report; apps.yaml inverter entries are replaced")
        self.log(
            "GECloud: detected features - charge rate: {}, discharge rate: {}, charge power percent: {}, discharge power percent: {}, pause battery: {}, pause start time: {}, discharge target soc: {}, force charge: {}".format(
                features["charge_rate"],
                features["discharge_rate"],
                features["charge_power_percent"],
                features["discharge_power_percent"],
                features["pause_battery"],
                features["pause_start_time"],
                features["discharge_target_soc"],
                features["force_charge"],
            )
        )

        skip_settings = ("load_today",) if self.get_arg("ge_cloud_load_today_ignore", default=False) else ()
        include_pv_only = bool(self.get_arg("ge_cloud_automatic_split_pv", default=False))
        if self.allow_automatic_config(skip_settings=skip_settings, keep_user_settings=GE_CLOUD_KEEP_USER_SETTINGS, include_pv_only=include_pv_only, reset_settings=GE_CLOUD_RESET_SETTINGS):
            self._note_kept_user_settings(bound)
            # The coordinator configures args when it has this component's report. File it now rather than at the
            # end of the cycle: run() reads the control registers next, and finds them by the entities args name
            self.refresh_discovery()
        elif not self.automatic_unavailable_warned:
            self.automatic_unavailable_warned = True
            self.log("Warn: GECloud: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured")

        # The site's grid export limit, published per inverter as its share of the site total. An
        # export_limit the user wrote in apps.yaml wins, including a zero one (the coordinator keeps it and
        # _note_kept_user_settings() says so), and a site with no enabled limit leaves Predbat's own default in place.
        if self.site_export_limit is not None:
            self.log("GECloud: Auto-configured export_limit from site {}: {}W shared across {} logical inverter(s)".format(self.site_id, self.site_export_limit, num_inverters))
        elif self.get_arg("export_limit", default=None, indirect=False) is None:
            self.log("GECloud: No site grid export limit found and none configured; set export_limit explicitly if your grid connection is capped below the inverter rating")

        shared_ct = facts["shared_ct"]
        if shared_ct is not None:
            has_shared_ct, reason = shared_ct
            if has_shared_ct:
                self.log("GECloud: Multiple inverters sharing a single CT clamp detected ({}) — using first inverter only for grid and load measurements".format(reason))
            else:
                self.log("GECloud: Multiple inverters detected, using all inverters for grid and load measurements ({})".format(reason))

        # GE Cloud Data reads the EMS (composition "ems") and its serial from this component's discovery records
        # itself (GECloudData.behind_ems() / resolve_serial()), so neither ge_cloud_data nor ge_cloud_serial is written here
        if devices["ems"]:
            self.log("GECloud: EMS detected, using EMS for control")

        # The inverter_hybrid switch is not set here: each record reports hybrid from its device's model
        # (build_discovery()) and the discovery coordinator sets the switch from the records

        self.log("GECloud: Automatic configuration complete")

    def _note_kept_user_settings(self, bound):
        """
        Log, once per setting, that the user's apps.yaml value of a GE_CLOUD_KEEP_USER_SETTINGS setting is kept.

        The note set_arg_auto(..., overwrite=False) logged when GE Cloud still wrote its own bindings, given the
        same way now that the coordinator keeps that value (keep_user_settings): only where apps.yaml sets the
        setting to something other than what GE Cloud would bind, and sharing set_arg_auto's once-per-key record.
        """
        for setting in GE_CLOUD_KEEP_USER_SETTINGS:
            if setting in bound:
                self.note_apps_yaml_override(setting, bound[setting], overwrite=False)

    def _legacy_bindings(self, devices):
        """
        What the previous automatic configuration bound: {setting: value}, the last write winning, None meaning "delete the key". Pure - writes nothing.

        The previous automatic configuration, kept only so check_automatic_config() can compare against it; to
        be removed once discovery is trusted. These are the inverter bindings async_automatic_config() used to
        write itself, with its guards (ge_cloud_load_today_ignore, the site export limit, the CT and split-PV
        options) and without the settings it also wrote that are not bindings (ge_cloud_serial, ge_cloud_data) or any log line. {} when there
        is no battery device. apply_legacy_bindings() applies it to args with the rules it was written by.
        """
        if not devices or not devices.get("battery"):
            return {}
        return self._legacy_plan(devices)[0]

    def _legacy_plan(self, devices):
        """
        (bound, facts) for a devices dict with at least one battery: the old automatic configuration's bindings, and what its log reports.

        The previous automatic configuration, kept only so check_automatic_config() can compare against it; to
        be removed once discovery is trusted. async_automatic_config() still reads facts for its log lines.
        bound is _legacy_bindings(), in the order the old code first wrote each setting. facts holds
        batteries and num_inverters (the logical inverters), features (the fleet-wide register
        sniff the "detected features" line logs) and shared_ct: None unless several inverters and no EMS, else
        (shared, reason) for the CT clamp line. Reads settings, info, devices and config; writes nothing.
        """
        bound = {}
        pvs = devices.get("pv", [])
        # Only use the gateway as main control if we have multiple batteries
        batteries, num_inverters = self.logical_inverters(devices)

        # Do we have a charge/discharge power percentage setting?
        has_charge_rate = False
        has_discharge_rate = False
        has_charge_power_percent = False
        has_discharge_power_percent = False
        has_pause_start_time = False
        has_discharge_target_soc = False
        has_pause_battery = False
        has_force_charge = False
        for device in batteries:
            registers = self.settings.get(device, {})
            for key in registers:
                reg_name = registers[key].get("name", "")
                ha_name = regname_to_ha(reg_name)
                if "battery_charge_power" in ha_name:
                    has_charge_rate = True
                if "battery_discharge_power" in ha_name:
                    has_discharge_rate = True
                if "inverter_charge_power_percentage" in ha_name or "charge_power_rate" in ha_name:
                    has_charge_power_percent = True
                if "inverter_discharge_power_percentage" in ha_name or "discharge_power_rate" in ha_name:
                    has_discharge_power_percent = True
                if "pause_battery_start_time" in ha_name:
                    has_pause_start_time = True
                if "dc_discharge_1_lower_soc_percent_limit" in ha_name:
                    has_discharge_target_soc = True
                if "pause_battery" in ha_name:
                    has_pause_battery = True
                if "enable_force_charge" in ha_name:
                    has_force_charge = True

        def register_names(device):
            """Return HA-format register names for a specific device."""
            names = set()
            for key in self.settings.get(device, {}):
                reg_name = self.settings[device][key].get("name", "")
                names.add(regname_to_ha(reg_name))
            return names

        register_names_by_device = {device: register_names(device) for device in batteries}

        def first_existing_entity(domain, device, candidates):
            """Return the first entity ID whose suffix exists in this device registers."""
            register_names = register_names_by_device.get(device, set())
            for candidate in candidates:
                if candidate in register_names:
                    return f"{domain}.{self.prefix}_gecloud_{device}_{candidate}"
            return None

        def build_entities(domain, candidates):
            """Build per-device entity IDs from candidate suffixes, or None if none exist."""
            entities = [first_existing_entity(domain, device, candidates) for device in batteries]
            if all(entity is None for entity in entities):
                return None
            return entities

        bound["inverter_type"] = ["GEC" for _ in range(num_inverters)]
        bound["num_inverters"] = num_inverters
        # An inverter GE Cloud flags as discharging at full power in eco mode exports with eco left on, so it gets no
        # inverter_mode: adjust_inverter_mode() then has nothing to turn off, and an export costs no eco writes. Eco is
        # held on for it by ensure_full_power_eco() instead. One without the flag needs eco off to export.
        eco_entities = build_entities("switch", ["enable_eco_mode"])
        if eco_entities is not None:
            eco_entities = [None if self.full_power_discharge_eco(device) else entity for device, entity in zip(batteries, eco_entities)]
        bound["inverter_mode"] = eco_entities
        if not self.get_arg("ge_cloud_load_today_ignore", default=False):
            bound["load_today"] = [f"sensor.{self.prefix}_gecloud_{device}_consumption_total" for device in batteries]
        bound["import_today"] = [f"sensor.{self.prefix}_gecloud_{device}_grid_import_total" for device in batteries]
        bound["export_today"] = [f"sensor.{self.prefix}_gecloud_{device}_grid_export_total" for device in batteries]
        bound["charge_rate"] = build_entities("number", ["battery_charge_power"])
        bound["battery_rate_max"] = [f"sensor.{self.prefix}_gecloud_{device}_max_charge_rate" for device in batteries]
        bound["discharge_rate"] = build_entities("number", ["battery_discharge_power"])
        bound["battery_power"] = [f"sensor.{self.prefix}_gecloud_{device}_battery_power" for device in batteries]
        bound["load_power"] = [f"sensor.{self.prefix}_gecloud_{device}_consumption_power" for device in batteries]
        bound["grid_power"] = [f"sensor.{self.prefix}_gecloud_{device}_grid_power" for device in batteries]
        bound["soc_percent"] = [f"sensor.{self.prefix}_gecloud_{device}_battery_percent" for device in batteries]
        bound["soc_max"] = [f"sensor.{self.prefix}_gecloud_{device}_battery_size" for device in batteries]
        bound["reserve"] = build_entities("number", ["battery_reserve_percent_limit", "battery_reserve_percent"])
        bound["inverter_time"] = [f"sensor.{self.prefix}_gecloud_{device}_time" for device in batteries]
        bound["charge_start_time"] = [f"select.{self.prefix}_gecloud_{device}_ac_charge_1_start_time" for device in batteries]
        bound["charge_end_time"] = [f"select.{self.prefix}_gecloud_{device}_ac_charge_1_end_time" for device in batteries]
        bound["charge_limit"] = build_entities("number", ["ac_charge_upper_percent_limit", "ac_charge_1_upper_soc_percent_limit"])
        bound["charge_limit_enable"] = build_entities("switch", ["enable_ac_charge_upper_percent_limit", "enable_ac_charge_1_upper_soc_percent_limit"])
        bound["discharge_start_time"] = [f"select.{self.prefix}_gecloud_{device}_dc_discharge_1_start_time" for device in batteries]
        bound["discharge_end_time"] = [f"select.{self.prefix}_gecloud_{device}_dc_discharge_1_end_time" for device in batteries]
        # On devices that expose both charge switches ("Enable AC Charge" and "Enable Force Charge")
        # it is Force Charge that gates the timed grid charge, so bind that as the per-slot control and
        # let enable_default_options hold AC Charge on as a static enable. Devices without a
        # enable_force_charge register keep their existing AC-charge binding (GH#5040).
        bound["scheduled_charge_enable"] = build_entities("switch", ["enable_force_charge", "ac_charge_enable", "enable_ac_charge"])
        bound["scheduled_discharge_enable"] = build_entities("switch", ["enable_dc_discharge", "enable_force_discharge"])
        bound["battery_temperature"] = [f"sensor.{self.prefix}_gecloud_{device}_battery_temperature" for device in batteries]
        bound["battery_scaling"] = [f"sensor.{self.prefix}_gecloud_{device}_battery_dod_soh" for device in batteries]
        bound["inverter_limit"] = [f"sensor.{self.prefix}_gecloud_{device}_max_inverter_rate" for device in batteries]

        # The site's grid export limit, published per inverter as its share of the site total; bound with
        # overwrite=False (GE_CLOUD_KEEP_USER_SETTINGS), so an export_limit the user wrote in apps.yaml wins
        if self.site_export_limit is not None:
            bound["export_limit"] = [f"sensor.{self.prefix}_gecloud_{device}_export_limit" for device in batteries]

        pv_devices = batteries + pvs if self.get_arg("ge_cloud_automatic_split_pv", default=False) else batteries
        bound["pv_today"] = [f"sensor.{self.prefix}_gecloud_{device}_solar_total" for device in pv_devices]
        bound["pv_power"] = [f"sensor.{self.prefix}_gecloud_{device}_solar_power" for device in pv_devices]

        if len(batteries):
            bound["battery_temperature_history"] = f"sensor.{self.prefix}_gecloud_{batteries[0]}_battery_temperature"

        if has_pause_battery:
            bound["pause_mode"] = [f"select.{self.prefix}_gecloud_{device}_pause_battery" for device in batteries]
            if has_pause_start_time:
                bound["pause_start_time"] = [f"select.{self.prefix}_gecloud_{device}_pause_battery_start_time" for device in batteries]
                bound["pause_end_time"] = [f"select.{self.prefix}_gecloud_{device}_pause_battery_end_time" for device in batteries]
        else:
            bound["pause_mode"] = None
            bound["pause_start_time"] = None
            bound["pause_end_time"] = None

        if has_discharge_target_soc:
            bound["discharge_target_soc"] = [f"number.{self.prefix}_gecloud_{device}_dc_discharge_1_lower_soc_percent_limit" for device in batteries]
        else:
            bound["discharge_target_soc"] = None

        # The percentage rate registers only win as the control when the direct power register is
        # absent. When both a power register and its percentage equivalent exist, the power register
        # is the primary control and the percentage is left at 100% (reset by enable_default_options).
        # Decided for each device on its own registers: a fleet can mix a unit with a power register
        # and a 3-phase one with only the percentage, and each then gets the control it has (#5359).
        def build_percent_entities(power_register, candidates):
            """Per-device percentage rate entity IDs for the devices with no power register, or None if none qualify."""
            entities = [None if power_register in register_names_by_device.get(device, set()) else first_existing_entity("number", device, candidates) for device in batteries]
            if all(entity is None for entity in entities):
                return None
            return entities

        bound["charge_rate_percent"] = build_percent_entities("battery_charge_power", ["inverter_charge_power_percentage", "charge_power_rate"])
        bound["discharge_rate_percent"] = build_percent_entities("battery_discharge_power", ["inverter_discharge_power_percentage", "discharge_power_rate"])

        bound["givtcp_rest"] = None

        # Detect shared CT clamp: when multiple inverters share a single physical grid CT clamp
        # (no dedicated external meters, or duplicate meter serial numbers), grid and load
        # measurements are identical across all inverters and must not be summed.
        # Apply the same "single source + zeros" pattern used by the EMS path.
        shared_ct = None
        if num_inverters > 1 and not devices.get("ems"):
            battery_meters = devices.get("battery_meters", {})
            all_meter_serials = []
            for bat in batteries:
                all_meter_serials.extend(battery_meters.get(bat, []))
            has_duplicate_serials = len(all_meter_serials) != len(set(all_meter_serials))
            has_shared_ct = False
            if has_duplicate_serials:
                has_shared_ct = True
                reason = "duplicate meter serials"
            else:
                reason = "meters are not duplicated"
            if self.get_arg("ge_cloud_automatic_split_ct", default=False):
                has_shared_ct = False
                reason = "split CT override"
            elif self.get_arg("ge_cloud_automatic_shared_ct", default=False):
                has_shared_ct = True
                reason = "shared CT override"
            shared_ct = (has_shared_ct, reason)
            if has_shared_ct:
                bound["grid_power"] = [f"sensor.{self.prefix}_gecloud_{batteries[0]}_grid_power"] + [0 for _ in range(num_inverters - 1)]
                bound["load_power"] = [f"sensor.{self.prefix}_gecloud_{batteries[0]}_consumption_power"] + [0 for _ in range(num_inverters - 1)]
                bound["import_today"] = [f"sensor.{self.prefix}_gecloud_{batteries[0]}_grid_import_total"]
                bound["export_today"] = [f"sensor.{self.prefix}_gecloud_{batteries[0]}_grid_export_total"]
                if not self.get_arg("ge_cloud_load_today_ignore", default=False):
                    bound["load_today"] = [f"sensor.{self.prefix}_gecloud_{batteries[0]}_consumption_total"]

        # reconfigure for EMS
        if devices["ems"]:
            ems = devices["ems"]
            bound["inverter_type"] = ["GEE" for _ in range(num_inverters)]
            if not self.get_arg("ge_cloud_load_today_ignore", default=False):
                bound["load_today"] = [f"sensor.{self.prefix}_gecloud_{ems}_consumption_derived_today"]
            bound["import_today"] = [f"sensor.{self.prefix}_gecloud_{ems}_grid_import_total"]
            bound["export_today"] = [f"sensor.{self.prefix}_gecloud_{ems}_grid_export_total"]
            bound["pv_today"] = [f"sensor.{self.prefix}_gecloud_{ems}_solar_total"]
            bound["charge_start_time"] = [f"select.{self.prefix}_gecloud_{ems}_charge_start_time_slot_1" for _ in range(num_inverters)]
            bound["charge_end_time"] = [f"select.{self.prefix}_gecloud_{ems}_charge_end_time_slot_1" for _ in range(num_inverters)]
            # No idle (demand) window on an EMS: its discharge slot 1 is left at 00:00-23:59, as the EMS
            # setup requires. adjust_idle_time writes a window from now to the next charge or export there,
            # and 00:00-00:00 when none is due until tomorrow, which bars the plant from discharging. The
            # same 00:00 end was then seen on a battery inverter's own DC discharge slot 1, credited to
            # Predbat's API key, with that inverter no longer discharging.
            bound["charge_limit"] = [f"number.{self.prefix}_gecloud_{ems}_charge_soc_percent_limit_1" for _ in range(num_inverters)]
            bound["discharge_start_time"] = [f"select.{self.prefix}_gecloud_{ems}_export_start_time_slot_1" for _ in range(num_inverters)]
            bound["discharge_end_time"] = [f"select.{self.prefix}_gecloud_{ems}_export_end_time_slot_1" for _ in range(num_inverters)]
            # The reserve is the EMS's discharge slot 1 target (in eco it does not go below it) and the export target its
            # export slot 1 target (reached, it stops exporting and carries on as normal) - never a battery inverter's own
            # reserve. The EMS charge target is the charge limit, so a battery inverter's upper limit switch is not bound:
            # repair_ems_baseline holds it at 100% and off.
            bound["reserve"] = [f"number.{self.prefix}_gecloud_{ems}_discharge_soc_percent_limit_1" for _ in range(num_inverters)]
            bound["discharge_target_soc"] = [f"number.{self.prefix}_gecloud_{ems}_export_soc_percent_limit_1" for _ in range(num_inverters)]
            bound["charge_limit_enable"] = None

            # EMS Produces the data for all inverters
            bound["battery_power"] = [f"sensor.{self.prefix}_gecloud_{ems}_battery_power"] + [0 for _ in range(num_inverters - 1)]
            bound["pv_power"] = [f"sensor.{self.prefix}_gecloud_{ems}_solar_power"] + [0 for _ in range(num_inverters - 1)]
            bound["load_power"] = [f"sensor.{self.prefix}_gecloud_{ems}_consumption_power"] + [0 for _ in range(num_inverters - 1)]
            bound["grid_power"] = [f"sensor.{self.prefix}_gecloud_{ems}_grid_power"] + [0 for _ in range(num_inverters - 1)]

        features = {
            "charge_rate": has_charge_rate,
            "discharge_rate": has_discharge_rate,
            "charge_power_percent": has_charge_power_percent,
            "discharge_power_percent": has_discharge_power_percent,
            "pause_battery": has_pause_battery,
            "pause_start_time": has_pause_start_time,
            "discharge_target_soc": has_discharge_target_soc,
            "force_charge": has_force_charge,
        }
        facts = {"batteries": batteries, "num_inverters": num_inverters, "features": features, "shared_ct": shared_ct}
        return bound, facts

    def check_automatic_config(self, slots):
        """
        Compare _legacy_bindings() with live args for these slots; log and return one line per unexpected difference.

        Called by the coordinator after a configure pass that wrote one of this component's slots. slots is
        the slot of each of this component's driven records in report order (None for one given no slot),
        so legacy logical inverter i is compared with args at slots[i]. A legacy logical inverter given no slot
        (slots[i] None, or slots too short) is one Warn line of its own and its per-slot entries are not
        compared. A legacy logical inverter another source configures (on the coordinator's standby list,
        discovery_standby()) is one Info line naming that source; it is not compared, and while any inverter is on
        standby neither are the site totals and site settings it would have fed. Per-slot lists are compared entry by entry, a legacy None meaning every one of this
        component's slots is None or absent; SUMMED_SETTINGS by order (the legacy entries, None left out,
        appear in the arg's list in the same order); scalars and SITE_SETTINGS directly; num_inverters not at
        all. A skipped setting is never compared: the legacy plan leaves load_today out exactly when
        ge_cloud_load_today_ignore skips it. A difference on a setting the GEE row dummies, a kept setting where
        the user's apps.yaml gives that slot a value, or one in GE_CLOUD_KNOWN_DIFFERENCES is logged at Info
        with its reason; any other is a Warn line, returned. Each distinct line is logged once for the life of
        the process, and "matches" is logged only when there is no Warn line.

        Threading contract: the coordinator calls this holding its configure lock, possibly on the main thread
        while this component's own thread is running. So it is synchronous, takes no lock, awaits nothing,
        does no I/O, never calls report_discovery(), refresh_discovery() or allow_automatic_config(), and only
        reads self.devices_dict, self.settings, self.info, self.site_export_limit, self.prefix, args, the
        apps.yaml snapshot (apps_yaml_value()) and, through get_arg(), the config flags the legacy plan follows
        (ge_cloud_load_today_ignore, ge_cloud_automatic_split_pv, ge_cloud_automatic_split_ct and
        ge_cloud_automatic_shared_ct). It changes no configuration and no component health, and never raises:
        a failure is logged at Info and gives [].
        """
        try:
            return self._check_automatic_config(slots)
        except Exception as e:
            self._log_check_once("Info: GECloud: could not compare the discovery configuration with the previous automatic configuration: {}".format(e))
            return []

    def _log_check_once(self, line):
        """Log one check_automatic_config() line the first time it is seen in this process."""
        if line not in self.automatic_check_logged:
            self.automatic_check_logged.add(line)
            self.log(line)

    def _check_automatic_config(self, slots):
        """The body of check_automatic_config(), which catches anything it raises."""
        devices = self.devices_dict
        if not devices or not devices.get("battery"):
            return []
        legacy, facts = self._legacy_plan(devices)
        slots = list(slots)
        args = self.args
        legacy_types = legacy.get("inverter_type") or []
        warnings = []
        known = []
        # Inverters another source reports and configures (the coordinator's standby): nothing of this component's is bound
        # for them, so their slot and the site totals they would have fed are not compared
        standby = {entry.get("device_id"): entry.get("active_source") for entry in self.discovery_standby()}
        standby_indexes = set()

        for index, device in enumerate(facts["batteries"]):
            active = standby.get("gecloud:{}".format(device))
            if active is not None:
                standby_indexes.add(index)
                self._log_check_once("Info: GECloud: inverter {} ({}) is configured from {}, which reports the same inverter".format(index, device, active))
                continue
            if slot_value(slots, index) is None:
                line = "Warn: GECloud: discovery gave inverter {} ({}) no slot, the previous automatic configuration would configure it".format(index, device)
                warnings.append(line)
                self._log_check_once(line)

        def differs(setting, where, actual, expected, index=None, slot=None):
            """Classify and log one difference; index is the legacy logical inverter and slot its args slot, when the setting is per slot."""
            inverter_type = slot_value(legacy_types, index) if index is not None else None
            if setting in GE_CLOUD_DUMMIED_SETTINGS.get(inverter_type, ()):
                reason = "inverter.py replaces it with a dummy for {}, so the discovery record leaves it out".format(inverter_type)
            elif setting in GE_CLOUD_KEEP_USER_SETTINGS and slot is not None and self._user_keeps(setting, slot):
                # Kept where apps.yaml gives the slot a value, or gives the setting one single value for every slot, as the
                # coordinator keeps it; with none there it is a real finding
                reason = "the user's apps.yaml value for the slot is kept"
            else:
                reason = GE_CLOUD_KNOWN_DIFFERENCES.get(setting)
            if reason is not None:
                known.append(setting)
                self._log_check_once("Info: GECloud: discovery differs on {} ({}): {} is {}, the previous automatic configuration would set {}".format(setting, reason, where, actual, expected))
            else:
                line = "Warn: GECloud: discovery set {} to {}, the previous automatic configuration would set {}".format(where, actual, expected)
                warnings.append(line)
                self._log_check_once(line)

        for setting, value in legacy.items():
            if setting == "num_inverters":
                continue
            live = args.get(setting)
            if value is None:
                for index, slot in enumerate(slots):
                    if slot is not None and slot_value(live, slot) is not None:
                        differs(setting, "{}[{}]".format(setting, slot), slot_value(live, slot), None, index, slot)
                if setting in GE_CLOUD_DELETED_SETTINGS:
                    entries = live if isinstance(live, (list, tuple)) else [live]
                    if any(entry is not None for position, entry in enumerate(entries) if position not in slots):
                        differs(setting, setting, live, None)
            elif standby_indexes and (setting in SITE_SETTINGS or setting in SUMMED_SETTINGS or not isinstance(value, list)):
                continue
            elif setting in SITE_SETTINGS or not isinstance(value, list):
                if live != value:
                    differs(setting, setting, live, value)
            elif setting in SUMMED_SETTINGS:
                entries = iter(live if isinstance(live, (list, tuple)) else ([] if live is None else [live]))
                # A subsequence: each legacy entry is found, in order, in what is left of the live list
                if not all(any(entry == candidate for candidate in entries) for entry in value if entry is not None):
                    differs(setting, setting, live, value)
            else:
                for index, expected in enumerate(value):
                    slot = slots[index] if index < len(slots) else None
                    if slot is not None and slot_value(live, slot) != expected:
                        differs(setting, "{}[{}]".format(setting, slot), slot_value(live, slot), expected, index, slot)

        if not warnings:
            self.log("Info: GECloud: discovery configuration matches the previous automatic configuration{}".format(" apart from {} known difference(s)".format(len(known)) if known else ""))
        return warnings

    def _user_keeps(self, setting, slot):
        """Whether the user's apps.yaml value of a kept setting holds at this slot: a single value (not a list) holds for every slot, a list only where its entry is set."""
        value = self.apps_yaml_value(setting)
        if value is not None and not isinstance(value, (list, tuple)):
            return True
        return slot_value(value, slot) is not None

    def _register_features(self, device):
        """
        The register features async_automatic_config() sniffs for, as this one device reports them.

        The same substrings as its sniffing loop, but scoped to this device's own settings rather
        than ORed across the fleet: automatic_config() gates pause_mode, pause_start_time/end_time
        and discharge_target_soc for every device on what ANY device reports, while a discovery
        record describes only its own device (spec D10). The percentage rate controls are bound
        per device by both (#5359).
        """
        features = {"charge_rate": False, "discharge_rate": False, "charge_power_percent": False, "discharge_power_percent": False, "pause_start_time": False, "discharge_target_soc": False, "pause_battery": False}
        for register in self.settings.get(device, {}).values():
            ha_name = regname_to_ha(register.get("name", ""))
            if "battery_charge_power" in ha_name:
                features["charge_rate"] = True
            if "battery_discharge_power" in ha_name:
                features["discharge_rate"] = True
            if "inverter_charge_power_percentage" in ha_name or "charge_power_rate" in ha_name:
                features["charge_power_percent"] = True
            if "inverter_discharge_power_percentage" in ha_name or "discharge_power_rate" in ha_name:
                features["discharge_power_percent"] = True
            if "pause_battery_start_time" in ha_name:
                features["pause_start_time"] = True
            if "dc_discharge_1_lower_soc_percent_limit" in ha_name:
                features["discharge_target_soc"] = True
            if "pause_battery" in ha_name:
                features["pause_battery"] = True
        return features

    def _first_register(self, device, candidates):
        """The first candidate register name this device's own settings report, or None - the choice async_automatic_config()'s first_existing_entity() makes."""
        names = {regname_to_ha(register.get("name", "")) for register in self.settings.get(device, {}).values()}
        return next((candidate for candidate in candidates if candidate in names), None)

    def _shared_ct(self, devices, batteries):
        """
        Whether async_automatic_config() reads grid and load from the first inverter only, as it does
        when several inverters share one CT clamp. A copy of its detection (a duplicated meter serial)
        and of its two override settings, split winning over shared.
        """
        if len(batteries) <= 1 or devices.get("ems"):
            return False
        battery_meters = devices.get("battery_meters") or {}
        meter_serials = []
        for battery in batteries:
            meter_serials.extend(battery_meters.get(battery) or [])
        if self.get_arg("ge_cloud_automatic_split_ct", default=False):
            return False
        if self.get_arg("ge_cloud_automatic_shared_ct", default=False):
            return True
        return len(meter_serials) != len(set(meter_serials))

    def _export_limit_share(self, device):
        """This logical inverter's equal share of the site grid export limit - the value publish_site_export_limit() publishes - or None."""
        if self.site_export_limit is None or device not in self.site_inverters:
            return None
        return dp2(self.site_export_limit / len(self.site_inverters))

    def _device_entities(self, devices, batteries, index, inverter_type):
        """
        The `entities` discovery container for logical inverter `index`: every setting
        async_automatic_config() binds for it, keyed by Predbat setting name.

        Built with the entity-name patterns and the per-device register choice async_automatic_config()
        uses, applied in its order and with its later overrides (the shared-CT and EMS
        reconfigurations), so each descriptor records the entity actually chosen for this device. Where
        it binds a list shorter than the fleet (import_today on a shared CT), this device has no
        entry; where it binds 0 in place of a sensor, the descriptor is a value stand-in.

        Two deliberate differences, both spec decisions: the pause, discharge-target and percentage
        rate controls follow this device's own registers, not automatic_config()'s "any device has it"
        gate (D10), and load_today is carried even when the user set ge_cloud_load_today_ignore (D11).

        Left out: settings inverter.py replaces with a dummy for this type
        (GE_CLOUD_DUMMIED_SETTINGS), and those that are not facts about the inverter (inverter_type,
        num_inverters, ge_cloud_serial, ge_cloud_data, givtcp_rest and the None resets).
        """
        device = batteries[index]
        stem = "{}_gecloud_".format(self.prefix)
        features = self._register_features(device)
        time_select = {"domain": "select", "format": GE_CLOUD_TIME_SELECT_FORMAT}
        entities = {}

        def sensor(setting, serial, suffix, **fields):
            """Bind a setting Predbat only reads to one of this component's sensors."""
            entities[setting] = dict({"entity_id": "sensor.{}{}_{}".format(stem, serial, suffix), "access": "r"}, **fields)

        def control(setting, platform, serial, suffix, **fields):
            """Bind a setting Predbat writes to one of this component's register entities."""
            entities[setting] = dict({"entity_id": "{}.{}{}_{}".format(platform, stem, serial, suffix), "access": "rw"}, **fields)

        def register(setting, platform, candidates, **fields):
            """Bind the first candidate register this device reports, as build_entities() does; nothing when it reports none."""
            name = self._first_register(device, candidates)
            if name is not None:
                control(setting, platform, device, name, **fields)

        # As async_automatic_config: no inverter_mode for an inverter that exports at full power in eco mode
        if not self.full_power_discharge_eco(device):
            register("inverter_mode", "switch", ["enable_eco_mode"], domain="switch")
        sensor("load_today", device, "consumption_total")
        sensor("import_today", device, "grid_import_total")
        sensor("export_today", device, "grid_export_total")
        register("charge_rate", "number", ["battery_charge_power"], unit="W")
        sensor("battery_rate_max", device, "max_charge_rate")
        register("discharge_rate", "number", ["battery_discharge_power"], unit="W")
        sensor("battery_power", device, "battery_power")
        sensor("load_power", device, "consumption_power")
        sensor("grid_power", device, "grid_power")
        sensor("soc_percent", device, "battery_percent")
        sensor("soc_max", device, "battery_size")
        register("reserve", "number", ["battery_reserve_percent_limit", "battery_reserve_percent"])
        sensor("inverter_time", device, "time", format=GE_CLOUD_CLOCK_FORMAT)
        control("charge_start_time", "select", device, "ac_charge_1_start_time", **time_select)
        control("charge_end_time", "select", device, "ac_charge_1_end_time", **time_select)
        register("charge_limit", "number", ["ac_charge_upper_percent_limit", "ac_charge_1_upper_soc_percent_limit"])
        register("charge_limit_enable", "switch", ["enable_ac_charge_upper_percent_limit", "enable_ac_charge_1_upper_soc_percent_limit"])
        control("discharge_start_time", "select", device, "dc_discharge_1_start_time", **time_select)
        control("discharge_end_time", "select", device, "dc_discharge_1_end_time", **time_select)
        register("scheduled_charge_enable", "switch", ["enable_force_charge", "ac_charge_enable", "enable_ac_charge"])
        register("scheduled_discharge_enable", "switch", ["enable_dc_discharge", "enable_force_discharge"])
        sensor("battery_temperature", device, "battery_temperature")
        sensor("battery_scaling", device, "battery_dod_soh")
        sensor("inverter_limit", device, "max_inverter_rate")
        if self.site_export_limit is not None:
            sensor("export_limit", device, "export_limit")
        sensor("pv_today", device, "solar_total")
        sensor("pv_power", device, "solar_power")
        if index == 0:
            sensor("battery_temperature_history", device, "battery_temperature")
        if features["pause_battery"]:
            control("pause_mode", "select", device, "pause_battery", domain="select")
            if features["pause_start_time"]:
                control("pause_start_time", "select", device, "pause_battery_start_time", domain="select")
                control("pause_end_time", "select", device, "pause_battery_end_time", domain="select")
        if features["discharge_target_soc"]:
            control("discharge_target_soc", "number", device, "dc_discharge_1_lower_soc_percent_limit")
        if features["charge_power_percent"] and not features["charge_rate"]:
            register("charge_rate_percent", "number", ["inverter_charge_power_percentage", "charge_power_rate"], unit="%")
        if features["discharge_power_percent"] and not features["discharge_rate"]:
            register("discharge_rate_percent", "number", ["inverter_discharge_power_percentage", "discharge_power_rate"], unit="%")

        if self._shared_ct(devices, batteries) and index > 0:
            entities["grid_power"] = {"value": 0, "access": "r"}
            entities["load_power"] = {"value": 0, "access": "r"}
            for setting in ("import_today", "export_today", "load_today"):
                entities.pop(setting, None)

        ems = devices.get("ems")
        if ems:
            for setting, suffix in (("load_today", "consumption_derived_today"), ("import_today", "grid_import_total"), ("export_today", "grid_export_total"), ("pv_today", "solar_total")):
                entities.pop(setting, None)
                if index == 0:
                    sensor(setting, ems, suffix)
            control("charge_start_time", "select", ems, "charge_start_time_slot_1", **time_select)
            control("charge_end_time", "select", ems, "charge_end_time_slot_1", **time_select)
            control("charge_limit", "number", ems, "charge_soc_percent_limit_1")
            control("discharge_start_time", "select", ems, "export_start_time_slot_1", **time_select)
            control("discharge_end_time", "select", ems, "export_end_time_slot_1", **time_select)
            # As async_automatic_config: reserve and export target on the EMS, no battery inverter upper limit switch
            control("reserve", "number", ems, "discharge_soc_percent_limit_1")
            control("discharge_target_soc", "number", ems, "export_soc_percent_limit_1")
            entities.pop("charge_limit_enable", None)
            for setting, suffix in (("battery_power", "battery_power"), ("pv_power", "solar_power"), ("load_power", "consumption_power"), ("grid_power", "grid_power")):
                if index == 0:
                    sensor(setting, ems, suffix)
                else:
                    entities[setting] = {"value": 0, "access": "r"}

        for setting in GE_CLOUD_DUMMIED_SETTINGS[inverter_type]:
            entities.pop(setting, None)
        return entities

    def _device_info_and_ratings(self, device):
        """
        The `info` and `ratings` discovery containers for one device, from its own device info blob.

        Drawn from the same self.info[device] blob publish_info() already turns into HA
        attributes, so a fact reported here can never disagree with what was published.
        Firmware is reported there as a per-board {"ARM": n, "DSP": n} dict; the `info`
        container only accepts strings, so it is flattened into one descriptive string here
        rather than silently dropped by the catalogue's validator. Ratings are keyed by the
        Predbat setting they rate: battery_rate_max (W) is the figure the max_charge_rate sensor
        publishes, soc_max (kWh) the figure the battery_size sensor publishes.
        """
        device_info = self.info.get(device, {}) or {}
        fields = device_info.get("info", {}) or {}
        info = {}
        model = fields.get("model")
        if isinstance(model, str) and model:
            info["model"] = model
        firmware = device_info.get("firmware_version")
        if isinstance(firmware, dict) and firmware:
            info["firmware"] = " ".join("{} {}".format(board, version) for board, version in sorted(firmware.items()))

        ratings = {}
        max_charge_rate = fields.get("max_charge_rate")
        if isinstance(max_charge_rate, (int, float)) and not isinstance(max_charge_rate, bool):
            ratings["battery_rate_max"] = max_charge_rate
        battery = fields.get("battery", {}) or {}
        capacity, voltage = battery.get("nominal_capacity"), battery.get("nominal_voltage")
        if isinstance(capacity, (int, float)) and isinstance(voltage, (int, float)) and not isinstance(capacity, bool) and not isinstance(voltage, bool):
            ratings["soc_max"] = dp2(capacity * voltage / 1000.0)
        return info, ratings

    def _device_meter_serial(self, devices, device):
        """The first CT/meter serial GE Cloud's own device-connections data reports for this device, or None."""
        meter_serials = (devices.get("battery_meters") or {}).get(device) or []
        return meter_serials[0] if meter_serials else None

    def _meter_cross_link(self, devices, device):
        """
        The `measures_meter` cross-link for this device, from its own CT/meter serial, or None when GE Cloud reports none.

        Computed before the record is built and passed to inverter_record(), so the record's whole
        shape is decided by the builder and nothing is patched into it afterwards. It reads only
        this device's own entry in GE Cloud's device-connections data (see _device_meter_serial).

        Deliberately a dangling cross-link, not a fabricated `meters` record: a `meters` section
        record in this design is a utility supply point (a direction, an MPAN in `account_ids`, a
        tariff) with its `device_id` derived from that account identity - a CT clamp physically
        attached to an inverter is hardware that measures a circuit, not a billing point, and does
        not fit that identity model. GivTCP, the reference reporter, reports no `meters` key at all
        for the same reason. Two devices agreeing on the same CT serial is still real, useful
        information - the shared-CT case gecloud.py's own automatic_config() detects - so the
        cross-link is set regardless; resolving it against a real supply-point meter once one is
        reported is exactly what the catalogue's `observations` layer is for, not this reporter.
        Devices GE Cloud never reported a meter serial for (PV-only devices, a gateway or EMS
        device fronting others) get None here, which the builder omits.
        """
        meter_serial = self._device_meter_serial(devices, device)
        if meter_serial is None:
            return None
        return "gecloud:meter:{}".format(meter_serial)

    def _device_hybrid(self, serials):
        """
        Whether the battery devices `serials` make a hybrid record, from each one's own model (utils.givenergy_model_is_hybrid).

        Used for a direct record, which passes its own device (an "ems" or "gateway" record is never hybrid). False
        when any is not hybrid, True when every one whose model is known is hybrid, None (the record leaves hybrid
        out) when no model is known.
        """
        known = []
        for serial in serials:
            fields = (self.info.get(serial, {}) or {}).get("info", {}) or {}
            hybrid = givenergy_model_is_hybrid(fields.get("model"))
            if hybrid is not None:
                known.append(hybrid)
        return all(known) if known else None

    def build_discovery(self):
        """
        Describe the discovered GE Cloud devices for the discovery catalogue.

        One inverter record per controlled battery device plus one per sensor-only PV device in
        `devices["pv"]` (`functions: ["solar"]`, no `inverter_type` - these are the extra devices
        `ge_cloud_automatic_split_pv` optionally wires in, but the catalogue reports them
        regardless of that flag, since it describes what is physically there, not how Predbat's
        apps.yaml happens to be wired).

        `composition` mirrors the exact precedence async_automatic_config() applies (its own
        `devices["ems"]` / `devices["gateway"]` checks at the top of that method, not
        re-implemented differently here): "ems" when an EMS device is present, "gateway" when a
        gateway fronts more than one battery - collapsing those battery records into one for the
        gateway itself, with the fronted serials recorded in the structural `serials` field -
        else "direct". async_automatic_config() itself is not called or modified.

        `measures_meter` is set from the device's own CT/meter serial where GE Cloud's device
        connections data reports one (see _meter_cross_link) - the same data
        async_automatic_config()'s shared-CT detection reads - so two devices sharing a meter
        serial show up in the catalogue as two inverters measuring the same meter. It is
        deliberately a dangling cross-link: `meters` is always returned empty here, since a CT
        clamp serial is not a utility supply point and does not fit that section's identity model
        (see _meter_cross_link).

        Each controlled record carries the type's literal `capabilities` (GE_CLOUD_CAPABILITIES) -
        less support_discharge_freeze where the device's own registers cannot hold one (#5082) -
        an `entities` map of every setting async_automatic_config() binds for that device (see
        _device_entities), and `ratings` under Predbat's setting names - including export_limit,
        this inverter's equal share of the site grid export limit (spec decision D7). PV-only
        records carry no capabilities - Predbat drives nothing on them - but do carry their
        generation, pv_power and pv_today, as read-only entities: the ids async_automatic_config()
        binds for them under ge_cloud_automatic_split_pv, reported whether or not that is set
        (spec D11, D12).

        Each controlled record reports `hybrid`: an "ems" or "gateway" record is always False (a GivEnergy Gateway
        fronts All-in-Ones or AC3s and an EMS AC-coupled inverters, none of them hybrid), and a direct record takes
        it from its own device's model (_device_hybrid()); the discovery coordinator sets inverter_hybrid from it.
        PV-only records carry none.

        Reporting is independent of self.automatic: the catalogue records what hardware GE Cloud
        found, not whether this component wired Predbat's apps.yaml to it - that distinction is
        what the report's own "automatic" flag is for.
        """
        devices = self.devices_dict or {}
        battery_devices = list(devices.get("battery") or [])
        gateway = devices.get("gateway")
        ems = devices.get("ems")

        composition = "direct"
        fronted_serials = None
        controlled = battery_devices
        if ems:
            composition = "ems"
        elif gateway and len(battery_devices) > 1:
            composition = "gateway"
            fronted_serials = list(battery_devices)
            controlled = [gateway]

        inverter_type = "GEE" if composition == "ems" else "GEC"

        inverters = []

        for index, device in enumerate(controlled):
            info, ratings = self._device_info_and_ratings(device)
            share = self._export_limit_share(device)
            if share is not None:
                ratings["export_limit"] = share
            capabilities = dict(GE_CLOUD_CAPABILITIES[inverter_type])
            if charge_rate_grid_only([regname_to_ha(register.get("name", None) or "") for register in self.settings.get(device, {}).values()]):
                # The type's row says Freeze Export works; this device's registers say it cannot (#5082)
                capabilities["support_discharge_freeze"] = False
            inverters.append(
                inverter_record(
                    "gecloud:{}".format(device),
                    connection="cloud",
                    online=status_fresh(self.status.get(device), self.now_utc_exact),
                    inverter_type=inverter_type,
                    composition=composition,
                    measures_meter=self._meter_cross_link(devices, device),
                    functions=["solar", "battery"],
                    capabilities=capabilities,
                    hardware_ids={"serial": device},
                    serials=fronted_serials,
                    info=info,
                    ratings=ratings,
                    entities=self._device_entities(devices, controlled, index, inverter_type),
                    # A GivEnergy Gateway fronts All-in-Ones or AC3s and an EMS AC-coupled inverters: never hybrid
                    hybrid=False if composition in ("ems", "gateway") else self._device_hybrid([device]),
                )
            )

        for device in devices.get("pv") or []:
            info, ratings = self._device_info_and_ratings(device)
            stem = "sensor.{}_gecloud_{}".format(self.prefix, device)
            inverters.append(
                inverter_record(
                    "gecloud:{}".format(device),
                    connection="cloud",
                    composition="direct",
                    functions=["solar"],
                    hardware_ids={"serial": device},
                    info=info,
                    ratings=ratings,
                    entities={"pv_power": {"entity_id": stem + "_solar_power", "access": "r"}, "pv_today": {"entity_id": stem + "_solar_total", "access": "r"}},
                )
            )

        chargers, cars = self._discovery_evc_records()

        # Always empty - see _meter_cross_link for why a CT clamp does not become a
        # fabricated meters record.
        return {"automatic": self.automatic and self.inverter_control, "automatic_chargers": False, "inverters": inverters, "meters": [], "chargers": chargers, "cars": cars}

    def discovery_device_id(self, uuid):
        """An EV charger's device_id in the discovery report, by its hardware serial, or None while it has none."""
        serial = self.evc_device.get(uuid, {}).get("serial_number", None)
        return "gecloud:{}".format(serial) if serial else None

    def _discovery_evc_records(self):
        """(chargers, cars) records for the GivEnergy EV chargers, in car order.

        One charger per charger in controlled_evc_devices() - those that have answered with a serial,
        in serial order, which the coordinator numbers the cars by - keyed "gecloud:{serial}" by the
        hardware serial. GE Cloud knows nothing about the vehicle, so each car is a stub. The entities are
        the four the coordinator writes the car settings from (car_charging_now follows the power sensor),
        named from the lower-cased serial as published. Their names are fixed by the serial, so none is left
        out for not having been published yet. The _evc_soc sensor is not among them.

        Never reported: the charger alias (user-chosen) and the GE Cloud uuid.
        """
        chargers = []
        cars = []
        for uuid in self.controlled_evc_devices():
            serial = str(self.evc_device[uuid]["serial_number"])
            stem = "{}_gecloud_{}".format(self.prefix, serial).lower()
            entities = {
                "car_charging_planned": {"entity_id": "binary_sensor." + stem + "_evc_car_connected", "domain": "binary_sensor", "access": "r"},
                "car_charging_plugged": {"entity_id": "binary_sensor." + stem + "_evc_car_plugged", "domain": "binary_sensor", "access": "r"},
                "car_charging_energy": {"entity_id": "sensor." + stem + "_evc_energy_active_import_register", "domain": "sensor", "access": "r"},
                "car_charging_power": {"entity_id": "sensor." + stem + "_evc_power_active_import", "domain": "sensor", "access": "r"},
            }
            charger, car = charger_with_stub_car(
                self.discovery_device_id(uuid),
                hardware_ids={"serial": serial},
                info={"vendor": "GivEnergy"},
                entities=entities,
                connection="cloud",
            )
            chargers.append(charger)
            cars.append(car)
        return chargers, cars

    @property
    def inverter_source(self):
        """Whether this component supplies inverter state, for Components.inverter_source_active() - not when it only serves the EV charger"""
        return self.inverter_monitor

    async def async_get_inverter_devices(self):
        """
        The inverter device list, or an empty one without asking the API when ge_cloud_direct is not set.

        Every inverter poll, write and report works from the list this returns, so leaving it empty is
        what keeps an EV charger only setup off the inverters entirely.
        """
        if not self.inverter_monitor:
            return {"gateway": None, "ems": None, "battery": [], "battery_meters": {}, "pv": [], "site_ids": {}}
        return await self.async_get_devices()

    def evc_control_enable(self):
        """Decide whether Predbat-led charger control should run, and say why when it will not.

        Control needs the EVC automatic configuration because a charger is driven from its
        own car's plan, and it is that configuration which establishes which charger is
        which car - without it, charger 1 could be told to follow a car it is not attached to.

        Only an explicit ge_cloud_evc_control: true turns it on. ge_cloud_automatic_evc alone
        does not, so an upgrade never starts driving a charger nobody asked Predbat to drive.
        """
        self.charger_control_active = False
        if not self.evc_control:
            return
        if not self.automatic_evc:
            self.log("GECloud: Warn: ge_cloud_evc_control needs ge_cloud_automatic_evc to map each charger to a car, EV charger control is disabled")
            return
        self.charger_control_active = True
        self.log("GECloud: Predbat-led EV charger control enabled")

    def read_only_now(self):
        """Is Predbat in read only mode - the live attribute rather than just the config arg.

        Other components force read only by setting the attribute without touching the arg,
        so read the attribute first and fall back to the switch for the window before it is set.
        """
        read_only = getattr(self.base, "set_read_only", None)
        if read_only is None:
            return self.get_state_wrapper("switch.{}_set_read_only".format(self.prefix), default="off") == "on"
        return bool(read_only)

    def controlled_evc_devices(self):
        """The chargers to drive, in serial order, which is the order they are reported to discovery."""
        known = [uuid for uuid in self.evc_device_list if self.evc_device.get(uuid, {}).get("serial_number", None)]
        return sorted(known, key=lambda uuid: str(self.evc_device[uuid]["serial_number"]))

    def price_poll_seconds(self):
        """Allow for GE Cloud charger control cadence."""
        return CHARGER_TICK_MINUTES * 60

    def price_snapshot(self, uuid):
        """Require recent charger telemetry and a state accepting start-charge."""
        polled = self.evc_status_polled_at.get(uuid)
        if not polled or not 0 <= (self.now_utc_exact - polled).total_seconds() <= self.status_poll_seconds:
            return None
        status = evc_status_key(self.evc_device[uuid].get("status"))
        if status not in ("preparing", "connected", "plugged_in", "suspendedev", "charging"):
            return None
        if not self.evc_status_current(uuid):
            # A reading before our command cannot confirm a stop or justify another start.
            # Keep checking the price and household budget every charger tick.
            return dict(start=False, active=True, busy=True)
        return dict(start=status in ("preparing", "connected", "plugged_in"), active=status in ("charging", "suspendedev"), busy=status == "charging")

    @writes
    async def price_start(self, uuid):
        """Ask GE Cloud to open the transaction."""
        await self.charger_control_send(uuid, True, 0)

    @writes
    async def price_restore(self, uuid, prior):
        """Stop the transaction we started, even if the status poll is delayed."""
        if evc_status_key(self.evc_device[uuid].get("status")) not in EVC_EMPTY_STATUSES:
            await self.charger_control_send(uuid, False, 0)
        return True

    def charger_control_chargers(self):
        """The chargers to drive, in serial order - see controlled_evc_devices()."""
        return [(uuid, uuid) for uuid in self.controlled_evc_devices()]

    def charger_control_device_id(self, key, handle):
        """The charger's device_id as build_discovery() reports it."""
        return self.discovery_device_id(key)

    def charger_control_car_plugged(self, uuid):
        """Is a car plugged in, for ending guest charging - only a status known to mean an empty
        charger counts as unplugged, so an offline or unknown blip does not end it."""
        return evc_status_key(self.evc_device[uuid].get("status", None)) not in EVC_EMPTY_STATUSES

    def charger_control_connected(self, uuid):
        """A charger with no car plugged in is left alone - commanding it would achieve nothing and every command costs a retry loop."""
        return self.evc_car_connected(self.evc_device[uuid].get("status", None))

    def evc_charging_now(self, uuid):
        """Does the charger report that it is delivering a charge right now."""
        return evc_status_key(self.evc_device[uuid].get("status", None)) == "charging"

    def evc_status_current(self, uuid):
        """Was the charger's status polled after Predbat's last command to it.

        Charger control ticks every CHARGER_TICK_MINUTES but the status is polled only every
        ge_cloud_status_poll_minutes, so a status from before a command says nothing about whether
        the command took (#6471).
        """
        sent = self.evc_command_at.get(uuid)
        polled = self.evc_status_polled_at.get(uuid)
        return sent is None or (polled is not None and polled > sent)

    def charger_control_drifted(self, uuid, charge):
        """Has a charger Predbat stopped started charging again - its own schedule, or plug and go.

        start-charge and stop-charge are one-off commands, so nothing stops the charger starting
        itself afterwards. Without this a charger Predbat holds as stopped could charge all night
        and the stop at the end of the window would never be sent, as it matches what is held.
        Inside a window only a start skipped because the charger was already Charging, or SuspendedEV, is checked:
        that status can be a poll old, so if the charger is back at Preparing (plugged in, no
        session) the start is sent after all. A start GE Cloud accepted is not re-sent while the
        status catches up, and a car that stops drawing itself (SuspendedEV - full, or its own
        schedule) is not something another start-charge can fix.
        """
        if not self.evc_status_current(uuid):
            # Not polled since Predbat's last command, so this status cannot show the command failing
            return False
        if charge:
            return uuid in self.evc_start_skipped and evc_status_key(self.evc_device[uuid].get("status", None)) == "preparing"
        return self.evc_charging_now(uuid)

    @writes
    async def charger_control_send(self, uuid, charge, car_n):
        """Start the charger inside a planned window, stop it outside one."""
        if charge and not self.evc_status_current(uuid):
            # The status is from before Predbat's last command - polled only every ge_cloud_status_poll_minutes -
            # so read it now: a start sent to a charger already charging is rejected, and retried (#6471). A stop
            # does not depend on the status, so it costs no extra call
            previous_device = self.evc_device.get(uuid, {})
            self.evc_device[uuid] = await self.async_get_evc_device(uuid, previous_device)
            if self.evc_device[uuid] is not previous_device:
                self.evc_status_polled_at[uuid] = self.now_utc_exact
        if charge and self.evc_status_current(uuid) and self.evc_charging_now(uuid):
            # GE Cloud rejects start-charge on a charger that is already charging, and a start that
            # keeps failing is never recorded, leaving the charger held as stopped while it charges
            self.log("GECloud: EV charger {} for car {} is already charging, no start-charge needed".format(self.evc_device[uuid]["serial_number"], car_n))
            self.evc_start_skipped.add(uuid)
            return
        if charge and evc_status_key(self.evc_device[uuid].get("status", None)) == "suspendedev":
            # The car has paused an open session (full, or its own timer): GE Cloud rejects start-charge,
            # and as above a rejected start is never recorded, so it would be re-sent with its retries every
            # cycle of the window. The charger is already offering power, so there is nothing to start
            self.log("GECloud: EV charger {} for car {} has a session paused by the car (SuspendedEV), no start-charge sent".format(self.evc_device[uuid]["serial_number"], car_n))
            self.evc_start_skipped.add(uuid)
            return
        self.evc_start_skipped.discard(uuid)
        command = EVC_COMMAND_START if charge else EVC_COMMAND_STOP
        self.log("GECloud: Sending {} to EV charger {} for car {}".format(command, self.evc_device[uuid]["serial_number"], car_n))
        if await self.async_send_evc_command(uuid, command, {}) is None:
            raise EVCCommandFailed("{} was not accepted by EV charger {}".format(command, self.evc_device[uuid]["serial_number"]))

    @writes
    async def charger_control_release_one(self, uuid, charge):
        """Hand a held charger back by starting it again.

        start-charge and stop-charge are commands rather than modes, so unlike a Zappi
        there is no previous mode to restore - releasing means undoing the only thing
        Predbat did, which is the stop. A charger Predbat had left running needs nothing.
        The charger's own mode still decides what happens next.
        """
        if charge:
            return
        self.log("GECloud: Releasing EV charger {}".format(self.evc_device[uuid]["serial_number"]))
        if await self.async_send_evc_command(uuid, EVC_COMMAND_START, {}) is None:
            raise EVCCommandFailed("the release was not accepted by EV charger {}".format(self.evc_device[uuid]["serial_number"]))

    async def async_automatic_config_evc(self):
        """Hand the EV chargers to the discovery coordinator, which writes the car settings and num_cars from every integration's chargers.

        Deliberately separate from async_automatic_config(), which returns early when no
        battery inverter is found: a GivEnergy charger paired with somebody else's battery
        is a normal setup, and folding this in there would leave it unconfigured.

        The account's chargers are opted in whether or not they have answered with a serial yet, so one
        whose serial arrives later is configured by the next settings pass's report. A car_charging_now the user set in
        apps.yaml is kept. Charge control then follows the car numbers the coordinator gives.
        """
        if not self.evc_device_list:
            return
        for uuid in self.evc_device_list:
            if not self.evc_device.get(uuid, {}).get("serial_number", None):
                # The serial is read from the device endpoint, so a charger that has not
                # answered yet has no entity name to point at - it is left out of the report
                self.log("GECloud: Warn: EV charger {} has no serial number yet, skipping it in automatic configuration".format(uuid))
        # The report is filed first, so the coordinator has the chargers when it opts them in
        self.refresh_discovery()
        self.evc_opted_in = self.allow_automatic_charger_config(keep_user_settings=("car_charging_now",))
        self.charger_control_discovery = self.evc_opted_in
        if not self.evc_opted_in and not self.no_coordinator_warned:
            self.no_coordinator_warned = True
            self.log("Warn: GECloud: automatic configuration needs the discovery coordinator, which is not available - no charger is configured")

    def select_poll_devices(self, devices):
        """
        Work out which devices to poll from an async_get_devices() result.

        Returns (device_list, ems_device, gateway_device). Every battery and PV inverter is polled, plus
        the EMS when there is one. With no EMS and a Gateway fronting more than one battery, the Gateway
        is polled in place of the batteries.
        """
        device_list = devices["battery"][:] + devices["pv"][:]
        ems_device = devices["ems"] or None
        if ems_device and ems_device not in device_list:
            device_list.append(ems_device)
        gateway_device = None
        if not ems_device and devices["gateway"] and len(devices["battery"]) > 1:
            gateway_device = devices["gateway"]
            device_list = [gateway_device] + devices["pv"][:]
        return device_list, ems_device, gateway_device

    def apply_devices(self, devices, evc_devices):
        """
        Adopt a device list read from the API: rebuild what is polled, and drop everything held for a
        device or EV charger that is no longer polled. Kept, its last readings would go on being
        republished, and its registers written to, as if it were still there (#5294).
        """
        device_list, ems_device, gateway_device = self.select_poll_devices(devices)
        evc_device_list = [device.get("uuid", None) for device in evc_devices]

        # Every store rather than just the devices polled until now, so entries that never were polled
        # (settings restored from the storage cache for hardware that has since gone) are dropped too
        stores = (
            self.status,
            self.meter,
            self.info,
            self.settings,
            self.pending_writes,
            self.register_list,
            self.unconfirmed_settings,
            self.status_time_seen,
            self.status_time_carried_published,
            self.status_time_held,
            self.load_read_at,
            self.inverter_error_since,
            self.ems_repair_backoff,
            self.ems_spare_slot_hold,
        )
        for device in set().union(*stores, self.ems_slot_warned) - set(device_list):
            for store in stores:
                store.pop(device, None)
            self.ems_slot_warned.discard(device)
        if ems_device != self.ems_device:
            # A different EMS is a new episode, so a standing slot override is reported again
            self.ems_slot_warned.clear()
        self.register_entity_map = {entity_id: entry for entity_id, entry in self.register_entity_map.items() if entry.get("device") in device_list}
        for uuid in set(self.evc_device_list) - set(evc_device_list):
            for store in (self.evc_device, self.evc_data, self.evc_sessions, self.charger_control_state, self.evc_status_polled_at, self.evc_command_at):
                store.pop(uuid, None)

        self.devices_dict = devices
        self.evc_devices_dict = evc_devices
        self.device_list = device_list
        self.ems_device = ems_device
        self.gateway_device = gateway_device
        self.evc_device_list = evc_device_list
        # Every register every 10 minutes only when asked for: otherwise registers are read by what they are for
        self.polling_mode = self.poll_settings
        for device in device_list:
            self.pending_writes.setdefault(device, [])

        if ems_device:
            self.log("GECloud: Found EMS device {} and disabled polling on inverters".format(ems_device))
        elif gateway_device:
            self.log("GECloud: Found Gateway device {} and multiple batteries, using only the gateway device".format(gateway_device))
        elif devices["gateway"]:
            self.log("GECloud: Found Gateway device {} but only one battery, using the battery device for polling".format(devices["gateway"]))

    @staticmethod
    def device_serials(devices):
        """Every inverter, EMS and Gateway serial in an async_get_devices() result, as a set"""
        return set(devices.get("battery", []) + devices.get("pv", []) + [devices.get("ems"), devices.get("gateway")]) - {None}

    @staticmethod
    def device_signature(devices):
        """What automatic config and the polled device list depend on in an async_get_devices() result, independent of the API's ordering"""
        # battery_meters decides async_automatic_config()'s shared-CT detection, so a CT rewiring is a change too
        meters = sorted((serial, sorted(str(meter) for meter in (serials or []))) for serial, serials in (devices.get("battery_meters") or {}).items())
        return (sorted(devices.get("battery", [])), sorted(devices.get("pv", [])), devices.get("ems"), devices.get("gateway"), meters)

    async def refresh_devices(self):
        """
        Re-read the device list and adopt it if it has changed, so hardware added to or removed from the
        account is picked up without a restart (#5294).

        Returns the devices newly added to device_list, or None when nothing changed. async_get_devices()
        reports a failed read as no devices at all, and async_get_evc_devices() hands back the list it was
        given, so a failed read keeps the current devices rather than dropping them - on an API blip that
        would take the whole system off the plan.

        A read that leaves no battery inverters is not adopted either. It cannot be told apart from a
        failed read, and even if the hardware really has gone, async_automatic_config() cannot wire up a
        plant with no batteries, so the configuration would still name the removed ones. The warning
        says to restart in that case, so the saved device list is forgotten for that restart to read it again.
        """
        failures = self.failed_reads
        devices = await self.async_get_inverter_devices()
        inverters_read = self.failed_reads == failures and not self.api_auth_failed
        failures = self.failed_reads
        evc_devices = await self.async_get_evc_devices(previous=self.evc_devices_dict)
        if self.failed_reads == failures:
            self.evc_list_read = True
            if inverters_read:
                self.device_list_read_at = self.now_utc_exact
        if not self.device_serials(devices) or (self.devices_dict.get("battery") and not devices["battery"]):
            if self.device_list:
                if inverters_read:
                    self.device_list_read_at = None
                self.log("GECloud: Warn: Device list refresh found no battery inverters, keeping the current devices {} - if they really have been removed from the account, restart Predbat to reconfigure".format(self.device_list))
            devices = self.devices_dict

        old_serials = self.device_serials(self.devices_dict)
        new_serials = self.device_serials(devices)
        old_evc = set(self.evc_device_list)
        new_evc = {device.get("uuid", None) for device in evc_devices}
        if old_evc == new_evc and self.device_signature(devices) == self.device_signature(self.devices_dict):
            return None

        old_device_list = self.device_list
        self.apply_devices(devices, evc_devices)
        added = [device for device in self.device_list if device not in old_device_list]
        self.log(
            "GECloud: Device list changed - devices added {} removed {}, EV chargers added {} removed {}; now polling devices {}, evc_devices {}".format(
                sorted(new_serials - old_serials), sorted(old_serials - new_serials), sorted(new_evc - old_evc, key=str), sorted(old_evc - new_evc, key=str), self.device_list, self.evc_device_list
            )
        )
        return added

    async def run(self, seconds, first):
        """
        One cycle of the component, then save what a restart would need, whether or not the cycle succeeded
        """
        try:
            return await self.run_cycle(seconds, first)
        finally:
            await self.save_restart_state()

    async def run_cycle(self, seconds, first):
        """
        Start the client on the first run, then poll and control the devices
        """
        if first:
            # Before anything calls the API: a hold that was running when Predbat stopped still applies
            await self.restore_rate_limit_hold()

        # The account details change rarely, so they are cached in storage and only re-fetched once a day
        await self.update_account(first)

        # Devices found by the periodic device check in this cycle; their settings are read now rather
        # than waiting for the next slow refresh
        devices_changed = False
        new_devices = []
        # Whether this start-up is from the device list a previous run saved rather than one read now
        from_saved = False

        if first:
            saved = await self.load_devices_from_storage()
            from_saved = saved is not None
            devices = saved["devices"] if from_saved else await self.async_get_inverter_devices()
            evc_devices = saved["evc_devices"] if from_saved else None
            if evc_devices is None:
                failures = self.failed_reads
                evc_devices = await self.async_get_evc_devices()
                self.evc_list_read = self.failed_reads == failures
            self.apply_devices(devices, evc_devices)
            if from_saved:
                await self.restore_device_state(saved)
            elif self.devices_dict["battery"] or (not self.inverter_monitor and self.evc_device_list):
                # Without a battery inverter there is nothing to configure, so that list is read again next time
                self.device_list_read_at = self.now_utc_exact
            self.log("GECloud: Starting up, {} devices {}, evc_devices {}".format("using the saved" if from_saved else "found", self.device_list, self.evc_device_list))

            # Before the first control cycle: the switch has to carry its restored state from
            # the start, or a restart with control switched off would take the charger back
            # for a cycle and then hand it over again
            await self.charger_control_load_enabled()
            self.evc_control_enable()
            # Until a charger is opted in and reported the coordinator has no answer for it, so control leaves it alone
            # rather than following its place in the list. With control off nothing is driven from a plan, so a charger
            # an earlier run held is released at once rather than waiting for the opt-in
            self.charger_control_discovery = bool(self.charger_control_active and self.automatic_evc and self._coordinator() is not None)
            if self.automatic and not self.inverter_monitor:
                self.log("GECloud: Warn: ge_cloud_automatic is ignored because ge_cloud_direct is not set, Predbat will not read or write to the inverter")
            elif self.automatic and not self.inverter_control:
                self.log("GECloud: Warn: ge_cloud_automatic is ignored because ge_cloud_inverter_control is false, Predbat will not wire up the inverter's controls or write its default settings")

            if not self.device_list and not self.evc_device_list:
                if self.rate_limit_until is not None:
                    # Refused, not missing: the credentials are not the problem
                    self.log("GECloud: Error: Could not list devices, GivEnergy is refusing API calls (HTTP 429) - see the warning above")
                elif self.inverter_monitor:
                    self.log("GECloud: Error: No devices found, check your GE Cloud credentials")
                else:
                    self.log("GECloud: Error: No EV chargers found, check your GE Cloud credentials (ge_cloud_direct is not set, so inverters are not looked for)")
                self.api_fatal = True
                return False

            # Restore settings from storage, so a restart reads only the control registers; a full read over
            # FULL_SETTINGS_REFRESH_SECONDS old is repeated on the next settings check - see settings_read_due()
            await self.load_settings_from_storage()
        else:
            if seconds % DEVICE_REFRESH_SECONDS == 0:
                self.device_refresh_pending = True
                self.device_refresh_retry_at = None
            # Not while GivEnergy refuses calls (HTTP 429), when every device would look gone: made once it answers
            retry_due = self.device_refresh_retry_at is None or self.now_utc_exact >= self.device_refresh_retry_at
            if self.device_refresh_pending and retry_due and not self.rate_limit_active():
                refresh_refusals = self.rate_limit_refusals
                refresh_failures = self.failed_reads
                was_retry = self.device_refresh_retry_at is not None
                refreshed = await self.refresh_devices()
                refused = self.rate_limit_refusals != refresh_refusals
                failed = self.failed_reads != refresh_failures
                # Kept pending when GivEnergy refused it, so it is made once calls are answered. refresh_devices() cannot
                # tell a failed read from an unchanged list, so one that failed for another reason (a timeout, a 5xx) is
                # tried again once, DEVICE_REFRESH_RETRY_SECONDS later, rather than waiting for the next 6-hour mark. Only
                # once: each attempt can cost up to 2 x RETRIES calls, so an endpoint that keeps failing retried every hour
                # would spend the daily allowance on its own
                retry = failed and not refused and not was_retry
                self.device_refresh_pending = refused or retry
                self.device_refresh_retry_at = self.now_utc_exact + timedelta(seconds=DEVICE_REFRESH_RETRY_SECONDS) if retry else None
                if refreshed is not None:
                    devices_changed = True
                    new_devices = refreshed
                    self.pending_default_options.update(refreshed)

        # The site details change rarely, so they are cached in storage and only re-fetched every 12 hours.
        # They describe the inverters, so are not wanted when the inverters are not monitored.
        if self.inverter_monitor:
            await self.update_site(first)

        if first or devices_changed or self.status_poll_due():
            # A poll GivEnergy refuses (HTTP 429) does not count as made, so it is made at the first run once calls are answered
            poll_previous = self.last_status_poll
            poll_refusals = self.rate_limit_refusals
            self.last_status_poll = self.now_utc_exact
            inverter_auth_denied = False
            for device in self.device_list:
                time_seen = self.status_time_seen.get(device)
                previous_meter = self.meter.get(device, {})
                self.status[device] = await self.async_get_inverter_status(device, self.status.get(device, {}))
                await self.track_inverter_error(device, self.status[device])
                # Capture auth state from the core inverter status call (before EVC/other endpoints
                # below can toggle the shared flag), so the status we surface reflects the inverter
                # data path that actually drives optimisation.
                inverter_auth_denied = inverter_auth_denied or self.api_auth_failed
                await self.publish_status(device, self.status[device])
                if self.meter_read_wanted(device):
                    self.meter[device] = await self.async_get_inverter_meter(device, previous_meter)
                    await self.publish_meter(device, self.meter[device])
                    # A complete reading needs a new status time and a meter call that brought a new house load reading
                    if self.status_time_seen.get(device) != time_seen and self.meter_new.get(device):
                        self.load_read_at[device] = self.load_reading_time(device)
                else:
                    # Behind an EMS with nothing reading its meter (#6702): no call, and the house load is dated by the
                    # devices still read, so an earlier reading of this one must not hold note_load_reading() back
                    self.meter_new[device] = False
                    self.load_read_at.pop(device, None)
                if devices_changed or self.device_info_due(device):
                    self.info[device] = await self.async_get_device_info(device, self.info.get(device, {}))
                    if self.info[device]:
                        self.info_stamp[device] = self.now_utc_exact
                await self.publish_info(device, self.info.get(device, {}))
                await self.publish_site_export_limit(device)

            self.note_load_reading()

            # Surface a clear, correct status when the GivEnergy cloud API denied access to the core
            # inverter data, rather than letting stale data be misdiagnosed downstream (e.g. as
            # inverter clock skew). Scoped to inverter — not EVC — auth failures, and reported only
            # once per episode (on transition into the denied state) to avoid inflating error_count.
            if inverter_auth_denied:
                if not self.auth_denied_reported and getattr(self.base, "record_status", None):
                    if self.auth_method == "oauth":
                        # A Predbat.com partner connection has no personal API key to check; the remedy is to reconnect
                        message = "Warn: GivEnergy cloud API access denied for the Predbat.com GivEnergy connection — reconnect GivEnergy in Predbat.com. PredBat cannot read live inverter data."
                    else:
                        message = "Warn: GivEnergy cloud API access denied — check your GivEnergy API key. A GivEnergy Premium subscription is now required for API access (since May 2026). PredBat cannot read live inverter data."
                    self.base.record_status(message, had_errors=True)
                self.auth_denied_reported = True
            else:
                self.auth_denied_reported = False

            if from_saved:
                missing = self.saved_start_missing()
                if inverter_auth_denied or missing:
                    # Reading the device list used to fail the start-up here. Starting anyway would configure the inverter
                    # with no battery reading, which Predbat would plan from as 0%, so try again later instead
                    if self.rate_limit_refusals == poll_refusals:
                        # GivEnergy answered, so the saved list may be what is wrong (an inverter replaced since): read it next time
                        self.device_list_read_at = None
                    self.log("GECloud: Error: Cannot start from the saved device list, {}".format("GivEnergy denied access to the inverter data" if inverter_auth_denied else "there is no current reading or no saved details for {}".format(missing)))
                    return False

            for uuid in self.evc_device_list:
                previous_device = self.evc_device.get(uuid, {})
                self.evc_device[uuid] = await self.async_get_evc_device(uuid, previous_device)
                if self.evc_device[uuid] is not previous_device:
                    # A failed poll hands back the previous status, which is no newer than it was
                    self.evc_status_polled_at[uuid] = self.now_utc_exact
                serial = self.evc_device[uuid].get("serial_number", "unknown")
                self.evc_data[uuid] = await self.async_get_evc_device_data(uuid, self.evc_data.get(uuid, {}))
                self.evc_sessions[uuid] = await self.async_get_evc_sessions(uuid, self.evc_sessions.get(uuid, []))
                await self.publish_evc_data(serial, self.evc_data[uuid], stale=self.evc_data_stale(uuid))
                await self.publish_evc_device(serial, self.evc_device[uuid])
            if self.rate_limit_refusals != poll_refusals:
                self.last_status_poll = poll_previous
        elif self.status_time_seen:
            # Between polls the inverter clock reading is carried forward, so the clock skew check
            # does not read the age of a 15 or 30 minute poll as skew
            self.publish_status_time_carried()

        # Charger control works on the car plan's slot edges, so it runs every CHARGER_TICK_MINUTES by the
        # clock rather than with the status poll, which can be up to 30 minutes apart (#6471)
        if first or devices_changed or self.charger_tick_due():
            self.last_charger_tick = self.now_utc_exact
            if self.charger_control_active:
                # Published only when control could actually act on it - a switch reading
                # "on" for a feature that cannot run would be a lie
                self.dashboard_item(
                    "switch.{}_gecloud_evc_control".format(self.prefix),
                    state="on" if self.charger_control_enabled else "off",
                    attributes={"friendly_name": "EV Charger Control", "icon": "mdi:ev-station"},
                    app="gecloud",
                )
                self.charger_control_publish_guest("gecloud")
            try:
                # Every cycle, whether or not control is on: with ge_cloud_evc_control since turned off,
                # a charger an earlier session stopped is still released (#5788)
                await self.charger_control_tick(self.now_utc_exact)
            except EVCCommandFailed as exc:
                # Already logged as an error by async_send_evc_command; nothing is recorded as
                # done, so the next cycle tries again - for a release, that is what stops a
                # stopped car being stranded
                self.log("GECloud: Warn: EV charger control failed, will retry: {}".format(exc))
            except GECloudRateLimited:
                # GivEnergy is refusing calls (logged and reported when the hold started); nothing is
                # recorded as done, so the command is sent once the hold is over
                pass

        if not first and not self.rate_limit_active():
            # A control register whose read failed last cycle may not hold the cached value, so write it back.
            # Not while GivEnergy refuses calls (HTTP 429): the writes would be refused, and are made after the hold
            for device in self.device_list:
                await self.rewrite_unconfirmed_settings(device)

        self.check_control_reread_triggers(first)
        if (first or devices_changed or (seconds % (10 * 60) == 0) or self.control_reread_reason) and not (self.rate_limit_active() and not first):
            # Register reads wait while GivEnergy refuses calls (HTTP 429) - they are not stamped, so are made after the hold
            settings_updated = False
            settings_now = self.now_utc_exact
            # A read GivEnergy refused (HTTP 429) leaves the pass incomplete, even if the hold is over by the end of it
            refusals_before = self.rate_limit_refusals
            control_devices = []
            for device in self.device_list:
                # `first` rather than `seconds == 0` so a startup that only succeeds on a backoff retry still takes the snapshot
                kind, reason = self.settings_read_due(device, first, new_devices, settings_now)
                if kind == "full":
                    self.settings_read_reason = reason
                    self.log("GECloud: Reading all registers for {} ({})".format(device, reason))
                    self.settings[device] = await self.async_get_inverter_settings(device, first=False, previous=self.settings.get(device, {}))
                    if self.rate_limit_refusals == refusals_before:
                        # Not stamped when GivEnergy refused any of the reads (HTTP 429), so they are made again once it answers
                        self.settings_read_stamps[device] = {"full": settings_now, "control": settings_now}
                    await self.publish_registers(device, self.settings[device])
                    settings_updated = True
                    self.check_ems_inverter_slots(device, self.settings.get(device, {}))
                else:
                    if first and device in self.settings:
                        # Settings restored from storage: publish them so the entities exist before automatic config
                        await self.publish_registers(device, self.settings[device])
                        self.check_ems_inverter_slots(device, self.settings[device])
                    if kind == "control":
                        control_devices.append((device, reason))

            # Run at startup, and again whenever the periodic device check finds the hardware has changed
            if first or devices_changed:
                if self.automatic and self.inverter_control:
                    await self.async_automatic_config(self.devices_dict)
            # Also until the chargers are opted in, as a pass GivEnergy refused or that raised may have missed it
            if self.automatic_evc and (first or devices_changed or not self.evc_opted_in):
                await self.async_automatic_config_evc()

            # After automatic config, which is what names the control registers in apps.yaml on a first run
            for device, reason in control_devices:
                keys = self.control_register_keys(device)
                self.settings_read_reason = reason
                self.log("GECloud: Reading {} control registers for {} ({})".format(len(keys), device, reason))
                if keys:
                    self.settings[device] = await self.read_inverter_settings(device, previous=self.settings.get(device, {}), keys=keys)
                    await self.publish_registers(device, self.settings[device])
                    self.check_ems_inverter_slots(device, self.settings[device])
                if self.rate_limit_refusals == refusals_before:
                    self.settings_read_stamps.setdefault(device, {})["control"] = settings_now
                settings_updated = True
                if self.control_reread_left_read_only:
                    # Eco may have been turned off while Predbat was not in control
                    await self.ensure_full_power_eco(device)
            if self.rate_limit_refusals == refusals_before:
                # Kept when GivEnergy refused reads (HTTP 429), so the re-read is made in full once it answers
                self.control_reread_reason = None
                self.control_reread_left_read_only = False
            elif first and control_devices and self.control_reread_reason is None:
                # The restored control registers may have been changed while Predbat was stopped, and their stamps say they
                # are not due for up to 12 hours: read them as soon as GivEnergy answers
                self.control_reread_reason = "start-up read refused"

            if settings_updated and self.storage:
                await self.save_settings_to_storage()

            # Independent of self.automatic: the catalogue describes what hardware GE Cloud found,
            # not whether this component wired Predbat's apps.yaml to it - that distinction is
            # recorded in the report's own "automatic" flag. Placed after both settings (populated
            # for every device in self.device_list, above) and self.info (populated earlier this
            # same cycle, in the status poll block) are in hand, so build_discovery()'s
            # capabilities/info/ratings never see stale or empty data. Outside "if first:" above,
            # so a failed report is retried rather than lost - see refresh_discovery().
            self.refresh_discovery()

            now_utc = self.now_utc_exact
            options_due = self.default_options_stamp is None or (now_utc - self.default_options_stamp) >= timedelta(hours=24)
            # read_only_now() rather than the switch alone, so an active Axle event (which forces read only
            # through the attribute) defers the pass instead of writing over Axle's control (GH#5269). Nor while GivEnergy
            # refuses calls (HTTP 429), as at a start-up during a hold: the pass would be judged on registers restored from
            # storage and its writes refused, so it is left due for the first settings check after the hold
            if self.inverter_control and not self.read_only_now() and not self.rate_limit_active():
                if options_due:
                    self.default_options_stamp = now_utc
                    option_devices = self.device_list
                else:
                    # A device found by the periodic device check is set up now, not at the next 24 hour pass -
                    # or, when it was found while read only, on the first settings cycle after read only ends
                    option_devices = [device for device in self.device_list if device in self.pending_default_options]
                self.pending_default_options.clear()
                options_refusals = self.rate_limit_refusals
                for device in option_devices:
                    await self.enable_default_options(device, self.settings[device])
                if self.rate_limit_refusals != options_refusals:
                    # GivEnergy refused the writes (HTTP 429): make the pass again once it answers
                    self.pending_default_options.update(option_devices)
                    if options_due:
                        self.default_options_stamp = None
                # Every settings cycle, not just the 24 hour pass: a battery inverter under an EMS that is not at its
                # baseline (slot 1 the whole day, eco off, upper limit 100% and off) overrides the EMS until put back
                for device in self.device_list:
                    if device in self.settings:
                        await self.repair_ems_baseline(device, self.settings[device])

            # The 24 hour pass above is only a backstop for the AC charge gate: while a force charge is
            # running, re-assert it on every settings refresh in case it was cleared mid-charge (GH#5269).
            # Nothing is written while Predbat is not force charging, so an external controller is not fought.
            for device in self.device_list:
                if self.force_charge_on(device):
                    await self.ensure_ac_charge_gate(device)

        # Clear pending writes
        for device in self.device_list:
            if device in self.pending_writes:
                self.pending_writes[device] = []

        self.update_success_timestamp()
        return True

    @writes
    async def async_send_evc_command(self, uuid, command, params):
        """
        Send a command to the EVC
        """
        data = None
        for retry in range(RETRIES):
            try:
                data = await self.async_get_inverter_data(
                    GE_API_EVC_SEND_COMMAND,
                    uuid=uuid,
                    command=command,
                    post=True,
                    datain=params,
                )
            except GECloudRateLimited:
                # Not retried each charger tick for the rest of the hold - see charger_control_fatal_errors
                raise
            except GECloudTerminalError as e:
                if not e.quiet:
                    self.log("GECloud: Error: EVC command {} was rejected: {} (code {})".format(command, e.message, e.code))
                return None
            if data and "success" in data:
                if not data["success"]:
                    data = None
            if data:
                break
            await asyncio.sleep(RETRY_FACTOR * (retry + 1))
        if data is None:
            self.log("GECloud: Error: Failed to send EVC command {}, params {}".format(command, params))
        elif data:
            # Accepted - a 4xx answer comes back as {}, and is not
            self.evc_command_at[uuid] = self.now_utc_exact
        return data

    async def async_read_inverter_setting(self, serial, setting_id):
        """
        Read a setting from the inverter

        Code	Description	Potentially Successful?
        -1	The device did not respond before the request timed out	Yes
        -2	The device is offline	No
        -3	The device does not exist or your account does not have access to the device	No
        -4	There were one or more validation errors. Additional information may be available	No
        -5	There was a server error	Yes
        -6	There was no response from the server the device was last connected to. This may be because the device has been offline for an extended period of time and the server has since been decommissioned	Yes
        -7	The device is currently locked and cannot be modified	No

        """
        found, pending_value = self.pending_write_value(serial, setting_id)
        if found:
            return {"value": pending_value, "context": "predbat"}

        if self.device_held(serial):
            return None

        data = None
        timeouts = 0
        for retry in range(RETRIES):
            try:
                data = await self.async_get_inverter_data(GE_API_INVERTER_READ_SETTING, serial, setting_id, post=True)
            except GECloudTerminalError as e:
                if not e.quiet:
                    self.log("GECloud: Warn: Device {} read of setting id {} was rejected: {} (code {})".format(serial, setting_id, e.message, e.code))
                self.hold_device(serial, e.code)
                return None
            data_value = None
            if data:
                data_value = data.get("value", -1)
            if data and data_value in GE_SETTING_RETRY_CODES:
                if self.hold_device(serial, data.get("value", None)):
                    return None
                if data.get("value", None) == -1:
                    timeouts += 1
                data = None
                if timeouts >= DEVICE_TIMEOUT_ATTEMPTS:
                    break
                # Inverter timeout, try to spread requests out
                await asyncio.sleep(random.random() * (3 + retry))
            if data:
                self.clear_device_hold(serial)
                break
            await asyncio.sleep(RETRY_FACTOR * (retry + 1))
        if data is None:
            self.log("GECloud: Warn: Device {} Failed to read inverter setting id {}, got {}".format(serial, setting_id, data))
        return data

    def device_held(self, serial):
        """Whether this device's setting reads and writes are held off after a device-level failure (GE_DEVICE_HOLD_CODES)"""
        hold = self.device_hold.get(serial, None)
        return hold is not None and self.now_utc_exact < hold["until"]

    def hold_device(self, serial, code):
        """
        Hold off a device's setting reads and writes if code says the device itself can not act.

        Returns True when the device is held, whether this call set the hold or one was already running. The
        hold doubles each time the probe after it fails again with any of GE_DEVICE_HOLD_CODES (not only the
        code that started it), up to DEVICE_HOLD_MAX_SECONDS, and starts again from DEVICE_HOLD_INITIAL_SECONDS
        once a hold has been over for longer than that.
        """
        if code not in GE_DEVICE_HOLD_CODES:
            return False
        now = self.now_utc_exact
        hold = self.device_hold.get(serial, None)
        if hold is not None and now < hold["until"]:
            # Already held - a read running alongside the one that set it got the same answer
            return True
        if hold is None or (now - hold["until"]).total_seconds() > DEVICE_HOLD_MAX_SECONDS:
            seconds = DEVICE_HOLD_INITIAL_SECONDS
        else:
            seconds = min(hold["seconds"] * 2, DEVICE_HOLD_MAX_SECONDS)
        self.device_hold[serial] = {"until": now + timedelta(seconds=seconds), "seconds": seconds, "code": code}
        reason = GE_SETTING_ERROR_CODES.get(code, {}).get("text", "unknown error")
        self.log("GECloud: Warn: Device {} reports {} (code {}), holding off its setting reads and writes for {} minutes".format(serial, reason, code, seconds // 60))
        return True

    def clear_device_hold(self, serial):
        """A setting read or write to the device worked, so any hold on it is over"""
        if self.device_hold.pop(serial, None) is not None:
            self.log("GECloud: Device {} is answering setting requests again, hold off cleared".format(serial))

    @writes
    async def async_write_inverter_setting(self, serial, setting_id, value):
        """
        Write a setting to the inverter
        """
        if self.device_held(serial):
            self.log("GECloud: Warn: Device {} is held off ({}), not writing setting id {} to {}".format(serial, self.device_hold[serial]["code"], setting_id, value))
            return None

        data = None
        timeouts = 0
        for retry in range(RETRIES):
            try:
                data = await self.async_get_inverter_data(
                    GE_API_INVERTER_WRITE_SETTING,
                    serial,
                    setting_id,
                    post=True,
                    datain={"value": str(value), "context": "predbat"},
                )
            except GECloudTerminalError as e:
                # GivEnergy will never accept this write on a repeat attempt (for example -7
                # "Inverter Locked"), so abort it here instead of burning the retry budget
                if not e.quiet:
                    self.log("GECloud: Error: Device {} write of setting id {} to {} was rejected: {} (code {})".format(serial, setting_id, value, e.message, e.code))
                elif isinstance(e, GECloudRateLimited):
                    # The refusal itself was logged when it started the hold; say what this write lost
                    self.log("GECloud: Warn: Device {} not writing setting id {} to {}: GivEnergy API calls are {}".format(serial, setting_id, value, e.message))
                self.hold_device(serial, e.code)
                return None
            if data:
                data_value = data.get("value", -1)
                if data_value in GE_SETTING_RETRY_CODES:
                    if self.hold_device(serial, data.get("value", None)):
                        data = None
                        break
                    if data.get("value", None) == -1:
                        timeouts += 1
                    data = None
                    if timeouts >= DEVICE_TIMEOUT_ATTEMPTS:
                        break
                    # Inverter timeout, try to spread requests out
                    await asyncio.sleep(random.random() * (3 + retry))
                else:
                    self.pending_writes[serial].append({"setting_id": setting_id, "value": data_value})
                    self.unconfirmed_settings.get(serial, set()).discard(setting_id)
                    self.clear_device_hold(serial)
                    break
            await asyncio.sleep(RETRY_FACTOR * (retry + 1))
        if data is None:
            self.log("GECloud: Warn: Failed to write setting id {}, value {}".format(setting_id, value))
        return data

    async def load_settings_from_storage(self):
        """
        Restore the registers and when they were read from storage, for the devices found now.

        Settings without read stamps (saved before register reads were budgeted) are restored but count as
        never read in full, so the first run reads them again.
        """
        self.settings_from_cache = False
        if not self.storage:
            return
        cached_settings = await self.storage.load("gecloud", "settings")
        if not isinstance(cached_settings, dict) or not cached_settings:
            self.log("GECloud: No valid settings found in storage cache, will read all registers")
            return
        # Only the devices found now, or departed hardware would be saved back to the cache forever
        self.settings = {device: register_ids_to_int(settings) for device, settings in cached_settings.items() if device in self.device_list}
        self.settings_from_cache = bool(self.settings)
        stamps = await self.storage.load("gecloud", "settings_read")
        self.settings_read_stamps = {}
        if isinstance(stamps, dict):
            for device, device_stamps in stamps.items():
                if device not in self.settings or not isinstance(device_stamps, dict):
                    continue
                parsed = {}
                for kind in ("full", "control"):
                    try:
                        parsed[kind] = datetime.fromisoformat(device_stamps[kind])
                    except (KeyError, TypeError, ValueError):
                        pass
                self.settings_read_stamps[device] = parsed
        self.log("GECloud: Restored settings from storage for {}, read stamps {}".format(sorted(self.settings), {device: {kind: str(stamp) for kind, stamp in device_stamps.items()} for device, device_stamps in self.settings_read_stamps.items()}))

    async def save_settings_to_storage(self):
        """Save the registers and when they were read, so a restart can trust them."""
        await self.storage.save("gecloud", "settings", self.settings, format="json", expiry=None)
        stamps = {device: {kind: stamp.isoformat() for kind, stamp in device_stamps.items()} for device, device_stamps in self.settings_read_stamps.items() if device in self.settings}
        await self.storage.save("gecloud", "settings_read", stamps, format="json", expiry=None)

    def credential_fingerprints(self):
        """
        One-way fingerprints of the GivEnergy credentials this process has used, to tell whether saved state is this account's.

        A personal API key is fixed, so it has one. A partner (OAuth) token is replaced as it is refreshed, and a restart may
        be given either the token version apps.yaml started with or the newest one, so every one used is kept. One that
        matches neither is taken as another account, which costs only the calls a start-up without saved state makes.
        """
        if self.auth_method == "oauth":
            credential = self.token_hash or self.access_token
        else:
            credential = self.api_key
        if credential:
            self.credentials_seen.add(hashlib.sha256("gecloud:{}".format(credential).encode("utf-8")).hexdigest()[:16])
        return sorted(self.credentials_seen)

    async def load_saved_state(self, filename):
        """One of the files save_restart_state() wrote, or None when there is none or it was saved under other credentials."""
        if not self.storage:
            return None
        saved = await self.storage.load("gecloud", filename)
        if not isinstance(saved, dict) or not saved:
            return None
        self.saved_state[filename] = saved
        credentials = saved.get("credentials")
        if not isinstance(credentials, list) or not set(credentials) & set(self.credential_fingerprints()):
            self.log("GECloud: Ignoring the saved {}, which was not saved with the current GivEnergy credentials".format(filename.replace("_", " ")))
            return None
        return saved

    async def save_restart_state(self):
        """
        Save what a restart needs to start without asking GivEnergy for it (#6924), writing only what has changed: the device
        list and device info ("devices"), each inverter's last status ("status") and the HTTP 429 hold ("rate_limit").
        """
        if not self.storage:
            return
        credentials = self.credential_fingerprints()

        devices = {}
        if self.device_list_read_at is not None:
            devices = {
                "credentials": credentials,
                "read_at": self.device_list_read_at.isoformat(),
                "devices": self.devices_dict,
                "evc_devices": self.evc_devices_dict if self.evc_list_read else None,
                # What names a charger's entities. Its status is left out: an old one says nothing about the car now
                "evc_device": {uuid: {key: device.get(key) for key in ("uuid", "alias", "serial_number", "type")} for uuid, device in self.evc_device.items() if device.get("serial_number")},
                "info": {device: info for device, info in self.info.items() if info and device in self.info_stamp},
                "info_read": {device: stamp.isoformat() for device, stamp in self.info_stamp.items()},
            }

        status = {}
        for device, (_, seen_at) in self.status_time_seen.items():
            if self.status.get(device):
                status[device] = {"status": self.status[device], "seen_at": seen_at.isoformat(), "held": self.status_time_held.get(device, 0)}
        if status:
            status = {"credentials": credentials, "devices": status}

        rate_limit = {}
        if self.rate_limit_since is not None or self.rate_limit_cooldown_until is not None:
            rate_limit = {
                "credentials": credentials,
                "until": self.rate_limit_until.isoformat() if self.rate_limit_until else None,
                "since": self.rate_limit_since.isoformat() if self.rate_limit_since else None,
                "seconds": self.rate_limit_seconds,
                "allowance": self.rate_limit_allowance,
                "status": self.rate_limit_status,
                "cooldown_until": self.rate_limit_cooldown_until.isoformat() if self.rate_limit_cooldown_until else None,
                "cooldown_seconds": self.rate_limit_cooldown_seconds,
            }

        for filename, data in (("devices", devices), ("status", status), ("rate_limit", rate_limit)):
            if data != self.saved_state.get(filename, {}) and await self.storage.save("gecloud", filename, data, format="json", expiry=None):
                self.saved_state[filename] = copy.deepcopy(data)

    async def restore_rate_limit_hold(self):
        """
        Take back the HTTP 429 hold and its back-off from before a restart, once, so start-up neither calls GivEnergy while it is
        refusing calls nor starts the back-off again from RATE_LIMIT_INITIAL_SECONDS.

        A hold that ended up to RATE_LIMIT_COOLDOWN_SECONDS ago blocks nothing, but a refusal still carries on from it, as it
        would have in the process that made it. One that ended longer ago is ignored.
        """
        if self.rate_limit_restored:
            return
        self.rate_limit_restored = True
        saved = await self.load_saved_state("rate_limit")
        if saved is None:
            return
        now = self.now_utc_exact
        cooldown = timedelta(seconds=RATE_LIMIT_COOLDOWN_SECONDS)

        def saved_seconds(key):
            """A saved back-off length, or the first one when it is unusable"""
            value = saved.get(key)
            return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else RATE_LIMIT_INITIAL_SECONDS

        cooldown_until = saved_time(saved.get("cooldown_until"))
        if cooldown_until is not None and now < cooldown_until <= now + cooldown:
            self.rate_limit_cooldown_until = cooldown_until
            self.rate_limit_cooldown_seconds = saved_seconds("cooldown_seconds")

        until, since = saved_time(saved.get("until")), saved_time(saved.get("since"))
        if until is None or since is None or since > now or now >= until + cooldown or until > now + timedelta(seconds=RATE_LIMIT_SAVED_MAX_SECONDS):
            return
        self.rate_limit_until = until
        self.rate_limit_since = since
        self.rate_limit_seconds = saved_seconds("seconds")
        self.rate_limit_allowance = bool(saved.get("allowance"))
        status = saved.get("status")
        self.rate_limit_status = status if isinstance(status, str) and status else None
        self.rate_limit_reported = self.rate_limit_status is not None
        if self.rate_limit_active():
            self.log("GECloud: Warn: GivEnergy was refusing API calls (HTTP 429) before the restart, still holding off all GivEnergy API calls until {}".format(until.strftime("%Y-%m-%d %H:%M:%S %Z")))
            if self.rate_limit_reported and getattr(self.base, "record_status", None):
                self.base.record_status(self.rate_limit_status, had_errors=True)

    async def load_devices_from_storage(self):
        """
        The device list and device info a previous run saved, for start-up to use instead of reading them (#6924), or None to
        read them: nothing usable is saved, it was saved with other credentials, or it does not cover what is monitored now.

        A list over DEVICE_REFRESH_SECONDS old is still used, with a device check asked for straight after start-up, so
        restarting more often than the check runs does not put it off for good.
        """
        saved = await self.load_saved_state("devices")
        if saved is None:
            return None
        read_at = saved_time(saved.get("read_at"))
        evc_devices = saved.get("evc_devices")
        if read_at is None or not saved_devices_valid(saved.get("devices")):
            return None
        if not isinstance(evc_devices, list) or not all(isinstance(device, dict) and device.get("uuid") for device in evc_devices):
            evc_devices = None
        devices = saved["devices"]
        if not self.inverter_monitor:
            # An EV charger only setup, which reads no inverters whatever was saved: this makes no call
            devices = await self.async_get_inverter_devices()
            if not evc_devices:
                return None
        elif not devices["battery"]:
            return None

        self.device_list_read_at = read_at
        self.evc_list_read = evc_devices is not None
        if not 0 <= (self.now_utc_exact - read_at).total_seconds() < DEVICE_REFRESH_SECONDS:
            self.device_refresh_pending = True
        return {"devices": devices, "evc_devices": evc_devices, "evc_device": saved.get("evc_device"), "info": saved.get("info"), "info_read": saved.get("info_read")}

    async def restore_device_state(self, saved):
        """
        Restore what is held about the devices start-up took from storage: device info, EV charger names and the last status.

        The status is what lets Predbat start while GivEnergy refuses calls: it is what a Predbat left running would be planning
        from. It is only restored when it is as recent as that one's would be - no more than two polls and a margin old, not
        counting time calls were held off - as an older reading is no better than none.
        """
        info, info_read, evc_device = (saved[key] if isinstance(saved[key], dict) else {} for key in ("info", "info_read", "evc_device"))
        for device in self.device_list:
            stamp = saved_time(info_read.get(device))
            if stamp is not None and isinstance(info.get(device), dict):
                self.info[device] = info[device]
                self.info_stamp[device] = stamp
        for uuid in self.evc_device_list:
            if isinstance(evc_device.get(uuid), dict):
                self.evc_device[uuid] = evc_device[uuid]

        saved_status = await self.load_saved_state("status")
        statuses = saved_status.get("devices") if saved_status else None
        max_age_seconds = 2 * self.status_poll_seconds + STATUS_TIME_CARRY_MARGIN_SECONDS
        for device in self.device_list:
            entry = statuses.get(device) if isinstance(statuses, dict) else None
            if not isinstance(entry, dict):
                continue
            status, seen_at, held = entry.get("status"), saved_time(entry.get("seen_at")), entry.get("held")
            if not isinstance(status, dict) or not status.get("time") or seen_at is None or not isinstance(held, (int, float)):
                continue
            self.status_time_held[device] = held
            age_seconds = (self.now_utc_exact - seen_at).total_seconds()
            if 0 <= age_seconds <= max_age_seconds + self.status_time_hold_seconds(device, seen_at):
                self.status[device] = status
                self.status_time_seen[device] = (status["time"], seen_at)
            else:
                self.status_time_held.pop(device)

    def saved_start_missing(self):
        """
        The inverters a start-up from the saved device list cannot configure yet: no battery reading (which would be planned from
        as 0%), no device info (battery size and ratings), or no registers while GivEnergy refuses the calls to read them.
        """
        inverters, _ = self.logical_inverters(self.devices_dict)
        missing = []
        for device in inverters:
            battery = (self.status.get(device) or {}).get("battery")
            has_reading = isinstance(battery, dict) and battery.get("percent") is not None
            if not has_reading or not self.info.get(device) or (self.rate_limit_active() and not self.settings.get(device)):
                missing.append(device)
        return missing

    def full_power_discharge_eco(self, device):
        """Does GE Cloud flag this inverter as discharging at full power in eco mode (full-power-discharge-in-eco-mode)"""
        flags = (self.info.get(device, {}) or {}).get("flags", []) or []
        return "full-power-discharge-in-eco-mode" in flags

    def device_info_due(self, device):
        """Is this device's info more than DEVICE_INFO_REFRESH_SECONDS old, or never fetched successfully"""
        stamp = self.info_stamp.get(device, None)
        return stamp is None or (self.now_utc_exact - stamp).total_seconds() >= DEVICE_INFO_REFRESH_SECONDS

    def settings_read_due(self, device, first, new_devices, now):
        """
        Which registers of a device to read now and why: ("full", reason), ("control", reason) or (None, None)

        Every register is read when nothing is stored for the device, for a device just found, every cycle with
        ge_cloud_poll_settings, and on the first settings check after start-up once the last full read is over
        FULL_SETTINGS_REFRESH_SECONDS old. Start-up itself reads only the control registers whenever settings
        were restored from storage, however old, so it is not held up by a full read. Otherwise only the control
        registers, when something has asked for them (control_reread_reason), or CONTROL_SETTINGS_REFRESH_SECONDS
        after they were last read. EMS and Gateway devices follow the same rules as any other.
        """
        if self.polling_mode:
            return "full", "ge_cloud_poll_settings, every 10 minutes"
        stamps = self.settings_read_stamps.get(device, {})
        full_stamp = stamps.get("full", None)
        control_stamp = stamps.get("control", None)
        if device not in self.settings or full_stamp is None:
            return "full", "start-up, no stored full read" if first else "no full read yet"
        if device in new_devices:
            return "full", "new device"
        if first:
            # Start up from the stored settings even when their full read is over 7 days old. The first run()
            # must finish before the component counts as started and automatic configuration can use it, and a
            # full read of a device slow to answer takes many minutes; the 7-day full read follows on the next
            # settings check instead
            return "control", "start-up"
        if (now - full_stamp).total_seconds() >= FULL_SETTINGS_REFRESH_SECONDS:
            return "full", "7-day full read"
        if self.control_reread_reason:
            return "control", self.control_reread_reason
        if control_stamp is None or (now - control_stamp).total_seconds() >= CONTROL_SETTINGS_REFRESH_SECONDS:
            return "control", "12-hour control read"
        return None, None

    def check_control_reread_triggers(self, first):
        """
        Ask for the control registers to be read now when Predbat's control may no longer match the inverter.

        A new failure from the control monitor (Predbat's commands not taking effect) asks once, then not again for
        CONTROL_FAILURE_REREAD_HOLD_OFF_SECONDS. A failure also asks once more CONTROL_FAILURE_FOLLOW_UP_SECONDS later
        if a slot is still failing then, whatever the hold-off; failures counted while that is pending share it.
        Leaving read only always asks, as anything may have changed the controls meanwhile.
        """
        now = self.now_utc_exact
        monitor = getattr(self.base, "control_monitor", None)
        total = getattr(monitor, "total", None)
        if isinstance(total, int):
            # Only failures this process counted: the plan cycle restores the lifetime total after this first runs,
            # and taking that jump for a failure started the hold-off at start-up, so a real failure within 4 hours
            # was never re-read. The first count seen is the baseline
            counted = total - monitor.restored_added
            if self.control_failures_seen is not None and counted > self.control_failures_seen:
                held_off = self.control_failure_reread_stamp is not None and (now - self.control_failure_reread_stamp).total_seconds() < CONTROL_FAILURE_REREAD_HOLD_OFF_SECONDS
                if not held_off:
                    self.control_failure_reread_stamp = now
                    self.control_reread_reason = "control failure"
                if self.control_failure_follow_up_at is None:
                    self.control_failure_follow_up_at = now + timedelta(seconds=CONTROL_FAILURE_FOLLOW_UP_SECONDS)
            self.control_failures_seen = counted
            if self.control_failure_follow_up_at is not None and now >= self.control_failure_follow_up_at:
                self.control_failure_follow_up_at = None
                if monitor.failing(now.timestamp()) and self.control_reread_reason is None:
                    self.control_reread_reason = "control failure follow-up"
        read_only = self.read_only_now()
        if self.read_only_seen and not read_only and not first:
            # A flag of its own so the eco check after the read does not depend on the reason, which is kept for the log
            self.control_reread_left_read_only = True
            self.control_reread_reason = "left read only" if self.control_reread_reason is None else self.control_reread_reason + ", left read only"
        self.read_only_seen = read_only

    def control_register_keys(self, device):
        """
        The keys of the device's registers Predbat drives: those whose gecloud entity is named in apps.yaml
        (by ge_cloud_automatic or by hand), the AC charge gate Predbat turns back on while force charging (GH#5269),
        and, under an EMS, the baseline registers ems_watched_slot_keys names (#5103).
        """
        entities = set()
        for value in (getattr(self, "args", None) or {}).values():
            for item in value if isinstance(value, list) else [value]:
                if isinstance(item, str):
                    entities.add(item.lower())
        keys = {entry["key"] for entity_id, entry in self.register_entity_map.items() if entry.get("device") == device and entity_id in entities}
        keys.update(self.ac_charge_gate_keys(device))
        keys.update(self.full_power_eco_keys(device))
        keys.update(self.ems_watched_slot_keys(device))
        return keys

    def ems_leaf(self, device):
        """True for a battery inverter under an EMS: Predbat drives the EMS, and writes only this device's rates"""
        return bool(self.ems_device) and device != self.ems_device and device in self.devices_dict.get("battery", [])

    def meter_read_wanted(self, device):
        """
        Whether the status poll reads device's meter (meter-data/latest). Always, except for a device behind an EMS
        with a personal API key, which is read only while something uses its meter sensors (#6702): ge_cloud_automatic
        takes the house load, import, export and solar from the EMS, so each battery or PV inverter's meter call would
        spend the daily allowance on counters nothing reads. A partner (OAuth) connection is not held to that allowance.

        Something uses them when any apps.yaml value names one of the device's meter sensors (a hand-written
        configuration, or the PV-only record ge_cloud_automatic_split_pv binds to its own solar total), or, before
        automatic config has first written that binding, when ge_cloud_automatic_split_pv is on for a PV inverter.
        A device not read keeps its last published counters, which no longer update.
        """
        if not self.ems_device or device == self.ems_device or self.auth_method == "oauth":
            return True
        if self.automatic and self.inverter_control and device in (self.devices_dict.get("pv") or []) and self.get_arg("ge_cloud_automatic_split_pv", default=False):
            return True
        stem = "sensor.{}_gecloud_{}".format(self.prefix, device).lower()
        meter_entities = [stem + suffix for suffix in GE_CLOUD_METER_ENTITY_SUFFIXES]
        pending = list(self.args.values())
        while pending:
            value = pending.pop()
            if isinstance(value, dict):
                pending.extend(value.values())
            elif isinstance(value, (list, tuple)):
                pending.extend(value)
            elif isinstance(value, str):
                text = value.lower()
                if any(entity in text for entity in meter_entities):
                    return True
        return False

    def ems_watched_slot_keys(self, device):
        """
        Under an EMS, the keys of a battery inverter's baseline registers: its slot 1 charge/DC discharge windows (#5103),
        eco and AC charge upper limit; and on the EMS itself, its discharge slot 1 window, which nothing in apps.yaml
        names. Read with the control registers so a change that would override the EMS is seen within the control
        read interval rather than the full read's, but never driven from Predbat's cache: repair_ems_baseline puts
        them back from a fresh read.
        """
        keys = set()
        if self.ems_leaf(device):
            for key, register in self.settings.get(device, {}).items():
                ha_name = regname_to_ha(register.get("name", None) or "")
                if any(family in ha_name for family in EMS_SLOT_FAMILIES) or ha_name in EMS_LEAF_SETTINGS:
                    keys.add(key)
        elif self.ems_device and device == self.ems_device:
            for key, register in self.settings.get(device, {}).items():
                if regname_to_ha(register.get("name", None) or "") in EMS_DISCHARGE_SLOT_1:
                    keys.add(key)
        return keys

    async def async_get_inverter_settings(self, serial, first=False, previous=None):
        """
        Get settings for account
        """
        return await self.read_inverter_settings(serial, previous=previous, first=first)

    async def read_inverter_settings(self, serial, previous=None, keys=None, first=False):
        """
        Read a device's registers - all of them, or only those whose key is in keys - keeping previous values for the rest
        """
        if previous is None:
            previous = {}
        # A failed fetch leaves None, which is fetched again on the next read rather than kept as the device's
        # register list - otherwise one transient failure would break every later settings read for it
        if self.register_list.get(serial) is None:
            self.register_list[serial] = await self.async_get_inverter_data_retry(GE_API_INVERTER_SETTINGS, serial)

        results = previous.copy()

        if self.register_list.get(serial):
            # Async read for all the registers
            futures = []
            pending = []
            complete = []
            # A refusal during these reads, even under a hold too short to be running when the results are stored
            read_refusals = self.rate_limit_refusals
            loop = asyncio.get_running_loop()

            # Create the read tasks
            for setting in self.register_list[serial]:
                sid = setting.get("id", None)
                name = setting.get("name", None)

                validation_rules = setting.get("validation_rules", None)
                validation = setting.get("validation", None)
                if sid and name:
                    if "writeonly" in validation_rules:
                        results[sid] = {
                            "name": name,
                            "value": False,
                            "validation_rules": validation_rules,
                            "validation": validation,
                        }
                    elif keys is None or sid in keys:
                        future = {}
                        future["sid"] = sid
                        future["serial"] = serial
                        future["name"] = name
                        future["validation_rules"] = validation_rules
                        future["validation"] = validation
                        pending.append(future)

            # Perform all the reads in parallel
            while pending or futures:
                while len(futures) < MAX_THREADS and pending:
                    future = pending.pop(0)
                    if not first:
                        future["future"] = loop.create_task(self.async_read_inverter_setting(future["serial"], future["sid"]), name=f"ReadSetting-{future['sid']}")
                    futures.append(future)
                if futures:
                    future = futures.pop(0)
                    if first:
                        future["data"] = None
                    else:
                        future["data"] = await future["future"]
                    future["future"] = None
                    complete.append(future)
                if not first:
                    await asyncio.sleep(0.2)

            # Wait for all the futures to complete and store results
            for future in complete:
                sid = future["sid"]
                name = future["name"]
                validation_rules = future["validation_rules"]
                validation = future["validation"]
                data = future["data"]
                if data and ("value" in data):
                    value = data["value"]
                else:
                    value = None

                found, pending_value = self.pending_write_value(serial, sid)
                if found:
                    # Written while this read was in flight: the read may have been answered before the write
                    # landed, and storing it would rewind the cache to the value from before the write
                    value = pending_value

                if value is None and sid in results:
                    # Keep the previous value on a read failure, but it can no longer be trusted
                    if not first and not self.rate_limit_active() and self.rate_limit_refusals == read_refusals:
                        # Not for a read GivEnergy refused (HTTP 429), which says nothing about the register
                        self.unconfirmed_settings.setdefault(serial, set()).add(sid)
                else:
                    results[sid] = {
                        "name": name,
                        "value": value,
                        "validation_rules": validation_rules,
                        "validation": validation,
                    }
                    if value is not None:
                        self.unconfirmed_settings.get(serial, set()).discard(sid)
        return results

    def pending_write_value(self, serial, setting_id):
        """
        The newest value Predbat wrote to a setting since the pending writes were last cleared, as (found, value)

        The newest rather than the first, as a setting written twice in one cycle (a hold, then its release)
        holds the later value.
        """
        for pending in reversed(self.pending_writes.get(serial, [])):
            if pending["setting_id"] == setting_id:
                return True, pending["value"]
        return False, None

    @writes
    async def rewrite_unconfirmed_settings(self, device):
        """
        Write the cached value back to each control register whose last read failed, once.

        A failed read keeps the cached value, so Predbat goes on believing the register holds it and makes no
        write of its own when that is already its target - while the inverter may hold something else (a write
        that timed out but landed later, or a change made elsewhere). Writing the cached value back makes the
        two agree again. Only registers Predbat drives (control_register_keys()) are written, and each is tried
        once: if the write fails too, the next failed read marks it again. Nothing is written while read only,
        with inverter control off or while the device is held off, and the registers stay unconfirmed until then.
        Returns True if a register was rewritten.

        Plan writes (number_event/switch_event) run on the caller's thread, not this component's loop, so one can
        land while the rewrite is under way. A plan write that succeeds clears the register's mark, so each mark
        is checked just before its write rather than taken from a snapshot. A plan write that lands while the
        rewrite's own request is in flight moves the cached value: the newer value is kept and the register is
        marked again, so the next cycle writes that value back if nothing has confirmed it by then.
        """
        unconfirmed = self.unconfirmed_settings.get(device)
        if not unconfirmed:
            return False
        if not self.inverter_control or self.read_only_now() or self.device_held(device):
            return False
        # A battery inverter's watched slot 1 windows under an EMS are only watched: writing back a cached value
        # after a failed read put a stale 00:00 over a window the owner had just set back to 23:59.
        # repair_ems_baseline puts them back instead, from a fresh read.
        control_keys = self.control_register_keys(device) - self.ems_watched_slot_keys(device)
        registers = self.settings.get(device, {})
        keys = sorted(key for key in unconfirmed if key in control_keys)
        # A register Predbat does not drive is never rewritten; the next failed read marks it again
        unconfirmed.intersection_update(control_keys)
        changed = False
        for key in keys:
            if key not in unconfirmed:
                # Written by the plan since the snapshot, so the inverter holds what Predbat has for it
                continue
            unconfirmed.discard(key)
            setting = registers.get(key, None)
            if not setting or setting.get("value", None) is None or "writeonly" in (setting.get("validation_rules", None) or []):
                continue
            value = setting["value"]
            self.log("GECloud: Rewriting {} ({}) to {} for {}: its last read failed, so the inverter may not hold the value Predbat has for it".format(setting.get("name", ""), key, value, device))
            result = await self.async_write_inverter_setting(device, key, value)
            if setting.get("value", None) != value:
                # A plan write landed while this one was in flight: keep its newer value, and as the two requests
                # may have reached the inverter in either order, mark the register so the next cycle checks it
                self.log("GECloud: Warn: {} ({}) for {} was written to {} during its rewrite, keeping the newer value".format(setting.get("name", ""), key, device, setting.get("value", None)))
                unconfirmed.add(key)
            elif result and ("value" in result):
                setting["value"] = result["value"]
                changed = True
            else:
                self.log("GECloud: Warn: Rewrite of {} ({}) for {} failed, it is checked again on the next control register read".format(setting.get("name", ""), key, device))
        if changed:
            await self.publish_registers(device, registers)
        return changed

    async def async_get_smart_device_data(self, uuid):
        """
        Get smart device data points
        """
        data = await self.async_get_inverter_data_retry(GE_API_SMART_DEVICE_DATA, uuid=uuid)
        for point in data:
            self.log("GECloud: Smart device point {}".format(point))
            return point
        return {}

    async def async_get_evc_sessions(self, uuid, previous=None):
        """
        Get list of EVC sessions
        """
        if previous is None:
            previous = []
        now = self.now_utc_exact.astimezone(timezone.utc)
        start = now - timedelta(hours=24)
        start_time = start.strftime("%Y-%m-%dT%H:%M:%SZ")
        end_time = now.strftime("%Y-%m-%dT%H:%M:%SZ")

        data = await self.async_get_inverter_data_retry(GE_API_EVC_SESSIONS, uuid=uuid, start_time=start_time, end_time=end_time)
        if isinstance(data, list):
            return data
        return previous

    async def async_get_evc_device_data(self, uuid, previous=None):
        """
        Get smart device data points
        """
        if previous is None:
            previous = {}
        now = self.now_utc_exact.astimezone(timezone.utc)
        start = now - timedelta(minutes=10)
        start_time = start.strftime("%Y-%m-%dT%H:%M:%SZ")
        end_time = now.strftime("%Y-%m-%dT%H:%M:%SZ")

        # Request all measurands that we want to track
        measurands = "&".join([f"measurands[]={i}" for i in range(22)])  # All measurands 0-21
        data = await self.async_get_inverter_data_retry(GE_API_EVC_DEVICE_DATA, uuid=uuid, meter_ids=str(EVC_METER_CHARGER), start_time=start_time, end_time=end_time, measurands=measurands)
        result = {}
        if not data:
            return previous

        # Handle the new API response format
        data_points = data.get("data", []) if isinstance(data, dict) else data

        # Get the latest measurements from the most recent timestamp
        if data_points:
            latest_point = data_points[-1]  # Get most recent data point
            self.evc_data_fresh[uuid] = self.evc_point_time(latest_point, now)
            meter_id = latest_point.get("meter_id", -1)
            if meter_id == EVC_METER_CHARGER:
                for measurement in latest_point.get("measurements", []):
                    measurand = measurement.get("measurand", None)
                    if (measurand is not None) and measurand in EVC_DATA_POINTS:
                        value = measurement.get("value", None)
                        # unit = measurement.get("unit", None)
                        result[measurand] = value
        else:
            return previous

        self.log("GECloud: EVC device point {}".format(result))
        return result

    async def async_get_smart_device(self, uuid):
        """
        Get smart device
        """
        device = await self.async_get_inverter_data_retry(GE_API_SMART_DEVICE, uuid=uuid)
        self.log("GE Cloud: Device {}".format(device))
        if device:
            uuid = device.get("uuid", None)
            other_data = device.get("other_data", {})
            alias = device.get("alias", None)
            local_key = other_data.get("local_key", None)
            asset_id = other_data.get("asset_id", None)
            hardware_id = other_data.get("hardware_id", None)
            return {
                "uuid": uuid,
                "alias": alias,
                "local_key": local_key,
                "asset_id": asset_id,
                "hardware_id": hardware_id,
            }
        return {}

    async def async_get_evc_commands(self, uuid):
        """
        Get EVC commands
        """
        command_info = {}
        commands = await self.async_get_inverter_data_retry(GE_API_EVC_COMMANDS, uuid=uuid)
        # Not desirable command
        for command_drop in EVC_BLACKLIST_COMMANDS:
            if command_drop in commands:
                commands.remove(command_drop)

        # Get command data
        for command in commands:
            command_data = await self.async_get_inverter_data_retry(GE_API_EVC_COMMAND_DATA, command=command, uuid=uuid)
            command_info[command] = command_data

        return command_info

    async def async_get_evc_device(self, uuid, previous=None):
        """
        Get EVC device
        """
        if previous is None:
            previous = {}
        device = await self.async_get_inverter_data_retry(GE_API_EVC_DEVICE, uuid=uuid)
        self.log("GECloud: Device {}".format(device))
        if device:
            uuid = device.get("uuid", None)
            alias = device.get("alias", None)
            serial_number = device.get("serial_number", None)
            online = device.get("online", None)
            went_offline_at = device.get("went_offline_at", None)
            status = device.get("status", None)
            type = device.get("type", None)
            return {"uuid": uuid, "alias": alias, "serial_number": serial_number, "status": status, "online": online, "type": type, "went_offline_at": went_offline_at}
        return previous

    async def async_get_smart_devices(self, previous=None):
        """
        Get list of smart devices
        """
        if previous is None:
            previous = []
        device_list = await self.async_get_inverter_data_retry(GE_API_SMART_DEVICES)
        devices = previous
        if device_list is not None:
            devices = []
            for device in device_list:
                uuid = device.get("uuid", None)
                other_data = device.get("other_data", {})
                alias = device.get("alias", None)
                local_key = other_data.get("local_key", None)
                devices.append({"uuid": uuid, "alias": alias, "local_key": local_key})
        return devices

    async def async_get_evc_devices(self, previous=None):
        """
        Get list of smart devices
        """
        if previous is None:
            previous = []
        device_list = await self.async_get_inverter_data_retry(GE_API_EVC_DEVICES)
        devices = previous
        if device_list is not None:
            devices = []
            for device in device_list:
                uuid = device.get("uuid", None)
                # other_data = device.get("other_data", {})
                alias = device.get("alias", None)
                devices.append({"uuid": uuid, "alias": alias})
        return devices

    async def async_get_device_info(self, serial, previous=None):
        """
        Get the device info
        """
        if previous is None:
            previous = {}
        device_list = await self.async_get_inverter_data_retry(GE_API_DEVICE_INFO)
        if device_list is not None:
            for device in device_list:
                inverter = device.get("inverter", None)
                if inverter:
                    this_serial = inverter.get("serial", None)
                    if this_serial and this_serial.lower() == serial.lower():
                        return inverter
        return previous

    async def load_account_from_storage(self):
        """
        Restore the customer account details cached by a previous run so a restart does not have to fetch them again.
        """
        if not self.storage:
            return

        cached_account = await self.storage.load("gecloud", "account")
        if not isinstance(cached_account, dict) or not cached_account:
            self.log("GECloud: No valid account details found in storage cache, will fetch")
            return

        account_age = await self.storage.age("gecloud", "account")

        # Keep the cached details even when stale so that a failed fetch still leaves something usable
        self.account = cached_account
        self.set_account_timezone(cached_account)

        if account_age is not None and account_age < ACCOUNT_MAX_AGE_MINUTES:
            self.account_stamp = self.now_utc_exact - timedelta(minutes=account_age)
            self.log("GECloud: Restored account details from storage cache (age {:.1f} minutes)".format(account_age))
        else:
            self.log("GECloud: Storage cache for the account details is stale (age {}), will re-fetch".format("{:.1f} minutes".format(account_age) if account_age is not None else "unknown"))

    async def update_account(self, first):
        """
        Keep the customer account details up to date and published.

        On startup they are restored from storage, and they are only re-fetched from the API once a day.
        """
        if first:
            await self.load_account_from_storage()
            if self.account:
                await self.publish_account(self.account)

        now_utc = self.now_utc_exact

        # Nothing to do while the details we hold are still within their lifetime
        if self.account_stamp is not None and (now_utc - self.account_stamp) < timedelta(minutes=ACCOUNT_MAX_AGE_MINUTES):
            return

        # A failed fetch retries after a short delay rather than a full day, but not on every 60 second
        # run() tick, so a sustained API outage does not turn into a poll loop
        if self.account_fetch_stamp is not None and (now_utc - self.account_fetch_stamp) < timedelta(minutes=ACCOUNT_RETRY_MINUTES):
            return

        self.account_fetch_stamp = now_utc
        account = await self.async_get_account()
        if not account:
            return

        # Only treat the details as fresh once we actually have them
        self.account_stamp = now_utc
        if self.storage:
            await self.storage.save("gecloud", "account", account, format="json", expiry=None)
        await self.publish_account(self.account)

    async def async_get_account(self):
        """
        Get the customer account details from GE Cloud and record the account timezone.

        {'id': 2, 'name': 'francesca.holmes.285', 'first_name': 'Maisie', 'surname': 'Walker', 'role': 'VIEWER',
         'email': 'joshua94@martin.com', 'address': '18 Hunt Landing', 'postcode': 'CT6 9AR', 'country': 'UNITED_KINGDOM',
         'telephone_number': '+44(0)7559 260236', 'timezone': 'GMT', 'standard_timezone': 'Europe/London',
         'company': None, 'flags': []}
        """
        account = await self.async_get_inverter_data_retry(GE_API_ACCOUNT)
        if not account:
            return self.account

        self.account = account
        self.set_account_timezone(account)
        return account

    def logical_inverters(self, devices):
        """
        Work out which serials Predbat drives as inverters, and how many logical inverters they form.

        A Gateway in front of more than one battery is a single logical inverter, which is what the
        automatic configuration wires up and what any whole-site limit has to be divided between.
        """
        batteries = devices.get("battery", []) or []
        if not devices.get("ems", None) and devices.get("gateway", None) and len(batteries) > 1:
            return [devices["gateway"]], 1
        return batteries, len(batteries)

    def site_id_from_devices(self, devices):
        """
        Return the one site all the contributing inverters belong to, or None when that is not clear.

        Combining unrelated sites would hide their individual limits, so a mapping that is missing or
        that spans more than one site is treated as unknown rather than picking one of them.
        """
        serials = (devices.get("battery", []) or []) + (devices.get("pv", []) or [])
        site_ids = devices.get("site_ids", {}) or {}
        sites = {site_ids.get(serial, None) for serial in serials}
        if not serials or None in sites or len(sites) != 1:
            return None
        return sites.pop()

    async def async_get_site(self, site_id):
        """
        Get one site's details from GE Cloud, including its import and export limits.

        Reading a site is an optional extra permission on the API key, so a denial must not overwrite
        the authentication state of the inverter endpoints that drive optimisation and health reporting.
        """
        inverter_auth_failed = self.api_auth_failed
        try:
            site = await self.async_get_inverter_data_retry(GE_API_SITE, uuid=site_id)
        finally:
            self.api_auth_failed = inverter_auth_failed
        if not isinstance(site, dict) or not site:
            self.log("GECloud: Site details unavailable for site {}; the API key may not have site read permission".format(site_id))
            return None
        return site

    def apply_site(self, site):
        """Record a site payload and the grid export limit read from it."""
        self.site = site
        limits = site.get("limits", None)
        watts, reason = parse_site_export_limit(limits)
        self.site_export_limit = watts
        if watts is None:
            self.log("GECloud: Site {} export limit not applied: {} (raw limits {}); retaining the configured/default export limit".format(self.site_id, reason, limits))
        else:
            self.log("GECloud: Site {} reports a {}W grid export limit (raw limits {})".format(self.site_id, watts, limits))

    async def load_site_from_storage(self):
        """
        Restore the site details cached by a previous run so a restart does not have to fetch them again.
        """
        if not self.storage:
            return

        cached_site = await self.storage.load("gecloud", "site")
        if not isinstance(cached_site, dict) or not cached_site:
            self.log("GECloud: No valid site details found in storage cache, will fetch")
            return

        cached_id = cached_site.get("id", None)
        if cached_id is not None and self.site_id is not None and cached_id != self.site_id:
            self.log("GECloud: Storage cache holds site {} but the inverters are on site {}, will fetch".format(cached_id, self.site_id))
            return

        site_age = await self.storage.age("gecloud", "site")

        # Keep the cached details even when stale so that a failed fetch still leaves something usable
        self.apply_site(cached_site)

        if site_age is not None and site_age < SITE_MAX_AGE_MINUTES:
            self.site_stamp = self.now_utc_exact - timedelta(minutes=site_age)
            self.log("GECloud: Restored site details from storage cache (age {:.1f} minutes)".format(site_age))
        else:
            self.log("GECloud: Storage cache for the site details is stale (age {}), will re-fetch".format("{:.1f} minutes".format(site_age) if site_age is not None else "unknown"))

    async def update_site(self, first):
        """
        Keep the site details, and the grid export limit taken from them, up to date.

        On startup they are restored from storage and they are only re-fetched from the API every
        SITE_MAX_AGE_MINUTES, so a restart normally costs no extra API call.
        """
        self.site_inverters, _ = self.logical_inverters(self.devices_dict)

        site_id = self.site_id_from_devices(self.devices_dict)
        if site_id is None:
            if first:
                self.log("GECloud: Site details not read: the inverter site mapping is missing or spans multiple sites; set export_limit explicitly if your grid connection is capped")
            return

        if site_id != self.site_id:
            # A different site invalidates whatever we were holding for the previous one
            self.site_id = site_id
            self.site_stamp = None
            self.site_fetch_stamp = None

        if first:
            await self.load_site_from_storage()

        now_utc = self.now_utc_exact

        # Nothing to do while the details we hold are still within their lifetime
        if self.site_stamp is not None and (now_utc - self.site_stamp) < timedelta(minutes=SITE_MAX_AGE_MINUTES):
            return

        # A failed fetch retries after a short delay rather than a full retention period, but not on
        # every run() tick, so a sustained API outage does not turn into a poll loop
        if self.site_fetch_stamp is not None and (now_utc - self.site_fetch_stamp) < timedelta(minutes=SITE_RETRY_MINUTES):
            return

        self.site_fetch_stamp = now_utc
        site = await self.async_get_site(site_id)
        if not site:
            return

        # Only treat the details as fresh once we actually have them
        self.site_stamp = now_utc
        self.apply_site(site)
        if self.storage:
            await self.storage.save("gecloud", "site", site, format="json", expiry=None)

    async def async_get_devices(self):
        """
        Get list of inverters from GE Cloud.
        Returns a dict with:
          "ems": serial (lowercase) of the EMS device (model "Plant EMS") if found
          "battery": list of serials (lowercase) for battery inverters (devices with non-empty batteries)

        {
            'serial_number': 'xxxx', 'firmware_version': 904, 'type': 'GPRS', 'commission_date': '2025-09-23T00:00:00Z',
            'inverter':
                {'serial': 'xxxx', 'status': 'NORMAL', 'last_online': '2025-09-26T18:28:23Z', 'last_updated': '2025-09-26T18:28:23Z',
                 'commission_date': '2024-08-16T00:00:00Z',
                 'info': {
                    'battery_type': 'LITHIUM',
                    'battery': {'nominal_capacity': 52, 'nominal_voltage': 307.2, 'depth_of_discharge': 0.85},
                    'model': 'All-In-One', 'max_charge_rate': 6000, 'max_discharge_rate': 6000},
                    'warranty': {'type': 'Standard', 'expiry_date': '2036-08-16T00:00:00Z'},
                    'firmware_version': {'ARM': 616, 'DSP': 616},
                    'connections': {'batteries': [{'module_number': 1, 'serial': '6568', 'firmware_version': 12, 'capacity': {'full': 52, 'design': 52}, 'cell_count': 96, 'has_usb': False, 'nominal_voltage': 307.2}], 'meters': []}, 'flags': ['full-power-discharge-in-eco-mode']}, 'site_id': 61435}
        {
            'serial_number': 'xxxx', 'firmware_version': 206, 'type': 'GPRS', 'commission_date': '2024-05-24T00:00:00Z',
            'inverter':
                {'serial': 'xxxx', 'status': 'NORMAL', 'last_online': '2025-09-26T18:28:22Z', 'last_updated': '2025-09-26T18:28:22Z', 'commission_date': '2024-05-24T00:00:00Z',
                 'info':
                    {'battery_type': 'LITHIUM',
                     'battery': {'nominal_capacity': 52, 'nominal_voltage': 307.2, 'depth_of_discharge': 0.85},
                     'model': 'All-In-One', 'max_charge_rate': 6000, 'max_discharge_rate': 6000},
                     'warranty': {'type': 'Standard', 'expiry_date': '2036-05-29T13:25:55Z'},
                     'firmware_version': {'ARM': 616, 'DSP': 616},
                     'connections': {'batteries': [{'module_number': 1, 'serial': '4316', 'firmware_version': 12, 'capacity': {'full': 49.7, 'design': 52}, 'cell_count': 96, 'has_usb': False, 'nominal_voltage': 307.2}], 'meters': []}, 'flags': ['full-power-discharge-in-eco-mode']}, 'site_id': 61435}
        {
            'serial_number': 'xxxx', 'firmware_version': 206, 'type': 'GPRS', 'commission_date': '2024-05-24T00:00:00Z',
            'inverter':
                {'serial': 'xxxx', 'status': 'NORMAL', 'last_online': '2025-09-26T18:28:07Z', 'last_updated': '2025-09-26T18:28:22Z', 'commission_date': '2024-05-24T00:00:00Z',
                'info':
                    {'battery_type': 'LEAD_ACID',
                     'battery': {'nominal_capacity': 104, 'nominal_voltage': 307.2, 'depth_of_discharge': 0.85},
                     'model': 'Gateway', 'max_charge_rate': 12000, 'max_discharge_rate': 12000},
                     'warranty': {'type': 'Standard', 'expiry_date': '2036-05-29T13:25:55Z'},
                     'firmware_version': {'ARM': 13, 'DSP': 0},
                     'connections': {'datalog': {'serial_number': 'WK2315G357', 'firmware_version': 206, 'type': 'GPRS', 'commission_date': '2024-05-24T00:00:00Z', 'site_id': 61435}, 'batteries': [{'module_number': 1, 'serial': '4316', 'firmware_version': 12, 'capacity': {'full': 49.7, 'design': 52}, 'cell_count': 96, 'has_usb': False, 'nominal_voltage': 307.2}, {'module_number': 1, 'serial': '6568', 'firmware_version': 12, 'capacity': {'full': 52, 'design': 52}, 'cell_count': 96, 'has_usb': False, 'nominal_voltage': 307.2}], 'meters': [{'address': 1, 'serial_number': 2075078, 'manufacturer_code': '3510960161', 'type_code': 33, 'hardware_version': 256, 'software_version': 517, 'baud_rate': 9600}, {'address': 2, 'serial_number': 2021106, 'manufacturer_code': '960823329', 'type_code': 33, 'hardware_version': 256, 'software_version': 517, 'baud_rate': 9600}]}, 'flags': ['full-power-discharge-in-eco-mode', 'is-controllable']}, 'site_id': 61435}
        """

        device_list = await self.async_get_inverter_data_retry(GE_API_DEVICES)
        result = {"gateway": None, "ems": None, "battery": [], "battery_meters": {}, "pv": [], "site_ids": {}}
        if device_list is None:
            return result

        for device in device_list:
            self.log("GECloud: Found device {}".format(device))
            inverter = device.get("inverter", {}) or {}
            serial = inverter.get("serial", None)
            last_updated = inverter.get("last_updated", None)
            info = inverter.get("info", {}) or {}
            model = info.get("model", "").lower()
            # battery = info.get("battery_type", {})
            batteries = inverter.get("connections", {}).get("batteries", []) or []
            meters = inverter.get("connections", {}).get("meters", []) or []
            meter_serials = [m.get("serial_number") for m in meters if m.get("serial_number") is not None]
            if serial:
                serial = serial.lower()
                if last_updated:
                    try:
                        updated_dt = datetime.fromisoformat(last_updated.replace("Z", "+00:00"))
                        age_days = (datetime.now(timezone.utc) - updated_dt).days
                        if age_days > 5:
                            self.log("GECloud: Warn: Skipping device {} as last_updated {} is {} days ago (>5), assuming non-functional".format(serial, last_updated, age_days))
                            continue
                    except (ValueError, TypeError):
                        self.log("GECloud: Warn: Could not parse last_updated {} for device {}, skipping age check".format(last_updated, serial))
                site_id = device.get("site_id", None)
                if site_id is None:
                    site_id = (inverter.get("connections", {}) or {}).get("datalog", {}) or {}
                    site_id = site_id.get("site_id", None)
                if isinstance(site_id, int) and not isinstance(site_id, bool) and site_id > 0:
                    result["site_ids"][serial] = site_id
                if "plant ems" in model:
                    result["ems"] = serial
                elif "gateway" in model or "gw2" in model:
                    result["gateway"] = serial
                elif "giv-pv" in model:
                    result["pv"].append(serial)
                elif batteries or info.get("battery"):
                    result["battery"].append(serial)
                    result["battery_meters"][serial] = meter_serials
            else:
                self.log("GECloud: Warn: Device without serial found: {}".format(device))
        return result

    async def async_get_inverter_status(self, serial, previous=None):
        """
        Get basis status for inverter
        """
        if previous is None:
            previous = {}
        result = await self.async_get_inverter_data_retry(GE_API_INVERTER_STATUS, serial)
        # Display provenance must retain neither missing fields nor an old
        # field under a new timestamp. The ordinary merged control cache stays
        # unchanged; the optional display adapter consumes only this raw sample.
        self.live_display_samples[serial.lower()] = result
        if result is None:
            return previous
        return merge_non_null(result, previous)

    async def async_get_inverter_meter(self, serial, previous=None):
        """
        Get meter data for inverter
        """
        if previous is None:
            previous = {}
        self.meter_new[serial] = False
        meter = await self.async_get_inverter_data_retry(GE_API_INVERTER_METER, serial)
        if meter is None:
            return previous
        # Judged on the response itself, not the merge: a 200 with no data, an error answered with {} and a Gateway's
        # null leaves each merge into a new dict that is no newer than the previous one (#6471)
        self.meter_new[serial] = self.meter_has_load_reading(serial, meter, previous)
        merged = merge_non_null(meter, previous)
        # today/total are objects rather than readings, so a null section with nothing cached to
        # fall back on cannot be kept as None the way a null leaf is - publish_meter would iterate
        # it. Drop it and pick the counters up on the next poll rather than failing the whole read,
        # which would leave a device that nulls one section persistently with no meter data at all.
        for section in ("today", "total"):
            if section in merged and not isinstance(merged[section], dict):
                merged.pop(section)
        return merged

    def meter_has_load_reading(self, serial, meter, previous=None):
        """
        Whether a meter response brought a new value for what load_today reads from this device: an EMS's daily
        counters, balanced by publish_ems_load_today(), otherwise total consumption (consumption_total). A counter
        the response leaves null would be published from its previous value, so it is no new reading (#6471).
        An EMS's solar and battery counters are the exception while they have never had a value (a site without
        panels or a battery): they count as 0 in the balance, so a null there leaves nothing stale.
        """
        if not isinstance(meter, dict):
            return False
        if serial != self.ems_device:
            total = meter.get("total")
            return isinstance(total, dict) and total.get("consumption") is not None
        today = meter.get("today")
        if not isinstance(today, dict) or not isinstance(today.get("grid"), dict):
            return False
        grid = today["grid"]
        if grid.get("import") is None or grid.get("export") is None:
            return False
        previous_today = previous.get("today") if isinstance(previous, dict) else None
        previous_today = previous_today if isinstance(previous_today, dict) else {}
        previous_battery = previous_today.get("battery") if isinstance(previous_today.get("battery"), dict) else {}
        battery = today.get("battery")
        if "battery" in today and not isinstance(battery, dict):
            # The whole battery section null: stale only if it has held a reading before
            return not any(value is not None for value in previous_battery.values())
        battery = battery or {}
        return not any(
            key in section and section[key] is None and previous_section.get(key) is not None for section, previous_section, key in ((today, previous_today, "solar"), (battery, previous_battery, "discharge"), (battery, previous_battery, "charge"))
        )

    async def async_get_inverter_data_retry(self, endpoint, serial="", setting_id="", post=False, datain=None, uuid="", meter_ids="", start_time="", end_time="", command="", measurands=""):
        """
        Retry API call
        """
        data = None
        path = format_ge_endpoint(endpoint, serial, setting_id, uuid, meter_ids, start_time, end_time, command)
        for retry in range(RETRIES):
            try:
                data = await self.async_get_inverter_data(endpoint, serial, setting_id, post, datain, uuid, meter_ids, start_time=start_time, end_time=end_time, command=command, measurands=measurands)
            except GECloudTerminalError as e:
                if not e.quiet:
                    self.log("GECloud: Warn: Request to {} was rejected: {} (code {}), not retrying".format(path, e.message, e.code))
                self.failed_reads += 1
                return None
            if data is not None:
                break
            await asyncio.sleep(RETRY_FACTOR * (retry + 1))
        if data is None:
            self.log("GECloud: Warn: Failed to get data from {}".format(path))
            self.failed_reads += 1
        return data

    def status_time_to_publish(self, device):
        """
        The inverter clock reading to publish for device: the status time carried forward by how long ago it was first seen.

        The status time is the inverter's clock when it took the reading, and the clock skew check compares it with
        Predbat's clock every plan cycle. Polled less often than the plan runs (ge_cloud_status_poll_minutes above 5),
        the reading only gets older between polls, which would read as skew, so it is carried forward by at most two
        poll intervals: one missed poll is absorbed, and an inverter that stops reporting shows its age beyond that as
        skew. At 5 minutes nothing is carried between polls, as before #6471. A 429 hold is carried as well, during the
        hold and after it, at any interval (see status_time_hold_seconds()): the refusal is already reported, and its
        stale reading would otherwise trigger the clock skew restart every cycle, or after the hold if the first poll
        fails. A reading already stale before the hold still shows its age. None when there is no reading.
        """
        seen = self.status_time_seen.get(device)
        if seen is None:
            return None
        time_string, seen_at = seen
        try:
            reading = str2time(time_string)
        except (ValueError, TypeError):
            return time_string
        if reading is None:
            return time_string
        now = self.now_utc_exact
        age = (now - seen_at).total_seconds()
        # Up to two poll intervals (none at 5 minutes), plus however long GivEnergy has held calls off since the reading,
        # during a hold as after it
        allowance = 2 * self.status_poll_seconds if self.status_poll_seconds > PREDICT_STEP * 60 else 0
        carried = min(age, allowance + self.status_time_hold_seconds(device, seen_at))
        if carried <= 0:
            return time_string
        return (reading + timedelta(seconds=carried)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def status_time_hold_seconds(self, device, seen_at):
        """How long GivEnergy has held calls off (HTTP 429) since device's clock reading was seen at seen_at: holds already
        over (banked by end_rate_limit_hold(), which runs on the first answered call), plus the current episode up to its end
        or now. Only the hold counts, from one poll interval before its first refusal (the poll that would have refreshed
        the reading), not the time the reading was already old before that."""
        held = self.status_time_held.get(device, 0)
        if self.rate_limit_since is not None and self.rate_limit_until is not None:
            start = max(seen_at, self.rate_limit_since - timedelta(seconds=self.status_poll_seconds))
            end = min(self.rate_limit_until, self.now_utc_exact)
            held += max(0.0, (end - start).total_seconds())
        return held

    def load_reading_time(self, device):
        """
        When device's latest reading was taken: the inverter's own status time, so a reading GivEnergy hands over late
        does not count as newer than a load window it predates. Never later than when it arrived (an inverter clock
        running fast), nor more than STATUS_TIME_CARRY_MARGIN_SECONDS earlier (one running slow).
        """
        time_string, seen_at = self.status_time_seen[device]
        try:
            reading = str2time(time_string)
        except (ValueError, TypeError):
            reading = None
        if reading is None:
            return seen_at
        # An inverter clock running slow would date every reading before its window: trust it only so far
        return min(seen_at, max(reading, seen_at - timedelta(seconds=STATUS_TIME_CARRY_MARGIN_SECONDS)))

    def load_from_gecloud(self):
        """Whether Predbat's house load (load_today) is taken from GE Cloud entities: set by ge_cloud_automatic, or by hand."""
        entities = self.get_arg("load_today", indirect=False)
        if not isinstance(entities, list):
            entities = [entities]
        return any(isinstance(entity, str) and "_gecloud_" in entity for entity in entities)

    def note_load_reading(self):
        """
        Tell Predbat when the house load from GE Cloud was last refreshed, for the Octopus Intelligent low-load test
        (see dynamic_load_car_load_age()): with status polled every 15 or 30 minutes, a load window with no newer reading in
        it would read a car that has started charging as not charging (#6471).

        The time is the oldest of the devices' latest complete readings (a new status time and a fresh meter), leaving
        out devices that have stopped reporting - a PV inverter asleep at night, an offline inverter - so one of them
        cannot hold the time back for good. Past two poll intervals plus STATUS_TIME_CARRY_MARGIN_SECONDS Predbat
        counts GE Cloud as stopped. Nothing is recorded when the house load is not taken from GE Cloud, or when status is
        polled as often as the plan runs (every PREDICT_STEP minutes, the default): then each plan has a reading from its
        own window, and the reading's own status time, which can lag a few minutes, would hold the test back for nothing.
        """
        if not self.inverter_monitor or not self.load_from_gecloud() or self.status_poll_seconds <= PREDICT_STEP * 60:
            self.base.load_reading_at.pop("gecloud", None)
            return
        max_age_seconds = 2 * self.status_poll_seconds + STATUS_TIME_CARRY_MARGIN_SECONDS
        now = self.now_utc_exact
        reporting = [self.load_read_at[device] for device in self.device_list if device in self.load_read_at and (now - self.load_read_at[device]).total_seconds() <= max_age_seconds]
        if reporting:
            self.base.load_reading_at["gecloud"] = (min(reporting), max_age_seconds)

    def publish_status_time_carried(self):
        """Republish each inverter's clock reading between polls when it has changed - see status_time_to_publish(). Not while the API is denying access to the inverter, when publish_status() has marked the time unavailable."""
        if self.auth_denied_reported:
            return
        for device in self.status_time_seen:
            state = self.status_time_to_publish(device)
            if state is not None and state != self.status_time_carried_published.get(device):
                self.status_time_carried_published[device] = state
                entity_name = f"sensor.{self.prefix}_gecloud_{device}".lower()
                self.dashboard_item(entity_name + "_time", state=state, attributes=attribute_table.get("time", {}), app="gecloud")

    def charger_tick_due(self):
        """Whether charger control is due a tick: once each CHARGER_TICK_MINUTES mark by the clock has passed since the last one."""
        mark = last_clock_mark(self.now_utc_exact, CHARGER_TICK_MINUTES, 0)
        return self.last_charger_tick is None or self.last_charger_tick < mark

    def rate_limit_active(self):
        """Whether GivEnergy API calls are being held off after an HTTP 429."""
        return self.rate_limit_until is not None and self.now_utc_exact < self.rate_limit_until

    def status_poll_due(self):
        """
        Whether the status, meter and EV charger data are due a poll.

        Polls are made by the clock, one minute before each status_poll_seconds boundary (:14, :29, :44 and :59 at
        15 minutes), so the plan at each slot boundary starts from a fresh reading. run() is called about once a
        minute but drifts, so it can skip a minute: a poll is due once the latest poll mark has passed since the last
        poll, which makes a skipped one at the next run. A poll GivEnergy refused is not counted (see run()), so the first
        run after a 429 hold polls; while the hold runs nothing is due.
        """
        if self.rate_limit_active():
            return False
        if self.last_status_poll is None:
            return True
        interval_minutes = self.status_poll_seconds // 60
        return self.last_status_poll < last_clock_mark(self.now_utc_exact, interval_minutes, interval_minutes - 1)

    def start_rate_limit_hold(self, path, retry_after, message=None):
        """
        Hold off every GivEnergy API call after an HTTP 429 for path.

        When GivEnergy's message says the daily allowance is used up, the hold runs to the reset at midnight UK
        time (plus up to RATE_LIMIT_RESET_SPREAD_SECONDS) and is reported in Predbat's status straight away,
        quoting the message. Any other 429 is taken as a burst limit: the hold starts at RATE_LIMIT_INITIAL_SECONDS
        (or carries on from the last hold when that ended under RATE_LIMIT_COOLDOWN_SECONDS ago), doubling each time
        the probe after a hold is refused again, up to RATE_LIMIT_MAX_SECONDS, and lengthened to the server's
        Retry-After when that is longer. It is reported once refusals have gone on for RATE_LIMIT_REPORT_SECONDS.
        Either way the status is reported once per episode.
        """
        now = self.now_utc_exact
        if self.rate_limit_active():
            # A request already in flight when the hold started: the same refusal, not a refused probe
            return
        if self.rate_limit_since is None:
            self.rate_limit_since = now
            if self.rate_limit_cooldown_until is not None and now < self.rate_limit_cooldown_until:
                # Refused again soon after the last hold ended: carry on backing off from it
                seconds = min(max(self.rate_limit_cooldown_seconds, RATE_LIMIT_INITIAL_SECONDS) * 2, RATE_LIMIT_MAX_SECONDS)
            else:
                seconds = RATE_LIMIT_INITIAL_SECONDS
        elif self.rate_limit_allowance:
            # The hold just over was the allowance one: a refusal after it starts the backoff afresh
            seconds = RATE_LIMIT_INITIAL_SECONDS
        else:
            seconds = min(max(self.rate_limit_seconds, RATE_LIMIT_INITIAL_SECONDS) * 2, RATE_LIMIT_MAX_SECONDS)
        if isinstance(retry_after, str) and retry_after.strip().isdigit():
            # The least GivEnergy asks for, not the hold: a per-minute window answers a few seconds, which would undo the backoff
            seconds = min(max(seconds, int(retry_after.strip())), RATE_LIMIT_MAX_SECONDS)
        until = allowance_hold_until(now, message)
        allowance_used = until is not None
        self.rate_limit_allowance = allowance_used
        if allowance_used:
            seconds = int((until - now).total_seconds())
        self.rate_limit_seconds = seconds
        self.rate_limit_until = now + timedelta(seconds=seconds)
        refused_minutes = int((now - self.rate_limit_since).total_seconds() // 60)
        if allowance_used:
            self.log(
                'GECloud: Warn: GivEnergy refused {} with HTTP 429: "{}" Holding off all GivEnergy API calls until {} - see ge_cloud_status_poll_minutes'.format(
                    path, message.strip(), self.rate_limit_until.astimezone(pytz.timezone(RATE_LIMIT_RESET_TZ)).strftime("%Y-%m-%d %H:%M %Z")
                )
            )
        else:
            self.log(
                "GECloud: Warn: GivEnergy refused {} with HTTP 429 (too many requests){}{}, holding off all GivEnergy API calls for {} seconds. "
                "Since 1 December 2026 GivEnergy gives personal API keys a daily allowance (about 333 calls a day with paid Premium, 48 with Premium through a partner), "
                "and refuses calls until midnight UK time once it is used up - see ge_cloud_status_poll_minutes".format(
                    path, ': "{}"'.format(message.strip()) if isinstance(message, str) and message.strip() else "", ", refused for {} minutes so far".format(refused_minutes) if refused_minutes else "", seconds
                )
            )
        if not self.rate_limit_reported and (allowance_used or (now - self.rate_limit_since).total_seconds() >= RATE_LIMIT_REPORT_SECONDS):
            self.rate_limit_reported = True
            if allowance_used:
                status = "Warn: GivEnergy's daily API allowance is used up, so Predbat cannot read or control the inverter through GE Cloud until midnight UK time. GivEnergy says: {}".format(message.strip())
            else:
                status = "Warn: GivEnergy has refused API calls for {} minutes (HTTP 429): the account's daily API allowance is probably used up, so Predbat cannot read or control the inverter through GE Cloud until it resets".format(refused_minutes)
            self.rate_limit_status = status
            if getattr(self.base, "record_status", None):
                self.base.record_status(status, had_errors=True)

    def end_rate_limit_hold(self):
        """GivEnergy answered a call with something other than HTTP 429, so any hold-off after one is over."""
        if self.rate_limit_since is None:
            return
        self.log("GECloud: GivEnergy is answering API calls again, after refusing them for {} minutes".format(int((self.now_utc_exact - self.rate_limit_since).total_seconds() // 60)))
        # Bank how long each carried clock reading was held for, before the hold's times are cleared
        for device, (_, seen_at) in self.status_time_seen.items():
            self.status_time_held[device] = self.status_time_hold_seconds(device, seen_at)
        if self.rate_limit_allowance:
            # A fresh allowance: a refusal after it starts the backoff afresh
            self.rate_limit_cooldown_until = None
            self.rate_limit_cooldown_seconds = 0
        else:
            self.rate_limit_cooldown_until = self.now_utc_exact + timedelta(seconds=RATE_LIMIT_COOLDOWN_SECONDS)
            self.rate_limit_cooldown_seconds = self.rate_limit_seconds
        self.rate_limit_until = None
        self.rate_limit_seconds = 0
        self.rate_limit_since = None
        self.rate_limit_reported = False
        self.rate_limit_status = None
        self.rate_limit_allowance = False

    async def async_get_inverter_data(self, endpoint, serial="", setting_id="", post=False, datain=None, uuid="", meter_ids="", start_time="", end_time="", command="", measurands="", _retried_oauth=False):
        """
        Basic API call to GE Cloud
        """
        path = format_ge_endpoint(endpoint, serial, setting_id, uuid, meter_ids, start_time, end_time, command)

        # GivEnergy refused a call with HTTP 429 and the hold-off has not run out: make no request
        if self.rate_limit_active():
            self.rate_limit_refusals += 1
            raise GECloudRateLimited(429, "held off after HTTP 429 until {}".format(self.rate_limit_until.strftime("%H:%M:%S %Z")), "rate_limit", quiet=True)

        oauth = self.auth_method == "oauth"
        if oauth and (not await self.check_and_refresh_oauth_token() or not self.access_token):
            self.api_auth_failed = True
            return {}
        key = self.access_token if oauth else self.api_key

        # Increment request counter
        self.requests_total += 1
        url = GE_API_URL + path

        # Add measurands parameters if provided (for EV charger endpoints)
        if measurands:
            url += f"&{measurands}"
        headers = {
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        timeout = aiohttp.ClientTimeout(total=TIMEOUT)
        retry_after = None
        try:
            async with self.http_session(timeout=timeout) as session:
                if post:
                    if datain:
                        async with session.post(url, headers=headers, json=datain) as response:
                            status = response.status
                            retry_after = response_retry_after(response)
                            try:
                                data = await response.json()
                            except (aiohttp.ContentTypeError, json.JSONDecodeError):
                                self.log("GeCloud: Warn: Failed to decode response from {}".format(url))
                                data = None
                    else:
                        async with session.post(url, headers=headers) as response:
                            status = response.status
                            retry_after = response_retry_after(response)
                            try:
                                data = await response.json()
                            except (aiohttp.ContentTypeError, json.JSONDecodeError):
                                self.log("GeCloud: Warn: Failed to decode response from {}".format(url))
                                data = None
                else:
                    async with session.get(url, headers=headers) as response:
                        status = response.status
                        retry_after = response_retry_after(response)
                        try:
                            data = await response.json()
                        except (aiohttp.ContentTypeError, json.JSONDecodeError):
                            self.log("GeCloud: Warn: Failed to decode response from {}".format(url))
                            data = None
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            self.log(f"GECloud: Warn: Exception during request to {url}: {e}")
            self.failures_total += 1
            self.api_auth_failed = False
            record_api_call("givenergy", False, "connection_error")
            return None

        # GivEnergy explains a refusal in the body's message, which the data extraction below drops
        message = data.get("message") if isinstance(data, dict) else None

        # Check data
        if data and "data" in data:
            data = data["data"]
        else:
            data = None

        # Only a 401/403 indicates an auth/subscription problem; any other outcome (success, 404/422,
        # 429, 5xx) clears the flag so a transient failure after an auth failure is not reported as an
        # ongoing access-denied condition.
        self.api_auth_failed = status in [401, 403]
        if status != 429:
            # Any other answer shows GivEnergy is taking calls again
            self.end_rate_limit_hold()

        if status in [200, 201]:
            if data is None:
                data = {}
            # A 200 does not mean the request reached the device: GivEnergy reports device-level
            # failures in the body, with a negative code and a message (for example -7 "Inverter
            # Locked"). Those must not refresh the component health timestamp or be recorded as
            # a successful API call (issue #4896).
            failure = classify_ge_failure(data, endpoint)
            if failure:
                self.failures_total += 1
                record_api_call("givenergy", False, failure["reason"])
                self.log("GECloud: Warn: Request to {} was rejected: {} (code {})".format(path, failure["message"], failure["code"]))
                if not failure["retry"]:
                    # Terminal: raise so the caller aborts rather than retrying
                    raise GECloudTerminalError(failure["code"], failure["message"], failure["reason"])
                # Retryable: hand the body back unchanged so the caller's own retry, and its
                # request-spreading jitter for the timeout codes, work exactly as before
                return data
            self.update_success_timestamp()
            record_api_call("givenergy")
            return data
        elif status in [401, 403]:
            # Authentication / authorisation failure. As well as an invalid API key this now
            # covers accounts without an active GivEnergy Premium subscription, which (since
            # May 2026) is required for cloud API access.
            self.failures_total += 1
            record_api_call("givenergy", False, "auth_error")
            if oauth:
                if status == 401 and not _retried_oauth and await self.handle_oauth_401():
                    return await self.async_get_inverter_data(endpoint, serial, setting_id, post, datain, uuid, meter_ids, start_time, end_time, command, measurands, _retried_oauth=True)
                self.log(f"GECloud: Warn: GivEnergy partner connection was denied for {path} (HTTP {status})")
                return {}
            self.log("GECloud: Warn: API access denied from {}, response code {} — check your GivEnergy API key; a GivEnergy Premium subscription may now be required for API access".format(path, status))
            return {}
        elif status in [404, 422]:
            self.failures_total += 1
            self.log("GECloud: Warn: Failed to get data from {}, response code {}".format(path, status))
            record_api_call("givenergy", False, "client_error")
            return {}
        elif status == 429:
            # GivEnergy is refusing calls: a burst limit, or the daily allowance used up (#6471)
            self.failures_total += 1
            self.rate_limit_refusals += 1
            record_api_call("givenergy", False, "rate_limit")
            self.start_rate_limit_hold(path, retry_after, message)
            raise GECloudRateLimited(429, "refused with HTTP 429", "rate_limit", quiet=True)
        else:
            self.failures_total += 1
            self.log("GECloud: Warn: Failed to get data from {}, response code {}".format(path, status))
            record_api_call("givenergy", False, "server_error")
        return None


class GECloudData(ComponentBase, OAuthMixin):
    """
    GivEnergy Cloud Data download and caching
    """

    # Why the last history download was abandoned on a partner (OAuth) authorisation failure, or None.
    # Declared on the class so an instance built without initialize() (the test mocks) reads None.
    history_auth_error = None

    def initialize(self, ge_cloud_data, ge_cloud_key, ge_cloud_serial, days_previous, auth_method=None, token_expires_at=None, token_hash=None):
        """Initialise the GE Cloud Data component"""
        self.ge_cloud_key = ge_cloud_key
        self._init_oauth(auth_method, ge_cloud_key, token_expires_at if ge_cloud_key else None, "givenergy_cloud")
        self.token_hash = token_hash or ""
        self.ge_cloud_serial_config_item = ge_cloud_serial
        self.days_previous = days_previous
        self.ge_cloud_serial = None
        self.api_fatal = False
        self.ge_url_cache = {}
        self.ge_cloud_data = ge_cloud_data
        self.mdata = []
        # After GivEnergy refuses a download with HTTP 429, no download until this time (#6471)
        self.rate_limit_until = None
        self.rate_limited = False
        # Whether run() has logged the current EMS episode's skip, and the missing serial error, so each is logged once
        self.ems_skip_logged = False
        self.serial_missing_logged = False

        # API request metrics for monitoring
        self.requests_total = 0
        self.failures_total = 0
        self.oldest_data_time = None

    async def run(self, seconds, first):
        """
        Run the client
        """

        ge_cloud_data = self.get_arg("ge_cloud_data", default=self.ge_cloud_data)
        if not ge_cloud_data:
            self.history_auth_error = None
            self.update_success_timestamp()
            return True

        if first:
            self.max_days_previous = max(self.days_previous) + 1
            self.log("GECloud: Starting up with max_days_previous {} and serial {}".format(self.max_days_previous, self.resolve_serial() or "from discovery"))

        if first or seconds % (10 * 60) == 0:
            if self.behind_ems():
                # GE Cloud's records say the site is behind an EMS: decline, once per episode, and resume when it goes
                if not self.ems_skip_logged:
                    self.log("GECloud: GE Cloud Data is not used behind a GivEnergy EMS - skipping the history download")
                    self.ems_skip_logged = True
                    # A new episode: drop what was downloaded before the EMS, so stale history is never served
                    self.mdata = []
                    self.oldest_data_time = None
                # No download is attempted behind an EMS, so an earlier authorisation failure no longer stands
                self.history_auth_error = None
            else:
                self.ems_skip_logged = False
                serial = self.resolve_serial()
                if serial:
                    if serial != self.ge_cloud_serial:
                        self.log("GECloud: GE Cloud Data downloading history for serial {}".format(serial))
                    self.ge_cloud_serial = serial
                    self.serial_missing_logged = False
                    now_utc = self.now_utc_exact
                    # Held off after GivEnergy refused the download with HTTP 429 (#6471)
                    if self.rate_limit_until is None or now_utc >= self.rate_limit_until:
                        await self.download_ge_data(now_utc)
                    if self.history_auth_error:
                        # The partner connection could not authorise the download: fail the run so ComponentBase
                        # counts and logs it, and leave the success timestamp where the last good download put it
                        return False
                elif seconds >= 10 * 60 and not self.serial_missing_logged:
                    # No serial from the user's ge_cloud_serial or GE Cloud's records after the first 10 minutes; until then wait quietly for one
                    self.log("Error: GECloud: GE Cloud Data has no serial to download history for - set ge_cloud_serial, or enable GivEnergy Cloud Direct so it can report one")
                    self.serial_missing_logged = True

        if self.history_auth_error:
            # Between downloads the last one's failure stands: the component must not read as healthy
            # until a download succeeds again, so the timestamp is not advanced
            return True

        self.update_success_timestamp()
        return True

    def resolve_serial(self):
        """
        The serial whose history GE Cloud Data downloads, or None while there is none yet.

        The user's ge_cloud_serial when set (it may be templated, so it is read each time). Otherwise discovery's: of
        GE Cloud's driven inverter records (PV-only records drive nothing), the one in the lowest slot the
        coordinator gave - a record with no slot after every slotted one, ties in report order - and from it the
        first battery it fronts (structural serials, a gateway record), else its own hardware serial. That is the
        first battery GE Cloud used to write into ge_cloud_serial. Called before every download, so a GE Cloud report
        that lands after this component starts is picked up.
        """
        serial = self.get_arg(self.ge_cloud_serial_config_item, default="")
        if serial:
            return serial
        records = [record for record in self.discovery_inverter_records("gecloud") if isinstance(record.get("inverter_type"), str) and record["inverter_type"].strip()]
        if not records:
            return None
        slots = self.discovery_slot_map()
        record = min(records, key=lambda record: (slots.get(record["device_id"]) is None, slots.get(record["device_id"]) or 0))
        fronted = record.get("serials") or []
        if fronted:
            return fronted[0]
        return (record.get("hardware_ids") or {}).get("serial") or None

    def behind_ems(self):
        """Whether GE Cloud's discovery records say the site is behind a GivEnergy EMS (any record with composition "ems"); False when GE Cloud has not reported."""
        return any(record.get("composition") == "ems" for record in self.discovery_inverter_records("gecloud"))

    def active(self):
        """Whether GE Cloud Data serves load history: False while it declines behind a GivEnergy EMS, when Predbat uses the load_today path exactly as if ge_cloud_data were off (Fetch.use_ge_cloud_data())."""
        return not self.behind_ems()

    def clean_ge_url_cache(self, now_utc):
        """
        Clean up the GE Cloud cache
        """
        current_keys = list(self.ge_url_cache.keys())
        for url in current_keys[:]:
            stamp = self.ge_url_cache[url].get("stamp", None)
            mdata = self.ge_url_cache[url].get("data", None)
            if stamp is None or mdata is None:
                del self.ge_url_cache[url]
            else:
                age = now_utc - stamp
                if age.total_seconds() > (24 * 60 * 60):
                    del self.ge_url_cache[url]

    def history_auth_failure(self, reason):
        """Log a partner (OAuth) history read that cannot be authorised and return get_ge_url()'s explicit failure result.

        reason must be sanitised: it is logged and shown as the health message, so never a token or header.
        """
        self.log("GECloud: Warn: GivEnergy history read not authorised: {}".format(reason))
        return GEHistoryAuthFailure(reason), None

    def health_message(self):
        """Say why GivEnergy history is not updating when the partner connection is failing, so the run status points at the reconnect."""
        if self.history_auth_error:
            return "GivEnergy history not updating: {} - reconnect GivEnergy in Predbat.com".format(self.history_auth_error)
        return None

    def is_alive(self):
        """Report a failed partner download immediately while retaining the last good history timestamp."""
        return not self.history_auth_error and super().is_alive()

    async def get_ge_url(self, url, headers, now_utc, max_age_minutes=30, _retried_oauth=False):
        """
        Get data from GE Cloud
        """
        if url in self.ge_url_cache:
            stamp = self.ge_url_cache[url]["stamp"]
            mdata = self.ge_url_cache[url]["data"]
            url_next = self.ge_url_cache[url]["next"]
            age = now_utc - stamp
            if age.seconds < (max_age_minutes * 60):
                self.log("GECloud: Return cached GE data for {} age {} minutes".format(url, dp1(age.seconds / 60)))
                return mdata, url_next

        oauth = self.auth_method == "oauth"
        if oauth:
            parsed = urlsplit(url)
            if parsed.scheme != "https" or parsed.netloc != "api.givenergy.cloud":
                self.log("GECloud: Warn: Refusing a history URL outside the GivEnergy API")
                return {}, None
            if not await self.check_and_refresh_oauth_token() or not self.access_token:
                # No request is made without a usable token, but the failed read is still counted
                record_api_call("givenergy", False, "auth_error")
                reason = "the GivEnergy partner connection needs reconnecting" if self.oauth_failed else "no usable GivEnergy partner access token"
                return self.history_auth_failure(reason)
            headers = {**headers, "Authorization": "Bearer " + self.access_token}

        self.log("Fetching {}".format(url))
        timeout = aiohttp.ClientTimeout(total=30)
        try:
            async with self.http_session(timeout=timeout) as session:
                async with session.get(url, headers=headers) as response:
                    status = response.status
                    if status == 429:
                        # Refused (#6471): stop this download rather than asking for every remaining day. When the
                        # message says the daily allowance is used up, don't download again until it resets;
                        # otherwise (a burst limit) the next 10-minute cycle tries again
                        self.rate_limited = True
                        record_api_call("givenergy", False, "rate_limit")
                        try:
                            body = await response.json()
                        except (aiohttp.ContentTypeError, json.JSONDecodeError):
                            body = None
                        message = body.get("message") if isinstance(body, dict) else None
                        until = allowance_hold_until(now_utc, message)
                        if until:
                            self.rate_limit_until = until
                            self.log('Warn: GECloud: history download refused with HTTP 429: "{}" Not downloading again until {}'.format(message.strip(), until.strftime("%Y-%m-%d %H:%M %Z")))
                        else:
                            self.log("Warn: GECloud: history download refused with HTTP 429 (too many requests){}, trying again in 10 minutes".format(': "{}"'.format(message.strip()) if isinstance(message, str) and message.strip() else ""))
                        return {}, None
                    if status in [200, 201]:
                        try:
                            data = await response.json()
                        except (aiohttp.ContentTypeError, json.JSONDecodeError):
                            record_api_call("givenergy", False, "decode_error")
                            return {}, None
        except (aiohttp.ClientError, asyncio.TimeoutError):
            record_api_call("givenergy", False, "connection_error")
            return {}, None

        if status not in [200, 201]:
            self.log("Warn: GeCloud: Warn: Failed to get data from {} status code {}".format(url, status))
            record_api_call("givenergy", False, "auth_error" if oauth and status in [401, 403] else "server_error")
            if oauth and status == 401 and not _retried_oauth and await self.handle_oauth_401():
                return await self.get_ge_url(url, headers, now_utc, max_age_minutes, _retried_oauth=True)
            if oauth and status in [401, 403]:
                # Terminal for this batch: a 403, a 401 the token refresh could not answer, or the one retry also refused
                return self.history_auth_failure("GivEnergy refused the partner access token (HTTP {}{})".format(status, ", after a token refresh" if _retried_oauth else ""))
            return {}, None

        if not data or "data" not in data:
            return {}, None

        # Convert to minute data
        mdata = []
        darray = data.get("data", None)

        if "links" in data:
            url_next = data["links"].get("next", None)
        else:
            url_next = None

        last_time = None
        for item in darray:
            new_data = {}
            if "time" not in item or "total" not in item:
                continue
            this_time = str2time(item["time"])
            # Align this_time to 5 minute intervals
            if this_time:
                this_time = this_time.replace(second=0, microsecond=0)
                minute = (this_time.minute // 5) * 5
                this_time = this_time.replace(minute=minute)

            # Skip duplicate times (aligned to 5 minutes)
            if this_time == last_time:
                continue
            last_time = this_time

            # Skip duplicate data points, where this data point is the same as the previous one to save space
            # Always keep the last sample in the dataset so we have the most recent totals
            if len(mdata) > 0 and item is not darray[-1]:
                last_data = mdata[-1]
                if last_data["consumption"] == item["total"]["consumption"] and last_data["import"] == item["total"]["grid"]["import"] and last_data["export"] == item["total"]["grid"]["export"] and last_data["pv"] == item["total"]["solar"]:
                    continue

            new_data["last_updated"] = item["time"]
            new_data["consumption"] = item["total"]["consumption"]
            new_data["import"] = item["total"]["grid"]["import"]
            new_data["export"] = item["total"]["grid"]["export"]
            new_data["pv"] = item["total"]["solar"]
            mdata.append(new_data)

        self.ge_url_cache[url] = {}
        self.ge_url_cache[url]["stamp"] = now_utc
        self.ge_url_cache[url]["data"] = mdata
        self.ge_url_cache[url]["next"] = url_next
        record_api_call("givenergy")
        return mdata, url_next

    async def download_ge_data(self, now_utc):
        """
        Download consumption data from GE Cloud
        """
        geserial = self.ge_cloud_serial
        gekey = self.ge_cloud_key

        if not geserial:
            # run() only downloads once resolve_serial() has given a serial, and reports a missing one itself
            return False
        if not gekey and self.auth_method != "oauth":
            self.log("Error: GECloudDirect has been enabled in apps.yaml but ge_cloud_key is not set to your API key")
            return False

        # Load cache if not already loaded
        if self.storage:
            cached = await self.storage.load("gecloud_data", "ge_url_cache")
            self.ge_url_cache = cached if isinstance(cached, dict) else {}
        else:
            self.ge_url_cache = {}

        # Clean old cache entries
        self.clean_ge_url_cache(now_utc)

        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.auth_method != "oauth":
            headers["Authorization"] = "Bearer  " + gekey
        mdata = []
        # Set when a partner (OAuth) read cannot be authorised; the whole batch is then abandoned
        auth_failure = None
        pages_read = False
        days_prev_count = 0
        self.rate_limited = False
        while days_prev_count <= self.max_days_previous and auth_failure is None and not self.rate_limited:
            days_prev = self.max_days_previous - days_prev_count
            time_value = now_utc - timedelta(days=days_prev)
            datestr = time_value.strftime("%Y-%m-%d")
            url = "https://api.givenergy.cloud/v1/inverter/{}/data-points/{}".format(geserial, datestr)
            while url:
                if "?" in url:
                    url += "&pageSize=8000"
                else:
                    url += "?pageSize=8000"
                darray, url = await self.get_ge_url(url, headers, now_utc, 30 if days_prev == 0 else 18 * 60)
                if self.rate_limited:
                    break
                if isinstance(darray, GEHistoryAuthFailure):
                    # Checked before the "today" leniency below: no data for today yet is expected, an
                    # unauthorised connection is not, on any day
                    auth_failure = darray
                    break
                if darray is None:
                    # If we are less than 8 hours into today then ignore errors for today as data may not be available yet
                    if days_prev == 0:
                        self.log("GECloud: Info: No GECloud data available for today yet, continuing")
                        days_prev_count += 1
                        break
                    else:
                        self.log("GECloud: Warn: Error downloading GE data from URL {}".format(url))
                        continue
                else:
                    pages_read = True
                mdata.extend(darray)
                # self.log("Info: GECloud downloaded {} data points".format(len(darray)))
            days_prev_count += 1

        if self.rate_limited:
            # Refused part way through: keep the last complete download (or none) rather than one missing days
            if self.storage:
                await self.storage.save("gecloud_data", "ge_url_cache", self.ge_url_cache, format="yaml", expiry=None)
            self.ge_url_cache = {}
            return False

        if auth_failure is None:
            # Find how old the data is
            last_updated_time = now_utc
            if len(mdata) > 0:
                item = mdata[0]
                try:
                    last_updated_time = str2time(item["last_updated"])
                except (ValueError, TypeError):
                    pass
            self.oldest_data_time = last_updated_time
            self.mdata = mdata
            self.history_auth_error = None
            if pages_read:
                # Only once the whole batch is in, so a batch abandoned part way never reads as a success
                self.update_success_timestamp()
        else:
            self.history_auth_error = auth_failure.reason

        # Save GE URL cache to disk for next time - pages read before an authorisation failure are good data
        if self.storage:
            await self.storage.save("gecloud_data", "ge_url_cache", self.ge_url_cache, format="yaml", expiry=None)
        self.ge_url_cache = {}

        if auth_failure is not None:
            # A partial batch is not published: the last good history and its oldest timestamp stand
            self.log("GECloud: Warn: GivEnergy history download abandoned ({}), keeping the last good history of {} data points".format(auth_failure.reason, len(self.mdata)))
            return False
        return True

    def filter_data(self, mdata, measurement):
        """
        Filter the GECloudData data for a specific measurement (consumption, import, export, pv)
        Remove duplicate data points where the measurement value is the same or less than the previous data point to save space, but always keep the most recent data point

        This allows for smooth interpolation of the data for each measurement while keeping the dataset size manageable, especially for long time periods where values may not change frequently.
        """
        if not mdata:
            return []
        result = []
        prev_value = -1
        for item in mdata:
            if measurement in item:
                current_value = item[measurement]
                # Only keep this data point if the value has changed from the previous data point, or if this is the most recent data point
                if current_value > prev_value or item is mdata[-1]:
                    result.append({"last_updated": item["last_updated"], measurement: current_value})
                    prev_value = current_value
        return result

    def get_data(self):
        """
        Get the GECloudData data
        """
        return self.mdata, self.oldest_data_time


class MockBase(SharedMockBase):  # pragma: no cover
    """Mock base for the GE Cloud command-line harness, with its own cache root."""

    def __init__(self):
        """Initialise the shared mock with the GE Cloud cache root."""
        super().__init__(config_root="./temp_gecloud")


def find_registers_by_name(gecloud_direct, register_name, device=None):  # pragma: no cover
    """
    Find all (entity_id, device, key, raw_name) matches for a register name, optionally restricted to one device serial.

    Matches case-insensitively against both the raw GivEnergy Cloud register name (e.g.
    "Battery_Charge_Power") and its HA-style equivalent (e.g. "battery_charge_power"), so the
    harness can be driven without knowing the API's exact casing. When 'device' is given, only
    that device serial (case-insensitive) is considered, so a name shared by multiple inverters
    can be aimed at a single one.
    """
    register_name_lower = register_name.lower()
    device_lower = device.lower() if device else None
    matches = []
    for entity_id, mapping in gecloud_direct.register_entity_map.items():
        this_device = mapping["device"]
        if device_lower and this_device.lower() != device_lower:
            continue
        key = mapping["key"]
        raw_name = gecloud_direct.settings.get(this_device, {}).get(key, {}).get("name", "")
        if register_name_lower in (raw_name.lower(), regname_to_ha(raw_name)):
            matches.append((entity_id, this_device, key, raw_name))
    return matches


async def test_gecloud_direct(api_key, write_entity=None, write_value=None, write_register_name=None, write_register_value=None, write_register_device=None):  # pragma: no cover
    """
    Test the GECloud Direct API
    """

    print(f"Testing GECloud Direct API with key: {api_key}")

    # Create a mock base object, with a real discovery coordinator: GE Cloud configures the inverters only through it
    mock_base = MockBase()
    harness = CoordinatorHarness(mock_base)
    start = copy.deepcopy(mock_base.args)

    # Create GECloudDirect(mock_base, **arg_dict)
    arg_dict = {
        "ge_cloud_direct": True,
        "api_key": api_key,
        "automatic": True,
    }
    gecloud_direct = GECloudDirect(mock_base, **arg_dict)
    gecloud_direct.component_name = "gecloud"
    harness.register("gecloud", gecloud_direct)
    await gecloud_direct.run(0, True)
    # await gecloud_direct.run(1, False)

    # Review what discovery configured, and how it compares with the previous automatic configuration
    devices = gecloud_direct.devices_dict
    legacy_args = apply_legacy_bindings(gecloud_direct._legacy_bindings(devices), start, mock_base.args_from_apps_yaml)
    checker_lines = [line for line in harness.log_lines if line.startswith(("Info: GECloud: discovery", "Warn: GECloud: discovery", "Info: GECloud: could not compare"))]
    print("")
    print("Discovery review")
    for line in discovery_review_lines(gecloud_direct._discovery_report, harness.coordinator.bindings, mock_base.args, legacy_args, checker_lines, harness.coordinator.hybrid_decision()):
        print(line)

    if write_entity and write_value is not None:
        mapping = gecloud_direct.register_entity_map.get(write_entity, None)
        if mapping is None:
            # Try case-insensitive match
            write_entity_lower = write_entity.lower()
            for entity_id, m in gecloud_direct.register_entity_map.items():
                if entity_id.lower() == write_entity_lower:
                    mapping = m
                    break
        if mapping is None:
            print(f"ERROR: Entity '{write_entity}' not found in register map")
            print("Available entities:")
            for entity_id in sorted(gecloud_direct.register_entity_map):
                m = gecloud_direct.register_entity_map[entity_id]
                print(f"  {entity_id}  (device={m['device']}, key={m['key']})")
        else:
            device = mapping["device"]
            key = mapping["key"]
            print(f"Writing entity '{write_entity}' (device={device}, setting_id={key}) = {write_value}")
            result = await gecloud_direct.async_write_inverter_setting(device, key, write_value)
            if result:
                print(f"Write succeeded: {result}")
            else:
                print(f"Write failed for entity '{write_entity}'")

    if write_register_name and write_register_value is not None:
        matches = find_registers_by_name(gecloud_direct, write_register_name, device=write_register_device)
        if not matches:
            if write_register_device:
                print(f"ERROR: Register '{write_register_name}' not found on device '{write_register_device}'")
            else:
                print(f"ERROR: Register '{write_register_name}' not found on any device")
            print("Available registers:")
            seen = set()
            for mapping in gecloud_direct.register_entity_map.values():
                raw_name = gecloud_direct.settings.get(mapping["device"], {}).get(mapping["key"], {}).get("name", "")
                label = f"{raw_name}  (ha_name={regname_to_ha(raw_name)}, device={mapping['device']})"
                if label not in seen:
                    seen.add(label)
                    print(f"  {label}")
        else:
            distinct_devices = {device for _, device, _, _ in matches}
            if not write_register_device and len(distinct_devices) > 1:
                print(f"Warn: Register '{write_register_name}' matched {len(distinct_devices)} devices ({', '.join(sorted(distinct_devices))}) - writing to all of them. Pass --device to target just one.")
            for _entity_id, device, key, raw_name in matches:
                print(f"Writing register '{raw_name}' (device={device}, setting_id={key}) = {write_register_value}")
                result = await gecloud_direct.async_write_inverter_setting(device, key, write_register_value)
                if result:
                    print(f"Write succeeded: {result}")
                else:
                    print(f"Write failed for device {device} register '{raw_name}'")

    await gecloud_direct.final()

    print("Test completed")


def main():  # pragma: no cover
    """
    Main function for command line execution to test Octopus API
    """
    import argparse

    parser = argparse.ArgumentParser(description="Test GECloud Direct API")
    parser.add_argument("--api-key", required=True, help="GECloud Direct API key")
    parser.add_argument("--write-entity", default=None, help="Entity ID to write (e.g. number.predbat_gecloud_SA1234_battery_charge_power)")
    parser.add_argument("--write-value", default=None, help="Value to write to the entity")
    parser.add_argument(
        "--write-register",
        nargs=2,
        default=None,
        metavar=("NAME", "VALUE"),
        help="Register name (raw or HA-style, e.g. Battery_Charge_Power or battery_charge_power) and value to write",
    )
    parser.add_argument("--device", default=None, help="Device serial to restrict --write-register to, when the register name is shared by more than one device")

    args = parser.parse_args()

    write_register_name, write_register_value = args.write_register if args.write_register else (None, None)

    # Run the test
    asyncio.run(
        test_gecloud_direct(
            args.api_key,
            write_entity=args.write_entity,
            write_value=args.write_value,
            write_register_name=write_register_name,
            write_register_value=write_register_value,
            write_register_device=args.device,
        )
    )


if __name__ == "__main__":
    main()
