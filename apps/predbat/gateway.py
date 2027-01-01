"""ESP32 Gateway MQTT component.

Provides full inverter telemetry and control via the ESP32 gateway's
MQTT interface. Registered in COMPONENT_LIST as 'gateway'. This is
the sole data source and control interface for SaaS users with a
gateway — no Home Assistant in the loop.
"""

import asyncio
import datetime
import json
import math
import os
import re
import ssl
import threading
import time
import uuid
import traceback
from utils import calc_percent_limit, export_mode_of, export_target_of, export_power_of, parse_car_plan_windows, in_car_plan_window, strptime_aware, givenergy_model_is_hybrid
from const import EXPORT_MODE_FREEZE, EXPORT_MODE_IDLE, MINUTE_WATT, PREDBAT_MODE_OPTIONS, PREDBAT_MODE_MONITOR
import pytz as _pytz

from component_base import ComponentBase, writes
from bindings import BINDING_SETTINGS, SITE_SETTINGS, SUMMED_SETTINGS, slot_value
from coordinator import charger_with_stub_car, inverter_record
from live_display import live_display_payload, validated_binding, visibility_payload

try:
    import gateway_status_pb2 as pb
    from google.protobuf import json_format as _pb_json_format

    HAS_PROTOBUF = True
except (ImportError, Exception):
    pb = None
    _pb_json_format = None
    HAS_PROTOBUF = False

try:
    import aiohttp

    HAS_AIOHTTP = True
except ImportError:
    aiohttp = None
    HAS_AIOHTTP = False

try:
    import aiomqtt  # noqa: F401 - only checks it is installed; clients are built by self.mqtt_client()

    HAS_AIOMQTT = True
except ImportError:
    HAS_AIOMQTT = False

if not HAS_PROTOBUF:
    raise ImportError("GatewayMQTT requires the 'protobuf' package: pip install protobuf")

# Plan re-publish interval (seconds)
_PLAN_REPUBLISH_INTERVAL = 5 * 60

# Telemetry staleness threshold (seconds)
_TELEMETRY_STALE_THRESHOLD = 120

# How long an identical control command waits for the hub's ack (or, after an ack,
# for telemetry to catch up) before it may be published again (seconds). Covers the
# GWMQTT write_and_poll loop (3 attempts of up to 10 s each, see INVERTER_DEF), so one
# write sends the command once.
_COMMAND_ACK_WINDOW = 30

# Ids kept per tracked command, so an ack for an earlier send of the same value still
# counts (matches the number of recent ids the hub remembers for replay protection)
_COMMAND_ACK_IDS_KEPT = 16

# EVC control: attempts allowed per planned-window state and direction (start or stop) before giving
# up until the window state next changes, and the minimum gap between attempts so the charger's
# telemetry can catch up with the last command first
_EV_COMMAND_ATTEMPTS = 3
_EV_COMMAND_RETRY_SECONDS = 120

# OCPP StatusNotification values meaning a car is plugged in
_EV_CAR_CONNECTED_STATUSES = frozenset({"Preparing", "Charging", "SuspendedEV", "SuspendedEVSE", "Finishing"})

# Charger states in which a start cannot work. Any other status is tried: the hub's status string
# cannot be trusted to show a plugged-in car on older firmware - it reads "Available" after StopTransaction until
# the charger next sends a StatusNotification, so a car left plugged in between two windows looks
# unplugged. The attempt cap bounds the cost when no car is there.
_EV_START_BLOCKED_STATUSES = frozenset({"Unavailable", "Faulted", "Offline"})

# A slot window staged by a select write is shown in place of the Hub's schedule until the
# schedule write switch sends it. One nobody sends (a manual edit with no press) is dropped
# after this long, so the selects show the Hub's own schedule again (seconds).
_STAGED_EXPIRY_SECONDS = 600

# oauth-refresh answers from its stored MQTT token while that token has not reached its own expiry
# (GH#6284), so asking again straight away only gets the same token back. After a reply carrying the
# token already held, the next refresh waits this long, doubled for each repeat up to the cap (seconds).
# The wait ends early once the held token expires, when a real refresh can succeed.
_SAME_TOKEN_REFRESH_BACKOFF = 5 * 60
_SAME_TOKEN_REFRESH_BACKOFF_MAX = 30 * 60

# Sends of one schedule-write command before it is given up as unanswered, one per
# _COMMAND_ACK_WINDOW, and how often the commit looks for its ack (seconds)
_COMMIT_ATTEMPTS = 3
_COMMIT_POLL_SECONDS = 0.5

# How long a publish made from another event loop waits for the gateway's own loop to send it
# (seconds). An MQTT publish is handed to the client almost at once, so this only matters when that
# loop is stuck or gone: the caller is Predbat's control thread, which must not be held there.
_PUBLISH_HANDOVER_SECONDS = 30

# How long enabling read-only on the Hub waits for reset_inverter() to write the safe state first
# (seconds). The reset runs at the next plan execution; one that never comes (Predbat stuck, plan
# failing) must not leave the Hub writable indefinitely, so after this the command is sent anyway.
_READ_ONLY_HANDOVER_WAIT_SECONDS = 15 * 60


def _split_same_day_plan_entries(entries):
    """Split native EMS windows into same-day pieces on the plan's absolute timeline.

    The EMS requires a 23:59 end followed by a separate 00:00 start. Keep hours
    above 23 on later days so the Hub still expires each piece on its intended day.
    """
    split_entries = []
    for entry in entries:
        start = max(0, entry["start_hour"] * 60 + entry["start_minute"])
        end = entry["end_hour"] * 60 + entry["end_minute"]
        while start < end:
            next_midnight = (start // (24 * 60) + 1) * (24 * 60)
            piece_end = min(end, next_midnight - 1)
            if start < piece_end:
                piece = entry.copy()
                piece["start_hour"], piece["start_minute"] = divmod(start, 60)
                piece["end_hour"], piece["end_minute"] = divmod(piece_end, 60)
                split_entries.append(piece)
            start = next_midnight
    return split_entries


# Total startup wait budget, in 0.5 s ticks, shared by the connection and auto-config waits
_STARTUP_WAIT_TICKS = 120 * 2
_STARTUP_WAIT_SECONDS = _STARTUP_WAIT_TICKS * 0.5

# Time options for schedule select entities (HH:MM:SS, one per minute across 24 h)
_GATEWAY_BASE_TIME = datetime.datetime.strptime("00:00", "%H:%M")
_GATEWAY_OPTIONS_TIME = [(_GATEWAY_BASE_TIME + datetime.timedelta(seconds=m * 60)).strftime("%H:%M:%S") for m in range(0, 24 * 60, 5)]


def _serial_suffix(serial):
    """Return the entity-name suffix for an inverter serial.

    Entity IDs use the last six characters of the serial, lower-cased; serials of
    six characters or fewer are used whole.

    Args:
        serial: Inverter serial string.

    Returns:
        str: The lower-cased suffix used in gateway entity IDs.
    """
    return serial[-6:].lower() if len(serial) > 6 else serial.lower()


PLAN_MODE_AUTO = 0
PLAN_MODE_CHARGE = 1
PLAN_MODE_DISCHARGE = 2

# Display timeline slot codes published in predbat_data "timeline"
TIMELINE_IDLE = 0
TIMELINE_CHARGE = 1
TIMELINE_EXPORT = 2
TIMELINE_SOLAR = 3
TIMELINE_IMPORT = 4
# Per-slot modifier published in "timeline_sub", naming the plan's mode for a charge or export slot.
# Devices that do not read it draw the plain code, exactly as before.
# The modifier says which mode the plan puts the slot in, not whether energy flows: a freeze-charge
# window that starts below the reserve still charges up to the reserve before it holds.
TIMELINE_SUB_NONE = 0  # Charge/export to a target, or a slot with no modifier
TIMELINE_SUB_HOLD = 1  # Hold mode - charge target already met, or export target out of reach, so the slot holds
TIMELINE_SUB_FREEZE = 2  # Freeze mode - charge-freeze (limit at the reserve, hold-at-reserve) or freeze export

# Plan row raw state -> (timeline code, timeline_sub modifier)
TIMELINE_STATE_CODES = {
    "Chrg": (TIMELINE_CHARGE, TIMELINE_SUB_NONE),
    "HoldChrg": (TIMELINE_CHARGE, TIMELINE_SUB_HOLD),
    "FrzChrg": (TIMELINE_CHARGE, TIMELINE_SUB_FREEZE),
    "Exp": (TIMELINE_EXPORT, TIMELINE_SUB_NONE),
    "HoldExp": (TIMELINE_EXPORT, TIMELINE_SUB_HOLD),
    "FrzExp": (TIMELINE_EXPORT, TIMELINE_SUB_FREEZE),
}


def timeline_slot_codes(state, pv_forecast):
    """Return the (timeline, timeline_sub) display codes for one plan row.

    Args:
        state: Plan row raw state, e.g. "Chrg" or "HoldChrg".
        pv_forecast: Forecast PV for the slot in kW.

    Returns:
        tuple: (code for "timeline", modifier for "timeline_sub").
    """
    if state in TIMELINE_STATE_CODES:
        return TIMELINE_STATE_CODES[state]
    try:
        pv = float(pv_forecast or 0)
    except (TypeError, ValueError):
        pv = 0.0
    return (TIMELINE_SOLAR if pv > 0.1 else TIMELINE_IMPORT), TIMELINE_SUB_NONE


# GivEnergy holds the charge and discharge rates as a whole percent of nominal battery capacity,
# rounded down - 1300W on a 13.41kWh battery reads back 1206W (#5324)
GIVENERGY_RATE_STEP_PERCENT_OF_CAPACITY = 1
# What the hub's model name carries for a GivEnergy 3-phase unit, lower case
GIVENERGY_3PH_MODEL_TOKEN = "3ph"
GIVENERGY_INVERTER_TYPES = (pb.INVERTER_TYPE_GIVENERGY, pb.INVERTER_TYPE_GIVENERGY_EMS, pb.INVERTER_TYPE_GIVENERGY_GATEWAY)
# Coordinators: a Plant EMS or a GivEnergy Gateway manages battery inverters and has no battery of its own
GATEWAY_COORDINATOR_TYPES = (pb.INVERTER_TYPE_GIVENERGY_EMS, pb.INVERTER_TYPE_GIVENERGY_GATEWAY)
# INVERTER_DEF["GWMQTT"]'s behaviour, stated in every discovery record so the record alone rebuilds the row
# (coordinator.inverter_definition()). A Plant EMS record overrides can_span_midnight (see build_discovery()).
GATEWAY_CAPABILITIES = {
    "support_charge_freeze": True,
    "support_discharge_freeze": True,
    "support_feedin_first": False,
    "can_span_midnight": True,
    "charge_discharge_with_rate": False,
    "charge_control_immediate": False,
    "target_soc_used_for_discharge": False,
}
# Where the discovery record of each inverter in gateway_inverter_serial is kept (see _update_discovery)
# The settings whose apps.yaml value wins over the hub's at every slot: every binding and site setting. On a hub site
# the inverter settings are almost never set by hand, so a value apps.yaml gives (or a predbat.com override) is a
# deliberate override. inverter_type and num_inverters are the coordinator's: a hub inverter only works as GWMQTT.
GATEWAY_KEEP_USER_SETTINGS = tuple(sorted(BINDING_SETTINGS | SITE_SETTINGS))

# Where the configuration the coordinator builds from the hub's records knowingly differs from _legacy_bindings(), with the
# reason. check_automatic_config() logs these at Info, never as a warning.
GATEWAY_KNOWN_DIFFERENCES = {}

GATEWAY_STORAGE_MODULE = "gateway"
# How long a failed save of the discovery records waits before it is tried again
GATEWAY_DISCOVERY_SAVE_RETRY_SECONDS = 5 * 60

# Entity attribute table — keyed by the semantic suffix used in dashboard_item calls
GATEWAY_ATTRIBUTE_TABLE = {
    # Binary sensors
    "gateway_online": {"friendly_name": "Gateway Online", "device_class": "connectivity"},
    "gateway_read_only": {"friendly_name": "Gateway Read-Only (enforced)", "icon": "mdi:lock"},
    # Timestamps
    "inverter_time": {"friendly_name": "Inverter Time", "icon": "mdi:clock", "device_class": "timestamp"},
    # Battery state
    "soc": {"friendly_name": "Battery SOC", "icon": "mdi:battery", "unit_of_measurement": "%", "device_class": "battery", "state_class": "measurement"},
    "battery_power": {"friendly_name": "Battery Power", "icon": "mdi:battery", "unit_of_measurement": "W", "device_class": "power", "state_class": "measurement"},
    "battery_voltage": {"friendly_name": "Battery Voltage", "icon": "mdi:battery", "unit_of_measurement": "V", "device_class": "voltage", "state_class": "measurement"},
    "battery_current": {"friendly_name": "Battery Current", "icon": "mdi:battery", "unit_of_measurement": "A", "device_class": "current", "state_class": "measurement"},
    "battery_temperature": {"friendly_name": "Battery Temperature", "icon": "mdi:thermometer", "unit_of_measurement": "°C", "device_class": "temperature", "state_class": "measurement"},
    "battery_capacity": {"friendly_name": "Battery Capacity", "icon": "mdi:battery", "unit_of_measurement": "kWh", "device_class": "energy"},
    "battery_soh": {"friendly_name": "Battery State of Health", "icon": "mdi:battery-heart", "unit_of_measurement": "%", "state_class": "measurement"},
    "battery_rate_max": {"friendly_name": "Battery Max Charge Rate", "icon": "mdi:battery", "unit_of_measurement": "W", "device_class": "power"},
    "battery_dod": {"friendly_name": "Battery Depth of Discharge", "icon": "mdi:battery", "unit_of_measurement": "*"},
    "battery_charge_today": {"friendly_name": "Battery Charge Today", "icon": "mdi:battery-plus", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    "battery_discharge_today": {"friendly_name": "Battery Discharge Today", "icon": "mdi:battery-minus", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    # PV
    "pv_power": {"friendly_name": "PV Power", "icon": "mdi:solar-power", "unit_of_measurement": "W", "device_class": "power", "state_class": "measurement"},
    "pv_today": {"friendly_name": "PV Today", "icon": "mdi:solar-power", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    # Grid
    "grid_power": {"friendly_name": "Grid Power", "icon": "mdi:transmission-tower", "unit_of_measurement": "W", "device_class": "power", "state_class": "measurement"},
    "grid_voltage": {"friendly_name": "Grid Voltage", "icon": "mdi:transmission-tower", "unit_of_measurement": "V", "device_class": "voltage", "state_class": "measurement"},
    "grid_frequency": {"friendly_name": "Grid Frequency", "icon": "mdi:transmission-tower", "unit_of_measurement": "Hz", "device_class": "frequency", "state_class": "measurement"},
    "import_today": {"friendly_name": "Grid Import Today", "icon": "mdi:transmission-tower", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    "export_today": {"friendly_name": "Grid Export Today", "icon": "mdi:transmission-tower", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    # Load
    "load_power": {"friendly_name": "Load Power", "icon": "mdi:flash", "unit_of_measurement": "W", "device_class": "power", "state_class": "measurement"},
    "load_today": {"friendly_name": "Load Today", "icon": "mdi:flash", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    # Inverter
    "inverter_power": {"friendly_name": "Inverter Power", "icon": "mdi:flash", "unit_of_measurement": "W", "device_class": "power", "state_class": "measurement"},
    "inverter_temperature": {"friendly_name": "Inverter Temperature", "icon": "mdi:thermometer", "unit_of_measurement": "°C", "device_class": "temperature", "state_class": "measurement"},
    "inverter_rate_max": {"friendly_name": "Inverter Max Rate", "icon": "mdi:flash", "unit_of_measurement": "W", "device_class": "power"},
    # Control switches
    "charge_enabled": {"friendly_name": "Charge Enabled", "icon": "mdi:battery-plus"},
    "discharge_enabled": {"friendly_name": "Discharge Enabled", "icon": "mdi:battery-minus"},
    # Control numbers
    "export_limit_w": {"friendly_name": "Export Limit", "icon": "mdi:transmission-tower", "unit_of_measurement": "W", "device_class": "power"},
    "charge_rate": {"friendly_name": "Charge Rate", "icon": "mdi:battery-plus", "unit_of_measurement": "W", "min": 0, "max": 10000, "step": 10},
    "discharge_rate": {"friendly_name": "Discharge Rate", "icon": "mdi:battery-minus", "unit_of_measurement": "W", "min": 0, "max": 10000, "step": 10},
    "reserve_soc": {"friendly_name": "Reserve SOC", "icon": "mdi:battery-lock", "unit_of_measurement": "%", "min": 0, "max": 100, "step": 1},
    "target_soc": {"friendly_name": "Target SOC", "icon": "mdi:battery-arrow-up", "unit_of_measurement": "%", "min": 0, "max": 100, "step": 1},
    # Schedule selects (HH:MM:SS options)
    "schedule_write": {"friendly_name": "Schedule Write", "icon": "mdi:calendar-sync"},
    "charge_slot1_start": {"friendly_name": "Charge Slot 1 Start", "icon": "mdi:clock-start", "options": _GATEWAY_OPTIONS_TIME},
    "charge_slot1_end": {"friendly_name": "Charge Slot 1 End", "icon": "mdi:clock-end", "options": _GATEWAY_OPTIONS_TIME},
    "discharge_slot1_start": {"friendly_name": "Discharge Slot 1 Start", "icon": "mdi:clock-start", "options": _GATEWAY_OPTIONS_TIME},
    "discharge_slot1_end": {"friendly_name": "Discharge Slot 1 End", "icon": "mdi:clock-end", "options": _GATEWAY_OPTIONS_TIME},
    # EMS aggregate entities
    "ems_total_soc": {"friendly_name": "EMS Total SOC", "icon": "mdi:battery", "unit_of_measurement": "%", "device_class": "battery", "state_class": "measurement"},
    "ems_total_charge": {"friendly_name": "EMS Total Charge Power", "icon": "mdi:battery-plus", "unit_of_measurement": "W", "device_class": "power", "state_class": "measurement"},
    "ems_total_discharge": {"friendly_name": "EMS Total Discharge Power", "icon": "mdi:battery-minus", "unit_of_measurement": "W", "device_class": "power", "state_class": "measurement"},
    "ems_total_grid": {"friendly_name": "EMS Total Grid Power", "icon": "mdi:transmission-tower", "unit_of_measurement": "W", "device_class": "power", "state_class": "measurement"},
    "ems_total_pv": {"friendly_name": "EMS Total PV Power", "icon": "mdi:solar-power", "unit_of_measurement": "W", "device_class": "power", "state_class": "measurement"},
    "ems_total_load": {"friendly_name": "EMS Total Load Power", "icon": "mdi:flash", "unit_of_measurement": "W", "device_class": "power", "state_class": "measurement"},
    # Sub-inverter temperature (entity suffix is "_temp")
    "temp": {"friendly_name": "Sub-Inverter Temperature", "icon": "mdi:thermometer", "unit_of_measurement": "°C", "device_class": "temperature", "state_class": "measurement"},
    # EV charger (OCPP) — device-level entities, present when a charge point is connected
    "ev_online": {"friendly_name": "EV Charger Online", "icon": "mdi:ev-station", "device_class": "connectivity"},
    "ev_connected": {"friendly_name": "EV Car Connected", "icon": "mdi:car-electric", "device_class": "plug"},
    "ev_plugged": {"friendly_name": "EV Car Plugged In", "icon": "mdi:ev-plug-type2", "device_class": "plug"},
    "ev_session_active": {"friendly_name": "EV Charging Active", "icon": "mdi:ev-station", "device_class": "battery_charging"},
    "ev_charging": {"friendly_name": "EV Drawing Power", "icon": "mdi:ev-station", "device_class": "battery_charging"},
    "ev_status": {"friendly_name": "EV Charger Status", "icon": "mdi:ev-station"},
    "ev_power": {"friendly_name": "EV Charge Power", "icon": "mdi:ev-station", "unit_of_measurement": "W", "device_class": "power", "state_class": "measurement"},
    "ev_session_energy": {"friendly_name": "EV Session Energy", "icon": "mdi:ev-station", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total"},
    "ev_soc": {"friendly_name": "EV Battery SOC", "icon": "mdi:car-electric", "unit_of_measurement": "%", "device_class": "battery", "state_class": "measurement"},
    "ev_current_limit": {"friendly_name": "EV Current Limit", "icon": "mdi:current-ac", "unit_of_measurement": "A", "device_class": "current"},
    "ev_max_current": {"friendly_name": "EV Max Current", "icon": "mdi:current-ac", "unit_of_measurement": "A", "device_class": "current"},
    "ev_voltage": {"friendly_name": "EV Supply Voltage", "icon": "mdi:flash", "unit_of_measurement": "V", "device_class": "voltage", "state_class": "measurement"},
    "ev_eco_mode": {"friendly_name": "EV Eco Mode", "icon": "mdi:leaf"},
    "ev_charge_rate": {"friendly_name": "EV Charge Rate", "icon": "mdi:ev-station", "unit_of_measurement": "kW", "device_class": "power"},
}


def extract_rate_anchors(rate_min, rate_max, import_rate, export_rate):
    """Validate and round the four rate anchors for the device payload.

    Returns a dict with rate_min / rate_max / import_rate / export_rate rounded
    to 0.01 p/kWh (matching the marginal-cost matrix precision), or None if any
    value is missing, non-numeric, or non-finite (NaN/Inf) so the device falls
    back to its plan-aware RAG and the payload never carries invalid JSON
    tokens.
    """
    try:
        rate_min = round(float(rate_min), 2)
        rate_max = round(float(rate_max), 2)
        rate_import = round(float(import_rate), 2)
        rate_export = round(float(export_rate), 2)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(rate_min) and math.isfinite(rate_max) and math.isfinite(rate_import) and math.isfinite(rate_export)):
        return None
    return {"rate_min": rate_min, "rate_max": rate_max, "import_rate": rate_import, "export_rate": rate_export}


# gateway_integrate_power: power is not taken to have held across a telemetry gap longer than this,
# so nothing is integrated over it
GATEWAY_INTEGRATE_MAX_GAP_SECONDS = 15 * 60
# gateway_integrate_power: the most PV a hub pv_today counter can gain between two samples, as a rate
# plus one counter step. A larger rise is the counter returning from a dropped sample, not generation
GATEWAY_INTEGRATE_MAX_PV_W = 50000
GATEWAY_INTEGRATE_PV_STEP_WH = 200


def parse_display_flag(name, value):
    """Parse a display role flag, raising ValueError for anything not clearly true or false.

    These flags decide whether the engine controls an inverter or only feeds a display, so a
    typo or a stray 0/1 must fail loudly rather than quietly pick a mode.
    """
    if isinstance(value, str):
        text = value.strip().lower()
        if text not in ("true", "false", "1", "0", "yes", "no", "on", "off"):
            raise ValueError(f"{name} must be a boolean")
        return text in ("true", "1", "yes", "on")
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean")
    return value


def parse_display_preference(name, value, default):
    """Parse a cosmetic display preference, returning (value, error).

    Unlike the role flag, a bad screen preference must never stop the component,
    since that would take inverter control down with it. A 0/1 int (which
    get_arg passes through unconverted) is read as false/true; anything else
    unreadable falls back to the default and returns an error to log.

    Strings from apps.yaml never reach the fallback: get_arg's bool handling
    (resolve_arg) has already turned any string into true or false, without a
    warning. The fallback covers values passed directly and non-string types.
    """
    if isinstance(value, int) and not isinstance(value, bool) and value in (0, 1):
        return bool(value), None
    try:
        return parse_display_flag(name, value), None
    except ValueError as error:
        return default, str(error)


def truncate_utf8(text, max_bytes):
    """Cut text to at most max_bytes of UTF-8 without splitting a character.

    The Hub decodes these strings into fixed byte buffers, so a character count
    under-measures anything non-ASCII (a pound sign is two bytes).
    """
    return str(text).encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")


class GatewayMQTT(ComponentBase):
    """ESP32 Gateway MQTT component for PredBat.

    Static methods handle data transformation (protobuf <-> entities/commands).
    Instance methods handle MQTT lifecycle and ComponentBase integration.
    """

    # Guards the command id counter and the in-flight command map, which are touched both by
    # control writes (engine thread) and by acks arriving on the MQTT listener's loop.
    _command_lock = threading.Lock()
    # Guards _staged: select and switch events arrive on Home Assistant's thread, commits and
    # telemetry run on the gateway's own loop
    _staged_lock = threading.Lock()

    # INVERTER_DEF["GWMQTT"]'s write timing: the hub acks a write over MQTT, so inverter.py waits 10 s before
    # reading it back and retries 3 times with backoff. Stated here so a discovery record rebuilds the row
    # (coordinator.inverter_definition()); inverter.py itself still reads the row.
    WRITE_AND_POLL_SLEEP = 10
    WRITE_MAX_RETRY = 3
    WRITE_BACKOFF = True

    # Defaults for an instance built without initialize()
    gateway_shared_ct = True
    gateway_integrate_power = False
    gateway_inverter_serial = ()
    gateway_display_only = False
    gateway_display_enabled = True
    gateway_display_visibility = None
    gateway_live_display = False
    gateway_live_display_binding = None
    _integrated_energy = None
    _unavailable_inverters = ((), ())
    _discovery = {}  # replaced, never changed in place, so this default is not shared state
    _unlisted_batteries = frozenset()
    _discovery_dirty = False
    _discovery_save_retry_at = 0
    _pv_only_serials = ()
    _pv_only_counters = ()
    _coordinator_seen = False
    topic_topology = None
    _topology_subscribe_warned = False
    _lattice_plant = None
    _startup_topology = None
    _startup_multiple = None
    _verified_plant = None
    _displaced_plant = None
    _active_plant = None
    _awaiting_plant_status = False
    _conflicted_gateway = None
    _retired_aio = None
    _last_solar_serial = None
    _configured_inverter_serials = frozenset()
    _automatic_unavailable_warned = False
    _ev_unavailable_warned = False
    _ev_register_failed = False  # _register_ev_car() raised, so the next status runs auto-config again
    _last_ev_status = None
    _ev_device_id = None  # discovery device_id of the charger _register_ev_car() chose, whether or not it has a charge point id
    _configured_ev_chargers = frozenset()  # replaced, never changed in place
    _ev_control_cp_id = None  # its charge point id
    _ev_place = 0  # its place among the chargers of the status it was registered from
    _ev_rate_kw = None  # its charge rate when it was registered, None for one _take_back_ev_charger() took back
    _ev_rate_written = None  # (car number, device_id, rate) of the charge rate setting that holds the hub's value, None for none
    _ev_rate_replaced = None  # what that setting held before
    _ev_windows_car = None  # the car whose plan _ev_windows holds, None when there is no plan to act on
    _ev_driven = None  # (charge point id, car number) the start and stop attempts were counted for
    _automatic_check_logged = frozenset()  # replaced, never changed in place
    _bound_gateway_serial = None
    _inverter_slot_serials = ()
    _slots_without_capacity = frozenset()
    _ev_last_soc = {}  # replaced, never changed in place
    _last_ratings = {}  # replaced, never changed in place
    _assumed_ratings = frozenset()
    _commanded_serials_sent = None  # the declaration last sent with set_commanded_serials
    _commanded_serials_sent_time = 0
    _reserve_before_zero = {}  # replaced, never changed in place
    gateway_device_id = None

    def initialize(
        self,
        gateway_device_id=None,
        mqtt_host=None,
        mqtt_port=8883,
        mqtt_token=None,
        gateway_inverter_serial=None,
        gateway_evc_automatic=False,
        gateway_evc_control=False,
        gateway_shared_ct=True,
        gateway_integrate_power=False,
        gateway_display_only=False,
        **kwargs,
    ):
        """Initialize gateway configuration and build MQTT topic strings.

        Args:
            gateway_device_id: The gateway's device ID (e.g. "pbgw_abc123").
            gateway_display_only: Publish display data without registering or controlling any inverter
                or EV charger. The hub must already be parked by its standby controller.
            mqtt_host: MQTT broker hostname.
            mqtt_port: MQTT broker port (default 8883 for TLS).
            mqtt_token: JWT access token for MQTT authentication.
            gateway_inverter_serial: Optional serial number(s) to restrict which inverters are configured.
                If not set, all inverters are used. May be a string or a list of strings.
            gateway_evc_automatic: When True, automatically register a connected OCPP EV charger as a
                PredBat car so the optimizer plans for it. Off by default so existing gateway users are
                unaffected. Set to ``true`` in apps.yaml to enable.
            gateway_evc_control: When True (requires gateway_evc_automatic), reconcile the charger once per
                minute against the planned car-charging windows: inside a window with no session, when the
                charger is not Unavailable/Faulted/Offline, send SetChargingProfile plus RemoteStartTransaction;
                outside every window with a session active, send RemoteStopTransaction - whoever started that session.
            gateway_shared_ct: When True (the default), several inverters are taken to share one grid CT
                clamp, so each reports the same grid and load. Only the first inverter's grid and load
                readings are then used, so the house's grid and load are not counted once per inverter.
                Set to False where each inverter has its own clamp, and the readings are summed.
            gateway_integrate_power: When True, today's import, export and load are integrated from grid
                and battery power instead of taken from the hub's energy counters, for inverters whose
                counters cannot be trusted (see _update_integrated_energy()). Off by default.
            **kwargs: Additional keyword arguments (ignored).
        """
        self.gateway_device_id = gateway_device_id
        self.gateway_display_enabled, display_error = parse_display_preference("gateway_display_enabled", kwargs.get("gateway_display_enabled", True), True)
        if display_error:
            self.log(f"Warn: GatewayMQTT: {display_error}; using true")
        self.gateway_display_visibility = kwargs.get("gateway_display_visibility")
        self.gateway_live_display, live_error = parse_display_preference("gateway_live_display", kwargs.get("gateway_live_display", False), False)
        if live_error:
            self.log(f"Warn: GatewayMQTT: {live_error}; using false")
        self.gateway_live_display_binding = kwargs.get("gateway_live_display_binding")
        self._last_live_display_publish = 0  # monotonic time of the last live display publish, 0 for none yet
        self._last_live_binding = None
        self._last_live_binding_publish = 0  # monotonic time of the last display binding publish, 0 for none yet
        self.gateway_display_only = parse_display_flag("gateway_display_only", gateway_display_only)
        self.gateway_evc_automatic = bool(gateway_evc_automatic)
        self.gateway_evc_control = bool(gateway_evc_control)
        self.gateway_shared_ct = bool(gateway_shared_ct)
        self.gateway_integrate_power = bool(gateway_integrate_power)
        # Today's import, export and load integrated from power while gateway_integrate_power is on
        # (see _update_integrated_energy()). None while it is off or no inverter is bound yet.
        self._integrated_energy = None
        self.mqtt_host = mqtt_host
        self.mqtt_port = mqtt_port
        self.mqtt_token = mqtt_token

        # Normalise the serial filter to a list. Whitespace-only values are
        # equivalent to an unset filter, including when they arrive inside a
        # list or a JSON-encoded list.
        if gateway_inverter_serial is None:
            serials = []
        elif isinstance(gateway_inverter_serial, list):
            serials = gateway_inverter_serial
        else:
            serial_value = gateway_inverter_serial.strip() if isinstance(gateway_inverter_serial, str) else gateway_inverter_serial
            if isinstance(serial_value, str) and (serial_value.startswith("{") or serial_value.startswith("[")):
                try:
                    parsed = json.loads(serial_value)
                    if isinstance(parsed, list):
                        serials = parsed
                    else:
                        serials = [parsed]
                except json.JSONDecodeError:
                    serials = [serial_value]
            else:
                serials = [serial_value]
        self.gateway_inverter_serial = [serial for value in serials if value is not None and (serial := str(value).strip())]
        self.mqtt_token_expires_at = 0

        # MQTT topic strings
        self._topic_base = f"predbat/devices/{gateway_device_id}" if gateway_device_id else "predbat/devices/unknown"
        self.topic_status = f"{self._topic_base}/status"
        self.topic_topology = f"{self._topic_base}/topology"
        self._lattice_plant = None
        self._startup_topology = None
        self._startup_multiple = None
        self._verified_plant = None
        self._displaced_plant = None
        self._active_plant = None
        self._awaiting_plant_status = False
        self._conflicted_gateway = None
        self._retired_aio = None
        self._last_solar_serial = None
        self._topology_subscribe_warned = False
        self.topic_online = f"{self._topic_base}/online"
        self.topic_schedule = f"{self._topic_base}/schedule"
        self.topic_command = f"{self._topic_base}/command"
        self.topic_ack = f"{self._topic_base}/ack/+"
        self._ack_topic_prefix = f"{self._topic_base}/ack/"

        # Runtime state
        self._mqtt_client = None
        self._mqtt_task = None
        self._mqtt_connected = False
        self._gateway_online = False
        self._last_telemetry_time = 0  # monotonic time (see monotonic()) of the last status with an inverter in it, 0 until one arrives
        self._last_ev_status = None  # the last /status, once one has carried EV chargers, for EVC control; it may have none itself
        self._last_ev_status_time = 0  # monotonic time it arrived - also refreshed when it has no inverters
        self._last_plan_data = None
        self._last_plan_publish_time = 0  # monotonic time of the last plan publish, 0 for none yet
        # Entries and timezone of the last built plan, kept so the periodic re-publish
        # can rebuild the protobuf with a fresh timestamp (re-sending the cached bytes
        # would keep the original timestamp and the device would think the plan is stale)
        self._last_plan_entries = None
        self._last_plan_timezone = None
        self._plan_version = 0
        self._refresh_in_progress = False
        self._same_token_count = 0  # refreshes in a row that handed back the MQTT token already held
        self._token_refresh_after = 0  # wall-clock epoch before which an unexpired token is not refreshed again
        self._error_count = 0

        # Entity naming prefix
        self.prefix = "predbat"

        # Auto-config state
        self._last_status = None
        self._auto_configured = False
        self._configured_inverter_serials = frozenset()  # serials discovered at the last auto-config
        self._bound_gateway_serial = None
        self._inverter_slot_serials = []  # serial bound to each PredBat inverter slot at the last auto-config
        self._pv_only_serials = ()  # inverters with no battery: counted for PV, never written to
        self._pv_only_counters = ()  # the PV-only inverters whose pv_today counter is counted too (listed ones)
        self._coordinator_seen = False  # a Gateway or Plant EMS has been in a status (see _has_coordinator)
        self._slots_without_capacity = frozenset()  # slots bound with no battery size sensor, re-bound once the hub reports a size
        self._last_ratings = {}  # (entity suffix, rating name) -> the last real value the hub reported
        self._assumed_ratings = frozenset()  # entity suffixes of inverters whose maximum rate has never been reported
        self._reserve_before_zero = {}  # entity suffix -> the last real reserve, set aside when Predbat wrote a reserve of 0
        self._discovery = {}  # upper-case serial -> what the hub last reported it to be (see _update_discovery)
        self._unlisted_batteries = frozenset()
        self._discovery_dirty = False
        self._discovery_save_retry_at = 0
        self._unavailable_inverters = ((), ())
        self._configured_ev_chargers = frozenset()  # EV charge point ids an auto-config has seen, or a previous instance of this component
        self._ev_control_cp_id = None  # charge point id of the charger _register_ev_car() chose, the one gateway_evc_control drives
        self._ev_last_soc = {}  # EV charge point id -> the last SoC the charger reported for the car
        self._last_published_plan = None
        self._pending_plan = None
        self._ev_windows: list = []  # parsed (start_dt, end_dt) charge windows from HA plan attribute
        self._ev_desired = None  # planned-window state at the last reconcile; a change resets the attempts
        self._ev_attempts = {"start": 0, "stop": 0}  # commands published per direction since that change
        self._ev_last_attempt = 0.0  # monotonic time of the last published start/stop, 0 for none yet
        self._ev_unknown_warned = False  # warned that the charger state is unknown in this window state
        self._ev_max_current: dict = {}  # charge_point_id → last known max_current_a from telemetry
        self._suffix_to_serial = {}  # maps entity suffix (last 6 chars of serial) -> full serial string
        # Incrementing counter included in every published command, seeded from the clock so
        # ids do not restart at PBAT1 after a restart: the hub rejects ids it has recently seen
        # as replays, and a late ack for the previous process's PBAT1 must not match ours.
        self._command_id = int(self.wall_time() * 1000)

        # Command acks (predbat/devices/<id>/ack/<command_id>). Control writes are
        # tracked per entity so an identical re-send can wait for the hub's ack
        # instead of queueing another Modbus write every poll. See _send_control().
        self._pending_commands = {}  # entity_id -> {command_ids, outcomes, command, kwargs, state, sent_at, resent, cached (id that updated the cache)}
        self._ack_subscribed = False  # broker granted the ack subscription on this connection
        self._acks_seen = False  # at least one ack matched a tracked command on this connection
        self._ack_subscribe_warned = False  # the denied-subscription warning is logged once
        # Slot windows written but not yet sent to the Hub: (serial suffix, "charge"|"discharge") ->
        # {start, end (HHMM or None), enable (bool or None), at (self.monotonic())}. See _stage_slot().
        self._staged = {}
        self._commit_inflight = set()  # (serial suffix, side) being written to the Hub right now
        self._commit_tasks = set()  # commits started on this loop, kept until done

        # Predbat data publish state (price/timeline for device display)
        self._last_predbat_data = None
        self._last_oversize_warn = None  # self.monotonic() of the last oversize warning

        # Track which inverter serials have received an inverter_reset command
        self._inverter_reset_done = set()
        # Rate caps last sent to the hub with set_rate_cap: serial -> (charge_w, discharge_w)
        self._rate_caps_sent = {}

        # Serials last declared to the hub with set_commanded_serials (None until the first
        # send) and when (monotonic time), so the declaration is repeated periodically even when unchanged
        self._commanded_serials_sent = None
        self._commanded_serials_sent_time = 0

        # Last read-only state sent to the gateway (None until the first send,
        # so the current state is always pushed once on startup)
        self._last_read_only = None
        # Monotonic time of the last set_read_only send, used to force a
        # periodic re-send so the gateway re-syncs even if a command was missed
        self._last_read_only_sent_time = 0
        # Latch so a gateway whose reported read-only state disagrees with what PredBat
        # requested is logged once per transition, not on every status cycle
        self._read_only_mismatch_logged = False
        # Monotonic time enabling read-only was first held back for a pending handover reset
        # (None when nothing is held back), bounding the wait to _READ_ONLY_HANDOVER_WAIT_SECONDS
        self._read_only_held_since = None

        # Set once the first MQTT connection attempt has completed (success or failure)
        self._first_connection_attempted = False

        # Verbose telemetry/command logging for debugging. Enable by setting
        # `gateway_debug: True` in apps.yaml; off by default to avoid log spam.
        if isinstance(self.args, dict):
            debug_val = self.args.get("gateway_debug", False)
            self._debug = str(debug_val).strip().lower() in ["on", "true", "yes", "enabled", "enable", "connected", "1"]
        else:
            self._debug = False

        # Register for plan execution hook so we receive plan updates generically
        if hasattr(self.base, "register_hook"):
            self.base.register_hook("on_plan_executed", self._on_plan_executed)

    def _on_plan_executed(self, charge_windows=None, charge_limits=None, export_windows=None, export_limits=None, charge_rate_w=0, discharge_rate_w=0, soc_max=10, reserve=0, best_soc_min=0, timezone="Europe/London"):
        """Handle plan execution hook — convert PredBat plan to gateway protobuf format.

        Called by the plugin system after execute_plan() completes. Converts
        the optimizer's charge/export windows into ExecutionPlan entries and
        queues them for MQTT publishing on the next run() cycle.
        """
        if self.gateway_display_only:
            return
        plan_entries = []

        # Reserve as a percentage — used to detect freeze charge (charge limit == reserve)
        reserve_percent = calc_percent_limit(reserve, soc_max)
        # Lowest SoC a force export may reach: the reserve or best_soc_min, whichever is higher (as execute.py)
        export_floor_percent = calc_percent_limit(max(reserve, best_soc_min), soc_max)

        # Convert charge windows to plan entries
        for i, window in enumerate(charge_windows or []):
            limit_kwh = charge_limits[i] if i < len(charge_limits or []) else soc_max
            if limit_kwh <= 0:
                continue
            limit = calc_percent_limit(limit_kwh, soc_max)
            charge_power_w = charge_rate_w
            # Freeze charge (charge limit == reserve): hold the current SoC rather than
            # charge to a target. There is no freeze mode, so express it as a charge entry
            # with rate 0 and target 100% — the inverter holds (won't discharge) and solar
            # may still charge it, but no grid charging happens.
            if limit == reserve_percent:
                limit = 100
                charge_power_w = 0
            start_minutes = window.get("start", 0)
            end_minutes = window.get("end", 0)
            # Work out hours and minutes
            start_hour = start_minutes // 60
            start_minute = start_minutes % 60
            end_hour = end_minutes // 60
            end_minute = end_minutes % 60
            # Skip zero-duration windows (start == end after midnight wrap)
            if start_hour == end_hour and start_minute == end_minute:
                self.log(f"Warn: GatewayMQTT: Skipping zero-duration charge window {i} ({start_minutes}-{end_minutes})")
                continue
            plan_entries.append(
                {
                    "enabled": True,
                    "start_hour": start_hour,
                    "start_minute": start_minute,
                    "end_hour": end_hour,
                    "end_minute": end_minute,
                    "mode": PLAN_MODE_CHARGE,  # charge
                    "power_w": charge_power_w,
                    "target_soc": int(limit),
                    "days_of_week": 0x7F,
                    "use_native": True,
                }
            )

        # Convert export/discharge windows to plan entries
        for i, window in enumerate(export_windows or []):
            limit = export_limits[i] if i < len(export_limits or []) else 0
            mode = export_mode_of(limit)
            if mode == EXPORT_MODE_IDLE:
                continue
            if mode == EXPORT_MODE_FREEZE:
                # Freeze export: hold SoC and export only surplus PV rather than force-discharge.
                # There is no freeze mode here, so express it as a discharge entry with rate 0
                # and target = reserve.
                target_soc = reserve_percent
                export_power_w = 0
            else:
                # Low-power export: the planner encodes the chosen export rate in the limit and
                # execute applies the same scaling (see plan.py / execute.py). With low power off
                # there is no fraction, so this is full rate.
                # The planner uses 0 to mean "as far as allowed" (e.g. a manual export), so clamp to
                # max(reserve, best_soc_min): the gateway applies this target as the device's own stop
                # SoC and would otherwise drain below the user's minimum. execute.py floors the
                # export at the same max(target, reserve, best_soc_min) for other inverters.
                target_soc = max(export_target_of(limit), export_floor_percent)
                export_power_w = round(discharge_rate_w * export_power_of(limit))
            start_minutes = window.get("start", 0)
            end_minutes = window.get("end", 0)
            # Work out hours and minutes
            start_hour = start_minutes // 60
            start_minute = start_minutes % 60
            end_hour = end_minutes // 60
            end_minute = end_minutes % 60
            # Skip zero-duration windows
            if start_hour == end_hour and start_minute == end_minute:
                self.log(f"Warn: GatewayMQTT: Skipping zero-duration discharge window {i} ({start_minutes}-{end_minutes})")
                continue
            plan_entries.append(
                {
                    "enabled": True,
                    "start_hour": start_hour,
                    "start_minute": start_minute,
                    "end_hour": end_hour,
                    "end_minute": end_minute,
                    "mode": PLAN_MODE_DISCHARGE,  # discharge
                    "power_w": export_power_w,
                    "target_soc": int(target_soc),
                    "days_of_week": 0x7F,
                    "use_native": True,
                }
            )

        # The cached plan also drives native registers if the cloud goes away.
        # Restrict its windows for the same Hub devices as the live executor.
        if any(inv.inverter_type == "GWMQTT" and inv.inv_can_span_midnight is False for inv in getattr(self.base, "inverters", [])):
            plan_entries = _split_same_day_plan_entries(plan_entries)

        # Sort entries chronologically (earliest start first) — charge and export windows
        # are appended in separate passes above, so without this the gateway would receive
        # them grouped by type rather than in time order. Sorting before the cap also keeps
        # the earliest slots when there are more than the firmware can hold. Tomorrow's
        # windows keep hours >= 24 deliberately so they stay distinct from today's and don't
        # overlap, and so the sort orders today's 22:00 before tomorrow's 06:00 (hour 30).
        plan_entries.sort(key=lambda e: (e["start_hour"], e["start_minute"]))

        # Cap at 6 entries (firmware PlanEntry entries[6] fixed array)
        MAX_PLAN_ENTRIES = 6
        if len(plan_entries) > MAX_PLAN_ENTRIES:
            plan_entries = plan_entries[:MAX_PLAN_ENTRIES]

        self.log(f"Info: GatewayMQTT: Plan entries ({len(plan_entries)}): " + ", ".join(f"mode={e['mode']} {e['start_hour']:02d}:{e['start_minute']:02d}-{e['end_hour']:02d}:{e['end_minute']:02d}" for e in plan_entries))

        # Queue plan for async publishing (picked up by run() cycle)
        if self._plan_changed(plan_entries):
            self._pending_plan = (plan_entries, timezone)

    @staticmethod
    def _ev_discovery_id(ev):
        """The device_id a charger is reported to discovery under, for the report and the control alike."""
        return "gateway:evc:{}".format(ev.charge_point_id or "unknown")

    def _take_back_ev_charger(self):
        """Register the charger a previous instance of this component did, which the coordinator still holds with its car.

        Without it a restarted Hub whose first status leaves the charger out would give its car to GivEnergy Cloud's copy of the
        same charger. Its charge rate is not held, so that waits until the charger is seen and registered again.
        """
        coordinator = self._coordinator()
        if self._ev_device_id or not coordinator or not self.gateway_evc_automatic or self.gateway_display_only:
            return
        held = [record["device_id"] for record in coordinator.charger_records(self.component_name)]
        for place, device_id in enumerate(held):
            told = self.discovery_charger_car(device_id)
            if told is not None and told[0] is not None:
                # The device_id is "gateway:evc:{charge point id}", "unknown" standing for none (_ev_discovery_id())
                ids = [None if held_id == self._ev_discovery_id(pb.EvCharger()) else held_id.split(":", 2)[2] for held_id in held]
                self._ev_device_id, self._ev_place, self._ev_control_cp_id = device_id, place, ids[place]
                self._configured_ev_chargers = frozenset(cp_id for cp_id in ids if cp_id)
                return

    def _ev_planned_car(self):
        """The car number discovery gave the registered charger, once a car plan from a cycle that began after it did is published; None until then.

        An older plan was made for whichever charger had the number before, or by an earlier run. None too when no charger is
        registered, it has no car, or there is no coordinator.
        """
        told = self.discovery_charger_car(self._ev_device_id) if self._ev_device_id else None
        if told is None:
            return None
        car, given = told
        published = self.base.car_plan_published
        return car if published is not None and published > given else None

    @staticmethod
    def _ev_rate_setting(car):
        """The charge rate setting of a car."""
        return f"car_charging_rate_{car}" if car else "car_charging_rate"

    def _write_ev_charge_rate(self):
        """Write the registered charger's rate to its car's charge rate setting, once per car number, charger and registered rate.

        Left until the number has stood for a published plan: the setting is saved, and at start up the charger can be car 0
        for a moment before another takes that number, whose own rate must not be overwritten. When the number changes later
        the old one's setting is put back first. A failure is logged and tried again next cycle, as the rest of the cycle
        controls the battery.
        """
        try:
            self._put_back_ev_charge_rate()
            car = self._ev_planned_car()
            wanted = (car, self._ev_device_id, self._ev_rate_kw)
            if car is None or self._ev_rate_kw is None or wanted == self._ev_rate_written:
                return
            setting = self._ev_rate_setting(car)
            replaced = self.get_arg(setting, None)
            if self._ev_rate_written and replaced == self._ev_rate_written[2]:
                # Still the hub's own value, for the same car
                replaced = self._ev_rate_replaced
            # car_charging_rate is a UI config item (input_number), so update it via expose_config. get_arg() consults
            # HA/UI config before args, so set_arg() would be ignored
            self.expose_config(setting, self._ev_rate_kw)
            self._ev_rate_written = wanted
            self._ev_rate_replaced = replaced
        except Exception as e:
            self.log(f"Warn: GatewayMQTT: failed to set the car charge rate: {e}")

    def _put_back_ev_charge_rate(self):
        """Once discovery gives the registered charger another number, or none, give its old car's charge rate setting the value it had, unless it has been changed since.

        Done without waiting for a plan, as the next one is made for whichever charger has the old number now.
        """
        told = self.discovery_charger_car(self._ev_device_id) if self._ev_rate_written else None
        if told is None or told[0] == self._ev_rate_written[0]:
            return
        car, _, rate = self._ev_rate_written
        setting = self._ev_rate_setting(car)
        if self._ev_rate_replaced is not None and self.get_arg(setting, None) == rate:
            self.expose_config(setting, self._ev_rate_replaced)
        self._ev_rate_written = None

    def _refresh_ev_windows(self):
        """Re-read the planned windows of the registered charger's car from HA and cache them.

        Called once per run() cycle so the minute-level check always has up-to-date window
        boundaries without polling HA every second.  The ``planned`` attribute of
        ``binary_sensor.<prefix>_car_charging_slot`` (``_car_charging_slot_1`` for car 1 and so on) is a
        list of ``{start, end, ...}`` dicts with datetime strings in ``"%m-%d %H:%M:%S"`` format (produced by output.py).

        With no car, or no plan for it newer than its number, there are no windows and ``_ev_windows_car``
        is None: that is not an empty plan, which stops a session.

        Datetimes are localized using ``self.local_tz`` so comparisons respect the component
        timezone and DST transitions.  The plan carries no year; ``utils.parse_car_plan_windows()``
        (shared with the other charger components) rebuilds it around now, so a window that straddles
        New Year is anchored correctly whichever side of midnight it is read (#269).
        """
        self._ev_windows = []
        self._ev_windows_car = None
        # Asked before the windows are read, as a plan published in between would not be the one just read
        car = self._ev_planned_car()
        if car is None:
            return
        planned = self.get_state_wrapper(f"binary_sensor.{self.prefix}_car_charging_slot" + (f"_{car}" if car else ""), attribute="planned")
        if planned is None:
            return
        now = datetime.datetime.now(self.local_tz)
        self._ev_windows = parse_car_plan_windows(planned, now, self.local_tz)
        self._ev_windows_car = car

    def _should_ev_charge_now(self):
        """Return True if the current local time falls inside any planned charge window."""
        return in_car_plan_window(self._ev_windows, datetime.datetime.now(self.local_tz))

    def _ev_charger_status(self, cp_id):
        """Return the latest telemetry for charge point ``cp_id``, or None when it is not usable.

        Not usable means no EV telemetry yet, EV telemetry older than ``_TELEMETRY_STALE_THRESHOLD``, or the
        charger not connected to the hub - its session fields are then stale and it cannot take a command.
        """
        if self._last_ev_status is None or self.monotonic() - self._last_ev_status_time >= _TELEMETRY_STALE_THRESHOLD:
            return None
        # The hub can list a charger twice across a reconnect, one entry stale, so the connected one is its state
        return next((c for c in self._last_ev_status.ev_chargers if c.charge_point_id == cp_id and c.connected), None)

    def _ev_control_read_only(self):
        """Use the live read-only override, falling back to config during startup."""
        read_only = getattr(self.base, "set_read_only", None)
        if read_only is None:
            read_only = self.get_arg("set_read_only", False)
        return bool(read_only)

    @writes
    async def _apply_ev_charging_state(self):
        """Reconcile the charger's reported session against the planned charge windows.

        Called every run() cycle (once per minute). The charger's own telemetry is the state, not a
        remembered command, so a restart, a lost publish or a charger that refused a command all heal
        on a later cycle:

        - inside a window with no session, unless the charger is Unavailable/Faulted/Offline:
          SetChargingProfile at the charger's max current, then RemoteStartTransaction. The status is
          not used to look for a plugged-in car, as older Hub firmware reads "Available" after a stop
        - outside every window with a session active: RemoteStopTransaction. Telemetry does not say who
          started a session, so this stops any session outside the plan, including one started by hand
          or by the charger's own schedule, while gateway_evc_control is on
        - otherwise nothing is sent

        Each direction is tried at most ``_EV_COMMAND_ATTEMPTS`` times, ``_EV_COMMAND_RETRY_SECONDS``
        apart, until the window state next changes; then a warning is logged once, and for a stop
        also recorded in the Predbat status as an error (a refused start is normal with no car plugged in). An attempt only counts once it was actually published. When the charger's
        state is unknown (no fresh EV telemetry, or the charger offline) nothing is sent and, once the
        hub has reported EV chargers at least once, a warning is logged once per window state. Only the charger
        _register_ev_car() chose is controlled, from the plan of the car discovery gave it; without one, or until a plan
        newer than its number is published, nothing is sent (see _refresh_ev_windows()).
        """
        if self._ev_control_read_only():
            # Resume with a fresh retry budget when read only ends.
            self._ev_desired = None
            return
        cp_id = self._ev_control_cp_id
        if not cp_id:
            return
        car = self._ev_windows_car
        if car is None or self._ev_planned_car() != car:
            # Asked again, as the coordinator can change the number on another thread since the windows were read
            return
        if (cp_id, car) != self._ev_driven:
            # Attempts made for another car's plan, or on another charger, do not count
            self._ev_driven = (cp_id, car)
            self._ev_desired = None
        should_charge = self._should_ev_charge_now()
        if should_charge != self._ev_desired:
            self._ev_desired = should_charge
            self._ev_attempts = {"start": 0, "stop": 0}
            self._ev_last_attempt = 0.0
            self._ev_unknown_warned = False
        ev = self._ev_charger_status(cp_id)
        if ev is None:
            # Silent until the first EV status has arrived: at startup the hub simply has not reported yet
            if self._last_ev_status is not None and not self._ev_unknown_warned:
                self.log(f"Warn: GatewayMQTT: EVC control cannot see charger '{cp_id}' (offline, or no EV telemetry in the last {_TELEMETRY_STALE_THRESHOLD}s) - not starting or stopping it")
                self._ev_unknown_warned = True
            return
        if should_charge and not ev.session_active and ev.status not in _EV_START_BLOCKED_STATUSES:
            direction = "start"
        elif not should_charge and ev.session_active:
            direction = "stop"
        else:
            return

        attempts = self._ev_attempts[direction]
        if attempts >= _EV_COMMAND_ATTEMPTS:
            if attempts == _EV_COMMAND_ATTEMPTS:
                message = f"Warn: GatewayMQTT: EVC {direction} for '{cp_id}' not taken by the charger after {attempts} attempts (status {ev.status or 'unknown'}), giving up until the plan changes"
                self.log(message)
                # A start that does not take is normal - nobody plugged a car in for the window. A session
                # that will not stop is a fault: the charger keeps drawing outside the plan
                if direction == "stop":
                    self.base.record_status(message, had_errors=True)
                self._ev_attempts[direction] += 1  # warn once
            return
        if self._ev_last_attempt and self.monotonic() - self._ev_last_attempt < _EV_COMMAND_RETRY_SECONDS:
            return

        if direction == "start":
            current_a = self._ev_max_current.get(cp_id, 32)
            self.log(f"Info: GatewayMQTT: EVC start charging — current_a={current_a} for '{cp_id}' (attempt {attempts + 1})")
            sent = await self._send_ev_command(cp_id, {"action": "SetChargingProfile", "current_a": int(current_a)})
            sent = sent and await self._send_ev_command(cp_id, {"action": "RemoteStartTransaction", "id_tag": "predbat"})
        else:
            self.log(f"Info: GatewayMQTT: EVC stop charging for '{cp_id}' (attempt {attempts + 1})")
            sent = await self._send_ev_command(cp_id, {"action": "RemoteStopTransaction"})
        if sent:
            self._ev_attempts[direction] += 1
            self._ev_last_attempt = self.monotonic()

    @writes
    async def _send_ev_command(self, charge_point_id, command):
        """Publish a single EV command to the shared device command topic.

        The hub only subscribes to ``/command``; EV commands are recognised there by
        ``"command": "ev"`` and routed to its OCPP server, which targets the charger
        named by ``charge_point_id``. The hub answers with a transport ack on
        ``/ack/<command_id>``.

        Args:
            charge_point_id: OCPP charge point id of the charger to control.
            command: Dict with ``action`` key and any command-specific fields.

        Returns:
            True when the command was published, False when it could not be (not connected,
            read-only mode, display mode, or the publish failed).
        """
        if self._ev_control_read_only():
            return False
        if self.gateway_display_only or not (self._mqtt_client and self._mqtt_connected):
            self.log(f"Warn: GatewayMQTT: Not connected — cannot send EV command {command.get('action')} for '{charge_point_id}'")
            return False
        payload = {"command": "ev", "command_id": "PBAT" + str(self._next_command_id()), "charge_point_id": charge_point_id}
        payload.update(command)
        try:
            return await self._publish_raw(self.topic_command, json.dumps(payload).encode())
        except Exception as e:
            self.log(f"Warn: GatewayMQTT: Failed to publish EV command {command.get('action')} for '{charge_point_id}': {e}")
            return False

    async def _startup_wait(self, ticks, ready):
        """Poll ``ready`` at 0.5 s intervals until it is true or the startup budget is spent.

        Args:
            ticks: Ticks already consumed by earlier waits in this startup.
            ready: Zero-argument callable returning True once the wait can end.

        Returns:
            int: The total ticks consumed, to pass to the next wait in the chain.
        """
        while ticks < _STARTUP_WAIT_TICKS and not self.api_stop and not ready():
            await self.sleep(0.5)
            ticks += 1
        return ticks

    async def run(self, seconds, first):
        """Run one cycle, then file the discovery report.

        Every return of _run_cycle() - the first-call path, display-only and the steady state - passes
        through here, so the report is refreshed once per cycle whatever the cycle returned.
        refresh_discovery() owns the compare/retry/guard loop and never raises.
        """
        result = await self._run_cycle(seconds, first)
        self.refresh_discovery()
        return result

    async def _run_cycle(self, seconds, first):
        """Component run loop — called every 60 seconds by ComponentBase.start().

        On the first call, starts the background MQTT listener task.
        Subsequent calls perform housekeeping: token refresh checks and
        plan re-publishing if stale.

        Args:
            seconds: Elapsed seconds since component start.
            first: True on the first invocation.

        Returns:
            True on success, False on failure.
        """
        if not HAS_AIOMQTT:
            self.log("Error: GatewayMQTT: aiomqtt not installed — cannot start")
            return False

        if not self.gateway_device_id or not self.mqtt_host:
            self.log("Error: GatewayMQTT: gateway_device_id and mqtt_host are required")
            return False

        if first:
            await self._load_discovery()
            # Start MQTT listener as a background task
            self._mqtt_task = asyncio.ensure_future(self._mqtt_loop())
            self.log("Info: GatewayMQTT: MQTT listener task started")
            if self.gateway_display_only:
                # The selected inverter provider must not wait for an optional
                # display's broker connection or first telemetry. Component
                # startup and actual display availability are separate states.
                self.api_started = True
                self._update_display_health()
                return True
            # Wait for the first connection attempt and then for the first telemetry →
            # auto-config, so the inverter args are wired up before startup continues.
            # Both waits share the single _STARTUP_WAIT_TICKS budget so an offline gateway
            # device can never stall startup for longer than that.
            ticks = await self._startup_wait(0, lambda: self._first_connection_attempted)
            if not self._first_connection_attempted and not self.api_stop:
                self.log("Warn: GatewayMQTT: First connection attempt not yet complete, continuing startup")
            # The auto-config wait runs even when the first attempt failed: the MQTT loop
            # retries with backoff in the background, so a transient broker failure at
            # startup usually still yields telemetry inside the window. Returning early
            # here declares the component started with no inverter args set, which lets
            # PredBat's startup race ahead of auto-config.
            await self._startup_wait(ticks, lambda: self._auto_configured)
            if not self._auto_configured and not self.api_stop:
                self.log(f"Warn: GatewayMQTT: Auto-config not complete after {_STARTUP_WAIT_SECONDS:.0f}s — gateway device may be offline or MQTT broker unreachable, continuing startup")
            return True

        # Housekeeping on subsequent runs
        try:
            # Check if MQTT task died unexpectedly
            if self._mqtt_task and self._mqtt_task.done():
                exc = self._mqtt_task.exception() if not self._mqtt_task.cancelled() else None
                if exc:
                    self.log(f"Warn: GatewayMQTT: MQTT task died with: {exc}")
                self.log("Info: GatewayMQTT: Restarting MQTT listener task")
                self._mqtt_task = asyncio.ensure_future(self._mqtt_loop())

            if self._mqtt_connected:
                await self._publish_display_binding()

            if self.gateway_display_only:
                # The JSON display topic is separate from the executable schedule. Never
                # refresh schedules, release read-only, reset inverters or control EVs here.
                if self._mqtt_connected:
                    if self.gateway_display_enabled and self._last_status is not None:
                        await self._publish_predbat_data()
                await self._check_token_refresh()
                self._update_display_health()
                return True

            # Publish any queued plan from on_plan_executed hook
            if self._pending_plan:
                plan_entries, tz = self._pending_plan
                self._pending_plan = None
                await self.publish_plan(plan_entries, tz)

            self._write_ev_charge_rate()

            # EVC minute-level control: refresh windows from HA plan, then start/stop if needed
            if self.gateway_evc_control and self._auto_configured:
                self._refresh_ev_windows()
                await self._apply_ev_charging_state()

            # Tell the gateway the current read-only state (once on startup, then on every change)
            await self._check_read_only_state()

            # Send inverter_reset for any inverter not yet reset when not in read-only mode
            await self._check_inverter_resets()

            # Tell the gateway each inverter's charge/discharge rate cap (once, then on change)
            await self._check_rate_caps()

            # Tell the gateway which inverters PredBat drives (on connect, change, and periodically)
            await self._check_commanded_serials()

            # Publish predbat data (price, timeline) to device display
            if self._mqtt_connected and self._auto_configured:
                await self._publish_predbat_data()

            # Token refresh check
            await self._check_token_refresh()

            # Re-publish the plan periodically so its embedded timestamp stays fresh
            await self._republish_plan_if_stale()

            # Housekeeping is deliberately not a success: only telemetry from the hub records one
            # (_process_telemetry), so a hub that has sent nothing for an hour reads as unhealthy
            # in the components check even while its LWT says it is offline

        except Exception as e:
            self.log(f"Warn: GatewayMQTT: housekeeping error: {e}")

        return True

    async def _mqtt_loop(self):
        """Continuous MQTT listener with automatic reconnection.

        Connects to the broker with TLS, subscribes to status and online
        topics, and dispatches incoming messages. Reconnects on failure
        with exponential backoff.
        """
        backoff = 5
        max_backoff = 60

        while not self.api_stop:
            using_locally_expired_token = False
            try:
                if self._mqtt_token_is_expired():
                    self.log("Info: GatewayMQTT: Refreshing expired MQTT token before connecting")
                    await self._do_token_refresh(reason="mqtt_token_expired")
                    using_locally_expired_token = self._mqtt_token_is_expired()
                    if using_locally_expired_token:
                        self.log("Warn: GatewayMQTT: Token still appears expired after refresh; trying the broker")
                    if self.api_stop:
                        break

                tls_context = ssl.create_default_context()

                client_id = f"predbat-{self.gateway_device_id}-{uuid.uuid4().hex[:8]}"

                async with self.mqtt_client(
                    hostname=self.mqtt_host,
                    port=self.mqtt_port,
                    username=self.gateway_device_id,
                    password=self.mqtt_token,
                    tls_context=tls_context,
                    identifier=client_id,
                    keepalive=60,
                ) as client:
                    self._mqtt_client = client
                    self._mqtt_connected = True
                    self._first_connection_attempted = True
                    backoff = 5  # Reset backoff on successful connection
                    self.log(f"Info: GatewayMQTT: Connected to {self.mqtt_host}:{self.mqtt_port}")
                    await self._publish_display_binding(force=True)

                    # Subscribe before status so the retained topology can inform the first
                    # binding. A topology message never refreshes telemetry or sends a command.
                    # Keep the verified serials across reconnects on this Hub. They
                    # are cleared on initialize and replaced by each new fragment.
                    if not self.gateway_display_only:
                        reason = await self._subscribe_optional(client, self.topic_topology, qos=1)
                        if reason is not None and not self._topology_subscribe_warned:
                            self._topology_subscribe_warned = True
                            self.log(f"Warn: GatewayMQTT: optional topology subscription unavailable: {reason}")
                    # Subscribe to status and LWT topics
                    await client.subscribe(self.topic_status, qos=1)
                    await client.subscribe(self.topic_online, qos=1)
                    self.log(f"Info: GatewayMQTT: Subscribed to {self.topic_status} and {self.topic_online}")

                    # Command acks are optional: without them control writes behave as before
                    with self._command_lock:
                        self._pending_commands = {}
                        self._acks_seen = False
                    self._ack_subscribed = await self._subscribe_acks(client)

                    async for message in client.messages:
                        if self.api_stop:
                            break
                        await self._handle_message(message)

            except asyncio.CancelledError:
                self.log("Info: GatewayMQTT: MQTT loop cancelled")
                break
            except Exception as e:
                self._error_count += 1
                self.log(f"Warn: GatewayMQTT: MQTT connection error: {e}")
                self._mqtt_connected = False
                self._mqtt_client = None
                self._ack_subscribed = False
                self._first_connection_attempted = True

                if self.api_stop:
                    break

                # If the broker rejected our credentials (e.g. the MQTT JWT expired),
                # refresh the token before reconnecting — otherwise we would retry the
                # same rejected token forever and lose all gateway control.
                # A failed pre-connect refresh already tried this token. Back off before trying again.
                if not using_locally_expired_token:
                    await self._maybe_refresh_on_auth_error(e)

                self.log(f"Info: GatewayMQTT: Reconnecting in {backoff}s")
                await self.sleep(backoff)
                backoff = min(backoff * 2, max_backoff)

        self._mqtt_connected = False
        self._mqtt_client = None
        self._ack_subscribed = False

    @staticmethod
    async def _subscribe_optional(client, topic, qos):
        """Return a failure reason for a refused or missing SUBACK, otherwise None."""
        try:
            result = await client.subscribe(topic, qos=qos)
            code = result[0] if result else 0x80
            code = int(getattr(code, "value", code))
            return None if code < 0x80 else f"refused by broker, code {code}"
        except Exception as error:
            return str(error)

    async def _subscribe_acks(self, client):
        """Subscribe to the Hub's per-command acknowledgements if available."""
        reason = await self._subscribe_optional(client, self.topic_ack, qos=0)
        if reason is None:
            self.log(f"Info: GatewayMQTT: Subscribed to {self.topic_ack}")
            return True
        if not self._ack_subscribe_warned:
            self._ack_subscribe_warned = True
            self.log(f"Warn: GatewayMQTT: Cannot subscribe to command acks ({reason}) - control writes will be re-sent until telemetry confirms them")
        return False

    async def _handle_message(self, message):
        """Dispatch an incoming MQTT message to the appropriate handler.

        Args:
            message: An aiomqtt.Message with topic and payload.
        """
        topic = str(message.topic)

        try:
            if topic == self.topic_status:
                self._process_telemetry(message.payload, expected_device_id=self.gateway_device_id)
                await self._save_discovery()
            elif topic == self.topic_topology:
                self._update_topology(message.payload)
                await self._save_discovery()
            elif topic.startswith(getattr(self, "_ack_topic_prefix", "\0")):
                self._process_ack(message.payload)
            elif topic == self.topic_online:
                payload = message.payload.decode("utf-8", errors="replace").strip()
                was_online = self._gateway_online
                # The firmware publishes "online", and "offline" as its LWT. "1" was what this code expected; still accepted
                self._gateway_online = payload in ("online", "1")
                if self._gateway_online != was_online:
                    self.log(f"Info: GatewayMQTT: Gateway is {'online' if self._gateway_online else 'offline'}")
                    # A hub that has been away may be on new firmware or have lost its stored
                    # rate caps, so send them again. Done here, not only in _check_rate_caps():
                    # a reboot is quicker than the gap between two run() cycles.
                    self._rate_caps_sent.clear()
                    self._commanded_serials_sent = None
                    self.dashboard_item(
                        f"binary_sensor.{self.prefix}_gateway_online",
                        self._gateway_online,
                        attributes=GATEWAY_ATTRIBUTE_TABLE.get("gateway_online", {}),
                        app="gateway",
                    )
        except Exception as e:
            self._error_count += 1
            self.log(f"Warn: GatewayMQTT: Error handling message on {topic}: {e}")
            self.log(f"Warn: {traceback.format_exc()}")

    def _debug_dump(self, label, message=None, raw=None, message_type=None):
        """Log a protobuf message as readable text when debug logging is enabled.

        Pass an already-decoded `message`, or `raw` bytes plus a `message_type` to
        decode them. The raw length is logged as a size reference when provided.

        Args:
            label: Short description of what is being dumped (e.g. "RX telemetry").
            message: A decoded protobuf message to render as text (optional).
            raw: Optional raw bytes, whose length is logged for size reference.
            message_type: Protobuf class used to decode `raw` when `message` is None.
        """
        if not self._debug:
            return
        try:
            if message is None and raw is not None and message_type is not None:
                message = message_type()
                message.ParseFromString(raw)
            size = f" ({len(raw)} bytes)" if raw is not None else ""
            text = _pb_json_format.MessageToJson(message, always_print_fields_with_no_presence=True, preserving_proto_field_name=True)
            self.log(f"Debug: GatewayMQTT: {label}{size}:\n{text}")
        except Exception as e:
            self.log(f"Warn: GatewayMQTT: failed to dump {label}: {e}")

    def _process_telemetry(self, data, expected_device_id=None):
        """Decode telemetry protobuf and inject per-inverter entities.

        Args:
            data: Raw protobuf bytes from the /status topic.
            expected_device_id: Hub identity from the subscribed MQTT topic.
        """
        try:
            status = pb.GatewayStatus()
            status.ParseFromString(data)
        except Exception as e:
            self._error_count += 1
            self.log(f"Warn: GatewayMQTT: Failed to decode telemetry: {e}")
            return

        if expected_device_id is not None and status.device_id != expected_device_id and (status.device_id or (status.inverters and not self.gateway_display_only)):
            self.log("Warn: GatewayMQTT: ignored status with missing or mismatched Hub identity")
            return
        self._debug_dump("RX telemetry", status, raw=data)

        if self.gateway_display_only:
            # A desk display need not discover an inverter. Do not inject the hub's
            # inverter entities or register hardware against the selected provider.
            self._last_status = status
            self._last_telemetry_time = self.monotonic()
            self.update_success_timestamp()
            self.api_started = True
            return

        # EVC control reads the chargers from here: a status with no inverters still carries them,
        # and is returned from below before it can refresh _last_status. Once one has been seen, a status with
        # none says it has gone, so it is not commanded from the status before
        if status.ev_chargers or self._last_ev_status is not None:
            self._last_ev_status = status
            self._last_ev_status_time = self.monotonic()

        if len(status.inverters) == 0:
            if not (self.gateway_inverter_serial and self._discovery):
                return
            # With a serial list the discovered inverters are the site whatever the hub reports,
            # so a status naming none of them is every one of them unread, not nothing to do
            # (#5471). It is not fresh data though, so it does not count towards being alive.
        else:
            self._last_telemetry_time = self.monotonic()
            self.update_success_timestamp()
        self._last_status = status

        self._update_discovery(status)
        self._update_integrated_energy(status)
        self._inject_entities(status)

        if self._needs_reconfigure(status):
            self.automatic_config()
            if self._auto_configured:
                # The injection above ran before this status's inverters were bound, so one that
                # is only published once bound has no entities yet, and a PV-only one that is not
                # being read went out with its frozen powers. Publish those before the API is
                # declared started below.
                for inv in status.inverters:
                    if (not inv.primary or inv.serial in self._pv_only_serials) and self._is_published(inv):
                        self._publish_inverter(inv)
                # The integration above ran on the slots as they were before this status changed them
                self._update_integrated_energy(status, rebase=True)
                self._inject_unreported_inverters(status)
                self._inject_shared_site_metering(status)
        self._check_configured_inverters(status)

        # Declare the API started only once auto-config has wired up the inverter args.
        # ComponentManager.start() polls api_started from the main thread while this
        # handler runs in the component's own thread, so setting it any earlier releases
        # PredBat startup with num_inverters / soc_percent unset. When auto-config cannot
        # complete (e.g. a serial filter matching nothing) the run() startup path still
        # releases the component after its timeout.
        if self._auto_configured and not self.api_started:
            self.api_started = True
            self.log("Info: GatewayMQTT: First telemetry received and auto-config complete, API started")

    def _is_bound_target(self, inv):
        """Whether automatic_config bound PredBat's args to this inverter's suffix.

        ``_suffix_to_serial`` is populated by ``automatic_config`` with exactly the
        control-target suffixes, so it is the authoritative record of which entities
        PredBat reads. Empty before the first auto-config, in which case no unit is
        bound yet and the primary-only path applies.

        Args:
            inv: A ``predbat_InverterEntry`` from the gateway status.

        Returns:
            bool: True if this unit's entities are read by PredBat.
        """
        return _serial_suffix(inv.serial) in self._suffix_to_serial

    def _inject_entities(self, status):
        """Inject inverter entities into PredBat state cache.

        Maps GatewayStatus fields to PredBat entity format using HA-style
        entity naming: {type}.{prefix}_gateway_{suffix}_{attribute}
        """
        device_id = status.device_id
        firmware = status.firmware
        self._prune_staged()

        # Read-only as the gateway actually enforces it. Absent on firmware predating
        # the field, which is UNKNOWN and not False — publishing False there would claim
        # the gateway is controllable when nothing has reported either way.
        read_only = status.read_only if status.HasField("read_only") else None

        self.dashboard_item(
            f"binary_sensor.{self.prefix}_gateway_online",
            True,
            attributes={**GATEWAY_ATTRIBUTE_TABLE.get("gateway_online", {}), "device_id": device_id, "firmware": firmware, "read_only": read_only},
            app="gateway",
        )

        if read_only is not None:
            self.dashboard_item(
                f"binary_sensor.{self.prefix}_gateway_read_only",
                read_only,
                attributes=GATEWAY_ATTRIBUTE_TABLE.get("gateway_read_only", {}),
                app="gateway",
            )
            self._check_read_only_mismatch(read_only)

        # Inverter time from gateway timestamp — write it under the suffix PredBat
        # actually reads (the control target), not the primary's, or the bound
        # inverter_time arg is never updated and silently freezes.
        if status.timestamp > 0 and len(status.inverters) > 0:
            ts_inv = next((inv for inv in status.inverters if self._is_bound_target(inv)), None)
            if ts_inv is None:
                ts_inv = next((inv for inv in status.inverters if inv.primary), status.inverters[0])
            ts_suffix = _serial_suffix(ts_inv.serial)
            dt = datetime.datetime.fromtimestamp(status.timestamp, tz=self.local_tz)
            self.dashboard_item(
                f"sensor.{self.prefix}_gateway_{ts_suffix}_inverter_time",
                dt.strftime("%Y-%m-%dT%H:%M:%S%z"),
                attributes=GATEWAY_ATTRIBUTE_TABLE.get("inverter_time", {}),
                app="gateway",
            )

        for inv in status.inverters:
            if self._is_published(inv):
                self._publish_inverter(inv)

        self._inject_unreported_inverters(status)
        self._inject_shared_site_metering(status)

        # EV charger entities (device-level, present only when a charge point is connected)
        self._inject_ev_entities(status)

        # EMS aggregate entities (when a GIVENERGY_EMS unit is present). The EMS is not
        # guaranteed to be status.inverters[0] — discovery order is unstable (see the
        # 2026-06-04 incident note in automatic_config) — so locate it by type, mirroring
        # the config path which binds inverters = ems_units[:1].
        inv0 = next((inv for inv in status.inverters if inv.type == pb.INVERTER_TYPE_GIVENERGY_EMS), None)
        if inv0 is not None and inv0.ems.num_inverters > 0:
            pfx = f"{self.prefix}_gateway"
            self.dashboard_item(f"sensor.{pfx}_ems_total_soc", inv0.ems.total_soc, attributes=GATEWAY_ATTRIBUTE_TABLE.get("ems_total_soc", {}), app="gateway")
            self.dashboard_item(f"sensor.{pfx}_ems_total_charge", inv0.ems.total_charge_w, attributes=GATEWAY_ATTRIBUTE_TABLE.get("ems_total_charge", {}), app="gateway")
            self.dashboard_item(f"sensor.{pfx}_ems_total_discharge", inv0.ems.total_discharge_w, attributes=GATEWAY_ATTRIBUTE_TABLE.get("ems_total_discharge", {}), app="gateway")
            self.dashboard_item(f"sensor.{pfx}_ems_total_grid", inv0.ems.total_grid_w, attributes=GATEWAY_ATTRIBUTE_TABLE.get("ems_total_grid", {}), app="gateway")
            self.dashboard_item(f"sensor.{pfx}_ems_total_pv", inv0.ems.total_pv_w, attributes=GATEWAY_ATTRIBUTE_TABLE.get("ems_total_pv", {}), app="gateway")
            self.dashboard_item(f"sensor.{pfx}_ems_total_load", inv0.ems.total_load_w, attributes=GATEWAY_ATTRIBUTE_TABLE.get("ems_total_load", {}), app="gateway")

            for idx, sub in enumerate(inv0.ems.sub_inverters):
                sp = f"sensor.{pfx}_sub{idx}"
                self.dashboard_item(f"{sp}_soc", sub.soc, attributes=GATEWAY_ATTRIBUTE_TABLE.get("soc", {}), app="gateway")
                self.dashboard_item(f"{sp}_battery_power", -sub.battery_w, attributes=GATEWAY_ATTRIBUTE_TABLE.get("battery_power", {}), app="gateway")
                self.dashboard_item(f"{sp}_pv_power", sub.pv_w, attributes=GATEWAY_ATTRIBUTE_TABLE.get("pv_power", {}), app="gateway")
                self.dashboard_item(f"{sp}_grid_power", sub.grid_w, attributes=GATEWAY_ATTRIBUTE_TABLE.get("grid_power", {}), app="gateway")
                self.dashboard_item(f"{sp}_temp", sub.temp_c, attributes=GATEWAY_ATTRIBUTE_TABLE.get("temp", {}), app="gateway")

    def _is_published(self, inv):
        """Whether this unit's entities are published.

        Primary (battery-bearing) units are, plus whichever unit automatic_config bound
        PredBat's args to and any PV-only inverter it configured. On a multi-AIO site the
        control target is the Gateway/EMS, which firmware never flags primary — skipping it
        left every bound arg unwritten and frozen at its last value. Other non-primary units
        stay skipped: they report overlapping power readings that would double up on the
        dashboard.

        Args:
            inv: A ``predbat_InverterEntry`` from the gateway status.

        Returns:
            bool: True if the unit's entities are published.
        """
        return inv.primary or self._is_bound_target(inv) or inv.serial in self._pv_only_serials or inv.serial == self._retired_aio

    def _publish_inverter(self, inv):
        """Publish one unit's entities from its status entry.

        An inverter the hub is not reading keeps the values it last reported, like one behind
        a cloud API that has gone offline: publishing the empty message would read as a flat
        battery. Only its power readings go to zero (see ``_inject_unread_inverter``). One with
        no entities yet still gets its defaults (#5471).

        Args:
            inv: A ``predbat_InverterEntry`` from the gateway status.
        """
        suffix = _serial_suffix(inv.serial)
        if inv.serial + ":single" in self._configured_inverter_serials and self._aio_unread(inv):
            self._inject_unread_inverter(suffix)
            return
        if inv.serial in self._pv_only_serials and not inv.connected and self._has_telemetry(inv):
            # The hub repeats a disconnected unit's last readings. For a PV-only inverter, one
            # that dropped out mid-afternoon would go on adding generation that is not happening:
            # its entities are published as last read, with its powers zeroed.
            self._inject_inverter_entities(inv, suffix, site_energy=self._integrated_site_energy(inv))
            self._inject_unread_inverter(suffix)
            return
        if not self._has_telemetry(inv):
            if self.get_state_wrapper(f"sensor.{self.prefix}_gateway_{suffix}_soc") is not None:
                self._inject_unread_inverter(suffix)
                return
            record = self._discovery.get(inv.serial.upper())
            if record is not None:
                # Its battery size is known from when it was last read
                inv = self._stored_unit(record)
        self._inject_inverter_entities(inv, suffix, site_energy=self._integrated_site_energy(inv))

    def _inject_unread_inverter(self, suffix):
        """Zero the power readings of an inverter the hub is not reading.

        Its state of charge, battery size and settings are left as last reported, but a
        power is a rate: left alone, an inverter that dropped out while discharging at 3kW
        would be read as discharging at 3kW for as long as it is away.

        Args:
            suffix: The inverter's entity suffix.
        """
        pfx = f"{self.prefix}_gateway_{suffix}"
        for name in ("battery_power", "pv_power", "grid_power", "load_power", "inverter_power"):
            self.dashboard_item(f"sensor.{pfx}_{name}", 0, attributes=GATEWAY_ATTRIBUTE_TABLE.get(name, {}), app="gateway")

    def _inject_shared_site_metering(self, status):
        """Keep the site's grid and load readings going when the inverter that carries them is not being read.

        On one shared CT clamp (gateway_shared_ct) Predbat reads grid and load power, and
        today's import, export and load, from the first inverter's entities only. Every
        inverter on the clamp reports the same readings, so while the first is not being read
        its entities are filled from the next one that is. With gateway_integrate_power the
        day's figures are the integrated ones, which are published as they stand.

        Args:
            status: A decoded GatewayStatus protobuf message.
        """
        slots = self._inverter_slot_serials
        if not self.gateway_shared_ct or len(slots) < 2:
            return
        by_serial = {inv.serial: inv for inv in status.inverters}
        first = by_serial.get(slots[0])
        if first is not None and self._has_telemetry(first):
            return
        pfx = f"{self.prefix}_gateway_{_serial_suffix(slots[0])}"
        donor = next((by_serial[serial] for serial in slots[1:] if serial in by_serial and self._has_telemetry(by_serial[serial])), None)
        if donor is not None:
            self.dashboard_item(f"sensor.{pfx}_grid_power", donor.grid.power_w, attributes=GATEWAY_ATTRIBUTE_TABLE.get("grid_power", {}), app="gateway")
            self.dashboard_item(f"sensor.{pfx}_load_power", donor.load.power_w, attributes=GATEWAY_ATTRIBUTE_TABLE.get("load_power", {}), app="gateway")
        state = self._integrated_energy
        if state is not None:
            today = {"import": state["import_wh"], "export": state["export_wh"], "load": state["load_published_wh"]}
        elif donor is not None and donor.energy.ByteSize() > 0:
            today = {"import": donor.energy.grid_import_today_wh, "export": donor.energy.grid_export_today_wh, "load": donor.energy.consumption_today_wh}
        else:
            return
        for name, wh in today.items():
            self.dashboard_item(f"sensor.{pfx}_{name}_today", round(wh / 1000.0, 2), attributes=GATEWAY_ATTRIBUTE_TABLE.get(f"{name}_today", {}), app="gateway")

    def _update_integrated_energy(self, status, rebase=False):
        """Integrate grid and battery power into today's import, export and load (gateway_integrate_power).

        Some inverters do not keep usable grid energy counters. GivEnergy AC inverters sharing one
        grid CT clamp are one case: the hub's import/export "today" figures for them run at many times
        the real rate and its load, which is derived from them, is wrong with them. The power readings
        are sound, so with the option on the day's figures are built from those instead, once per
        telemetry message:

        - the site's grid power is split by sign, positive to export and negative to import, and each
          side is integrated. It is the first inverter's reading on a shared clamp (gateway_shared_ct,
          where they all read the same one), otherwise the sum of every inverter's;
        - each inverter's battery power is split into charge and discharge the same way and summed, so
          one battery charging from the other counts on both sides;
        - PV is the rise in each inverter's pv_today counter, which is sound, summed;
        - load = pv + import - export + battery discharge - battery charge.

        Each interval uses the mean of the readings at its two ends. The figures return to zero at
        local midnight. They are kept in memory only, so they also restart from zero when Predbat
        restarts, which Predbat reads the same way as the midnight reset.

        Args:
            status: A decoded GatewayStatus protobuf message.
            rebase: True when auto-config has just run on a status that was already integrated.
                Nothing is added: its readings become the baseline for the inverters now in the
                slots, so one that has just joined is counted from this status and not the next.
        """
        if not self.gateway_integrate_power:
            return
        serials = self._inverter_slot_serials
        if not serials:
            self._integrated_energy = None
            return
        by_serial = {inv.serial: inv for inv in status.inverters}
        inverters = [by_serial[serial] for serial in serials if serial in by_serial]
        now = status.timestamp if status.timestamp > 0 else int(self.wall_time())
        local_now = datetime.datetime.fromtimestamp(now, tz=self.local_tz)
        day = local_now.date()
        zeroed = {"import_wh": 0.0, "export_wh": 0.0, "charge_wh": 0.0, "discharge_wh": 0.0, "load_wh": 0.0, "load_published_wh": 0.0}
        if len(inverters) != len(serials) or not all(inv.connected for inv in inverters):
            # A missing or disconnected unit reports no power or a stale one. Drop the baseline too,
            # so the next good status starts a new interval rather than filling in the time away
            state = self._integrated_energy
            if state is not None:
                state["time"] = None
                if day != state["day"]:
                    # Midnight still ends the day: an inverter kept configured while the hub cannot
                    # read it can be away for days, and yesterday's figures are not today's
                    state.update(zeroed)
                    state["day"] = day
            return

        grid_w = inverters[0].grid.power_w if self.gateway_shared_ct else sum(inv.grid.power_w for inv in inverters)
        power = {
            "import": max(-grid_w, 0),
            "export": max(grid_w, 0),
            # The hub reports battery power as positive = charging
            "charge": sum(max(inv.battery.power_w, 0) for inv in inverters),
            "discharge": sum(max(-inv.battery.power_w, 0) for inv in inverters),
        }
        # By serial and not by slot: auto-config can re-run and change the slots, and a counter
        # must go on being compared with its own last value
        pv_wh = {inv.serial: inv.energy.pv_today_wh for inv in inverters}
        # A PV-only inverter's generation is part of the load too. It has no slot, so it is not
        # needed for the site to be complete: one that is away simply adds nothing meanwhile.
        pv_wh.update({serial: by_serial[serial].energy.pv_today_wh for serial in self._pv_only_counters if serial in by_serial and by_serial[serial].energy.ByteSize() > 0})

        state = self._integrated_energy
        if state is None:
            state = {"day": day, "time": None, **zeroed}
            self._integrated_energy = state
        previous = state["time"]
        if previous is not None and now <= previous and not rebase:
            # The same status again (a re-inject), or the hub's clock stepping back
            return

        # The share of this interval that belongs to today: all of it, unless it began before midnight
        today_share = 1.0
        if day != state["day"]:
            state.update(zeroed)
            state["day"] = day
            if previous is not None:
                midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
                today_share = min(max((now - midnight) / (now - previous), 0.0), 1.0)

        if previous is None:
            state["pv"] = {serial: {"base": wh, "high": None, "high_time": 0} for serial, wh in pv_wh.items()}
        elif rebase:
            for serial, wh in pv_wh.items():
                state["pv"].setdefault(serial, {"base": wh, "high": None, "high_time": 0})
        else:
            elapsed = now - previous
            hours = elapsed / 3600.0
            # Per inverter, so one counter dropping a sample does not hide the others' generation
            pv_rise_limit_wh = GATEWAY_INTEGRATE_MAX_PV_W * hours + GATEWAY_INTEGRATE_PV_STEP_WH
            pv_rise_wh = 0.0
            for serial, wh in pv_wh.items():
                if serial in state["pv"]:
                    pv_rise_wh += self._pv_counter_rise(state["pv"][serial], wh, now, pv_rise_limit_wh)
                else:
                    # First seen since the integration began: counted from here on
                    state["pv"][serial] = {"base": wh, "high": None, "high_time": 0}
            if elapsed <= GATEWAY_INTEGRATE_MAX_GAP_SECONDS:
                energy = {name: (state["power"][name] + power[name]) / 2.0 * hours * today_share for name in power}
                for name in energy:
                    state[name + "_wh"] += energy[name]
                state["load_wh"] += pv_rise_wh * today_share + energy["import"] - energy["export"] + energy["discharge"] - energy["charge"]
                # Grid and battery are read moments apart, so the sum can dip; a counter that goes
                # backwards would read as a reset
                state["load_published_wh"] = max(state["load_published_wh"], state["load_wh"])
        state["time"] = now
        state["power"] = power

    @staticmethod
    def _pv_counter_rise(track, wh, now, limit_wh):
        """The generation one pv_today counter shows since its last sample, in Wh.

        track holds the counter's last value ("base") and, after a drop, the value it dropped from
        ("high") and when. A counter that drops and comes back to where it was has only dropped a
        sample, so nothing is counted until it passes "high" again. One that drops and stays down has
        reset for the day, so it counts from its new start straight away; "high" is forgotten once a
        return would no longer be a dropped sample. A rise above limit_wh is never generation.
        """
        if wh < track["base"]:
            if track["high"] is None:
                track["high"] = track["base"]
                track["high_time"] = now
            track["base"] = wh
            return 0
        base = track["base"]
        if track["high"] is not None:
            if now - track["high_time"] > GATEWAY_INTEGRATE_MAX_GAP_SECONDS:
                track["high"] = None
            elif wh >= track["high"]:
                base = track["high"]
                track["high"] = None
        track["base"] = wh
        rise = wh - base
        return rise if rise <= limit_wh else 0

    def _integrated_site_energy(self, inv):
        """Today's integrated import, export and load in Wh for the inverter that carries the site
        figures, the first one - or None for any other inverter, or while gateway_integrate_power is
        not integrating (see _update_integrated_energy())."""
        state = self._integrated_energy
        if state is None or not self._inverter_slot_serials or inv.serial != self._inverter_slot_serials[0]:
            return None
        return {"import_wh": state["import_wh"], "export_wh": state["export_wh"], "load_wh": state["load_published_wh"]}

    def _last_rating(self, suffix, name, value):
        """A rating as the hub reports it, or the last real value it reported when it leaves it out.

        Args:
            suffix: The inverter's entity suffix.
            name: Which rating.
            value: The value in this status; zero is the hub's "not reported".

        Returns:
            The value, the last non-zero one for this inverter, or None if there has never been one.
        """
        key = (suffix, name)
        if value:
            if self._last_ratings.get(key) != value:
                self._last_ratings = {**self._last_ratings, key: value}
            return value
        return self._last_ratings.get(key)

    def _inject_inverter_entities(self, inv, suffix, site_energy=None):
        """Inject entities for a single inverter using HA-style naming.

        Entity naming pattern: {type}.{prefix}_gateway_{suffix}_{attribute}

        site_energy, when given, replaces the hub's import/export/load today counters for this
        inverter (see _integrated_site_energy()).
        """
        pfx = f"{self.prefix}_gateway_{suffix}"

        bat = inv.battery
        self.dashboard_item(f"sensor.{pfx}_soc", bat.soc_percent, attributes=GATEWAY_ATTRIBUTE_TABLE.get("soc", {}), app="gateway")
        # Negate battery_power: firmware uses +ve=charging, PredBat uses +ve=discharging
        self.dashboard_item(f"sensor.{pfx}_battery_power", -bat.power_w, attributes=GATEWAY_ATTRIBUTE_TABLE.get("battery_power", {}), app="gateway")
        self.dashboard_item(f"sensor.{pfx}_battery_voltage", bat.voltage_v, attributes=GATEWAY_ATTRIBUTE_TABLE.get("battery_voltage", {}), app="gateway")
        self.dashboard_item(f"sensor.{pfx}_battery_current", bat.current_a, attributes=GATEWAY_ATTRIBUTE_TABLE.get("battery_current", {}), app="gateway")
        self.dashboard_item(f"sensor.{pfx}_battery_temperature", bat.temperature_c, attributes=GATEWAY_ATTRIBUTE_TABLE.get("battery_temperature", {}), app="gateway")
        # A size the hub leaves out keeps the last one known, as the ratings below do
        capacity_wh = bat.capacity_wh or self._discovery.get(inv.serial.upper(), {}).get("capacity_wh")
        if capacity_wh:
            self.dashboard_item(f"sensor.{pfx}_battery_capacity", round(capacity_wh / 1000.0, 2), attributes=GATEWAY_ATTRIBUTE_TABLE.get("battery_capacity", {}), app="gateway")
        if bat.soh_percent:
            self.dashboard_item(f"sensor.{pfx}_battery_soh", bat.soh_percent, attributes=GATEWAY_ATTRIBUTE_TABLE.get("battery_soh", {}), app="gateway")
        # A rating the hub leaves out keeps the last real value it reported. A status with the
        # ratings unpopulated (seen for a few minutes after a hub restart) otherwise turned a 3kW
        # inverter into a 6kW one with no export limit, and those rates were written to it (#5478).
        record = self._discovery.get(inv.serial.upper(), {})
        battery_rate_max = self._last_rating(suffix, "battery_rate_max", bat.rate_max_w) or record.get("rate_max_w")
        # With no rating ever reported the plan still needs a figure, but it is only an assumption:
        # rate writes for the inverter are held until the real one arrives (see _rate_write_held)
        assumed = not battery_rate_max and inv.type not in GATEWAY_COORDINATOR_TYPES
        if assumed != (suffix in self._assumed_ratings):
            self._assumed_ratings = self._assumed_ratings | {suffix} if assumed else self._assumed_ratings - {suffix}
        battery_rate_max = battery_rate_max or 6000
        self.dashboard_item(f"sensor.{pfx}_battery_rate_max", battery_rate_max, attributes=GATEWAY_ATTRIBUTE_TABLE.get("battery_rate_max", {}), app="gateway")

        self.dashboard_item(f"sensor.{pfx}_pv_power", inv.pv.power_w, attributes=GATEWAY_ATTRIBUTE_TABLE.get("pv_power", {}), app="gateway")

        grid = inv.grid
        self.dashboard_item(f"sensor.{pfx}_grid_power", grid.power_w, attributes=GATEWAY_ATTRIBUTE_TABLE.get("grid_power", {}), app="gateway")
        if grid.voltage_v:
            self.dashboard_item(f"sensor.{pfx}_grid_voltage", grid.voltage_v, attributes=GATEWAY_ATTRIBUTE_TABLE.get("grid_voltage", {}), app="gateway")
        if grid.frequency_hz:
            self.dashboard_item(f"sensor.{pfx}_grid_frequency", grid.frequency_hz, attributes=GATEWAY_ATTRIBUTE_TABLE.get("grid_frequency", {}), app="gateway")

        self.dashboard_item(f"sensor.{pfx}_load_power", inv.load.power_w, attributes=GATEWAY_ATTRIBUTE_TABLE.get("load_power", {}), app="gateway")

        self.dashboard_item(f"sensor.{pfx}_inverter_power", inv.inverter.active_power_w, attributes=GATEWAY_ATTRIBUTE_TABLE.get("inverter_power", {}), app="gateway")
        if inv.inverter.temperature_c:
            self.dashboard_item(f"sensor.{pfx}_inverter_temperature", inv.inverter.temperature_c, attributes=GATEWAY_ATTRIBUTE_TABLE.get("inverter_temperature", {}), app="gateway")
        inverter_rate_max = self._last_rating(suffix, "inverter_rate_max", inv.inverter.rate_max_w) or record.get("inverter_rate_max_w") or battery_rate_max
        if inverter_rate_max:
            self.dashboard_item(f"sensor.{pfx}_inverter_rate_max", inverter_rate_max, attributes=GATEWAY_ATTRIBUTE_TABLE.get("inverter_rate_max", {}), app="gateway")

        control = inv.control
        # A window waiting for the schedule write shows its staged values, not telemetry
        for side, enabled in (("charge", control.charge_enabled), ("discharge", control.discharge_enabled)):
            staged = self._staged_entry(suffix, side)
            if staged is not None and staged["enable"] is not None:
                enabled = staged["enable"]
            self.dashboard_item(f"switch.{pfx}_{side}_enabled", "on" if enabled else "off", attributes=GATEWAY_ATTRIBUTE_TABLE.get(f"{side}_enabled", {}), app="gateway")
        # Proto sentinel: 0=undefined→publish 99999 (unlimited), 1=zero limit→publish 0, otherwise use value as-is.
        # Undefined only means unlimited for an inverter that has never reported a limit.
        _raw_export_limit = self._last_rating(suffix, "export_limit", control.export_limit_w) or record.get("export_limit_w") or 0
        export_limit_publish = 99999 if _raw_export_limit == 0 else (0 if _raw_export_limit == 1 else _raw_export_limit)
        self.dashboard_item(f"sensor.{pfx}_export_limit_w", export_limit_publish, attributes=GATEWAY_ATTRIBUTE_TABLE.get("export_limit_w", {}), app="gateway")
        # The hub reports the rate the inverter holds, so a GivEnergy one reads back short of the rate written
        # (#5324). Marked per inverter, on a copy of the table entry: GWMQTT is one type for every brand
        charge_rate_attributes = dict(GATEWAY_ATTRIBUTE_TABLE.get("charge_rate", {}))
        discharge_rate_attributes = dict(GATEWAY_ATTRIBUTE_TABLE.get("discharge_rate", {}))
        if inv.type in GIVENERGY_INVERTER_TYPES:
            charge_rate_attributes["step_percent_of_capacity"] = GIVENERGY_RATE_STEP_PERCENT_OF_CAPACITY
            discharge_rate_attributes["step_percent_of_capacity"] = GIVENERGY_RATE_STEP_PERCENT_OF_CAPACITY
            # A 3-phase unit ("Hybrid 3ph", "AC 3ph") has no Battery Pause, so the hub carries a zero charge
            # rate as the percentage charge limit, which only limits charging from the grid. Marked so that
            # PredBat does not plan a Freeze Export it cannot carry out (#5082)
            if GIVENERGY_3PH_MODEL_TOKEN in (inv.model or "").lower():
                charge_rate_attributes["grid_charge_only"] = True
        self.dashboard_item(f"number.{pfx}_charge_rate", control.charge_rate_w, attributes=charge_rate_attributes, app="gateway")
        self.dashboard_item(f"number.{pfx}_discharge_rate", control.discharge_rate_w, attributes=discharge_rate_attributes, app="gateway")
        # The reserve ceiling is per-inverter, so it overrides the table's 100: GivEnergy
        # firmware refuses a reserve of 100 and the gateway reports 98 for it (gateway
        # issue #346). adjust_reserve() honours this entity's "max" through
        # reserve_device_bounds(), so publishing it is what stops PredBat asking a full
        # battery to hold at a value the inverter will not take and reading the unchanged
        # register back as a failed write. 0 is firmware predating the field: assume 100.
        reserve_attributes = dict(GATEWAY_ATTRIBUTE_TABLE.get("reserve_soc", {}))
        reserve_soc_max = getattr(control, "reserve_soc_max", 0)
        reserve_attributes["max"] = reserve_soc_max if 1 <= reserve_soc_max <= 100 else 100
        # A reserve the hub leaves out keeps the last real one, like the ratings above: read as 0% it
        # is rewritten by Predbat for nothing (#5478). A 0% that Predbat wrote is real (see number_event).
        reserve_soc = self._last_rating(suffix, "reserve", control.reserve_soc) or 0
        self.dashboard_item(f"number.{pfx}_reserve_soc", reserve_soc, attributes=reserve_attributes, app="gateway")
        self.dashboard_item(f"number.{pfx}_target_soc", control.target_soc, attributes=GATEWAY_ATTRIBUTE_TABLE.get("target_soc", {}), app="gateway")
        # Schedule times (convert HHMM uint32 → HH:MM:SS string)
        # Always set with defaults so PredBat doesn't crash on missing charge_start_time
        sched = inv.schedule if inv.schedule.ByteSize() > 0 else None
        for field, name in [
            ("charge_start", "charge_slot1_start"),
            ("charge_end", "charge_slot1_end"),
            ("discharge_start", "discharge_slot1_start"),
            ("discharge_end", "discharge_slot1_end"),
        ]:
            hhmm = getattr(sched, field, 0) if sched else 0
            side, endpoint = field.split("_")
            staged = self._staged_entry(suffix, side)
            if staged is not None and staged[endpoint] is not None:
                hhmm = staged[endpoint]
            self.dashboard_item(f"select.{pfx}_{name}", self._hhmm_to_time_str(hhmm), attributes=self._slot_attributes(name, inv.type), app="gateway")
        # Pressed (turned on) by Predbat once it has written the slot selects: sends what is staged
        self.dashboard_item(f"switch.{pfx}_schedule_write", "off", attributes=GATEWAY_ATTRIBUTE_TABLE.get("schedule_write", {}), app="gateway")

        # Inverter time (from GatewayStatus timestamp for clock drift detection)
        if self._last_status and self._last_status.timestamp:
            dt = datetime.datetime.fromtimestamp(self._last_status.timestamp, tz=self.local_tz)
            self.dashboard_item(f"sensor.{pfx}_inverter_time", dt.strftime("%Y-%m-%dT%H:%M:%S%z"), attributes=GATEWAY_ATTRIBUTE_TABLE.get("inverter_time", {}), app="gateway")

        # Battery scaling (depth of discharge) — from firmware pct, apps.yaml override, or 1.0 default
        dod_pct = 0
        if inv.battery.ByteSize() > 0 and inv.battery.depth_of_discharge_pct > 0:
            dod_pct = inv.battery.depth_of_discharge_pct
        if dod_pct <= 0:
            dod_pct = int(self.args.get("gateway_battery_dod_pct", 100)) if isinstance(self.args, dict) else 100
        self.dashboard_item(f"sensor.{pfx}_battery_dod", round(dod_pct / 100.0, 3), attributes=GATEWAY_ATTRIBUTE_TABLE.get("battery_dod", {}), app="gateway")

        # Energy counters (Wh → kWh)
        # Always set with defaults so PredBat doesn't crash on missing load_today
        energy = inv.energy if inv.energy.ByteSize() > 0 else None
        import_today_wh = getattr(energy, "grid_import_today_wh", 0) if energy else 0
        export_today_wh = getattr(energy, "grid_export_today_wh", 0) if energy else 0
        load_today_wh = getattr(energy, "consumption_today_wh", 0) if energy else 0
        if site_energy is not None:
            import_today_wh = site_energy["import_wh"]
            export_today_wh = site_energy["export_wh"]
            load_today_wh = site_energy["load_wh"]
        self.dashboard_item(f"sensor.{pfx}_pv_today", round(getattr(energy, "pv_today_wh", 0) / 1000.0, 2) if energy else 0, attributes=GATEWAY_ATTRIBUTE_TABLE.get("pv_today", {}), app="gateway")
        self.dashboard_item(f"sensor.{pfx}_import_today", round(import_today_wh / 1000.0, 2), attributes=GATEWAY_ATTRIBUTE_TABLE.get("import_today", {}), app="gateway")
        self.dashboard_item(f"sensor.{pfx}_export_today", round(export_today_wh / 1000.0, 2), attributes=GATEWAY_ATTRIBUTE_TABLE.get("export_today", {}), app="gateway")
        self.dashboard_item(f"sensor.{pfx}_load_today", round(load_today_wh / 1000.0, 2), attributes=GATEWAY_ATTRIBUTE_TABLE.get("load_today", {}), app="gateway")
        if energy:
            self.dashboard_item(f"sensor.{pfx}_battery_charge_today", round(energy.battery_charge_today_wh / 1000.0, 2), attributes=GATEWAY_ATTRIBUTE_TABLE.get("battery_charge_today", {}), app="gateway")
            self.dashboard_item(f"sensor.{pfx}_battery_discharge_today", round(energy.battery_discharge_today_wh / 1000.0, 2), attributes=GATEWAY_ATTRIBUTE_TABLE.get("battery_discharge_today", {}), app="gateway")

    @staticmethod
    def _ev_suffix(ev, multi):
        """Build the entity suffix for an EV charger.

        Always identifies the charger by the last 6 chars of its OCPP charge point
        id, so a given charger keeps the same entity ids for its whole life.

        This used to return a bare "ev" whenever only one charger was present, and
        only disambiguate when several were. That made the suffix a function of how
        many chargers happened to be visible in a single status message, so entity
        ids moved under the user: a site with one charger produced
        ``sensor.predbat_gateway_ev_power``, but the moment a second charger
        appeared — or the same charger was briefly seen twice across a reconnect —
        everything silently renamed to ``sensor.predbat_gateway_ev_<id>_power``,
        orphaning the old entities and every dashboard and automation bound to
        them. Pinning to the charge point id removes that whole class of churn.

        Falls back to "ev" only when the charger reports no id at all (a charger
        that has not completed its BootNotification yet).

        The id is slugified first: an OCPP chargePointSerialNumber is an arbitrary
        vendor string and may contain spaces, dots, slashes, dashes or non-ASCII,
        none of which are legal in a Home Assistant entity id. Anything outside
        [a-z0-9_] is dropped, then the last 6 characters are taken — slugifying
        before truncating keeps the result stable and legal.

        Note: 6 characters is not collision-proof. Two chargers whose slugified ids
        share a tail (or differ only by case) map to one entity namespace and the
        later one wins. Identity stability was the priority here — anything
        collision-proof either depends on the other chargers present (which is the
        churn this fixes) or is an opaque digest.

        Args:
            ev: An EvCharger protobuf message.
            multi: Unused; retained for call-site compatibility. The suffix no
                longer depends on how many chargers are present.

        Returns:
            str: The entity suffix (e.g. "ev_b749", or "ev" when the id is unknown
                or slugifies to nothing).
        """
        charge_point_id = ev.charge_point_id or ""
        slug = "".join(c for c in charge_point_id.lower() if c.isascii() and (c.isalnum() or c == "_"))
        return f"ev_{slug[-6:]}" if slug else "ev"

    @staticmethod
    def _ev_charge_rate_kw(ev):
        """Return the max charge rate in kW from EV charger telemetry.

        Uses max_current_a * voltage_v, falling back to 230 V when voltage is not
        reported, and to 7.4 kW when current is also absent.
        """
        if ev.max_current_a > 0 and ev.voltage_v > 0:
            return round(ev.max_current_a * ev.voltage_v / 1000.0, 2)
        if ev.max_current_a > 0:
            return round(ev.max_current_a * 230 / 1000.0, 2)
        return 7.4

    def _ev_battery_size_kwh(self, ev):
        """The battery size of the car discovery gave a charger, or of car 0 when it has none, as car_charging_battery_size gives it; 100 when it does not."""
        told = self.discovery_charger_car(self._ev_device_id) if self._ev_device_id == self._ev_discovery_id(ev) else None
        car = (told[0] or 0) if told else 0
        if car:
            # Reading an entry that is not there logs a warning, and this is read on every status
            sizes = self.base.args.get("car_charging_battery_size")
            if not isinstance(sizes, list):
                car = 0  # one size for every car
            elif car >= len(sizes):
                return 100.0
        # A float default keeps a fractional size such as 10.5 kWh; an int default would truncate it to 10
        size = self.get_arg("car_charging_battery_size", 100.0, index=car)
        try:
            return float(size)
        except (ValueError, TypeError):
            return 100.0

    def _inject_ev_entities(self, status):
        """Inject EV charger entities from GatewayStatus.ev_chargers.

        EV chargers are device-level (not per-inverter). Entities are named
        {type}.{prefix}_gateway_{suffix}_{attribute}, where suffix is "ev" for the
        single-charger case. Fields documented as "0 = not reported" / "" are skipped
        so they surface as unavailable rather than a misleading zero.

        Args:
            status: A decoded GatewayStatus protobuf message.
        """
        chargers = list(status.ev_chargers)
        multi = len(chargers) > 1
        for ev in chargers:
            suffix = self._ev_suffix(ev, multi)
            pfx = f"{self.prefix}_gateway_{suffix}"

            self.dashboard_item(f"binary_sensor.{pfx}_online", ev.connected, attributes=GATEWAY_ATTRIBUTE_TABLE.get("ev_online", {}), app="gateway")
            ev_car_connected = ev.connected and ev.status in _EV_CAR_CONNECTED_STATUSES
            self.dashboard_item(f"binary_sensor.{pfx}_connected", ev_car_connected, attributes=GATEWAY_ATTRIBUTE_TABLE.get("ev_connected", {}), app="gateway")
            # Whether a car is plugged in, for car_charging_plugged. Unlike _connected it does not read "no" while the
            # charger itself is offline - that says nothing about the cable - so a charger dropping out is not an unplug
            self.dashboard_item(f"binary_sensor.{pfx}_plugged", ev_car_connected if ev.connected else "unavailable", attributes=GATEWAY_ATTRIBUTE_TABLE.get("ev_plugged", {}), app="gateway")
            # Live-session fields are only meaningful while the charger is connected.
            # The gateway now reports known-but-offline chargers instead of omitting
            # them, and older firmware can leave session_active/power/energy at their
            # last values. car_charging_now is wired to the charging sensor below and
            # PredBat holds the battery for the car whenever it is true, so an offline
            # charger with a stale session would hold it for a charger that is not
            # there. Force them to their idle values rather than trusting the payload.
            session_active = ev.connected and ev.session_active
            power_w = ev.power_w if ev.connected else 0
            session_energy_wh = ev.session_energy_wh if ev.connected else 0
            # Whether the car is actually drawing power, which is what car_charging_now needs. session_active
            # stays true in SuspendedEV (the car is full, or paused, and draws nothing), so it would hold the
            # battery for as long as a full car stayed connected. "Charging" is the OCPP status for energy
            # flowing; firmware that sends no status falls back to an active session with power.
            if ev.status:
                ev_charging = ev.connected and ev.status == "Charging"
            else:
                ev_charging = bool(session_active and power_w > 0)
            self.dashboard_item(f"binary_sensor.{pfx}_session_active", session_active, attributes=GATEWAY_ATTRIBUTE_TABLE.get("ev_session_active", {}), app="gateway")
            self.dashboard_item(f"binary_sensor.{pfx}_charging", ev_charging, attributes=GATEWAY_ATTRIBUTE_TABLE.get("ev_charging", {}), app="gateway")
            if ev.status:
                self.dashboard_item(f"sensor.{pfx}_status", ev.status, attributes=GATEWAY_ATTRIBUTE_TABLE.get("ev_status", {}), app="gateway")
            self.dashboard_item(f"sensor.{pfx}_power", power_w, attributes=GATEWAY_ATTRIBUTE_TABLE.get("ev_power", {}), app="gateway")
            # Unavailable while the charger is offline, not 0: car_charging_energy's history would read the drop to 0 and back as
            # a new session, and count the session's energy again - toward the manual car SoC as well as the load
            session_energy = round(session_energy_wh / 1000.0, 2) if ev.connected else "unavailable"
            self.dashboard_item(f"sensor.{pfx}_session_energy", session_energy, attributes=GATEWAY_ATTRIBUTE_TABLE.get("ev_session_energy", {}), app="gateway")
            if ev.current_limit_a:
                self.dashboard_item(f"sensor.{pfx}_current_limit", ev.current_limit_a, attributes=GATEWAY_ATTRIBUTE_TABLE.get("ev_current_limit", {}), app="gateway")
            if ev.soc_percent:
                ev_soc = ev.soc_percent
                if self._ev_last_soc.get(ev.charge_point_id) != ev_soc:
                    self._ev_last_soc = {**self._ev_last_soc, ev.charge_point_id: ev_soc}
            elif ev.charge_point_id in self._ev_last_soc:
                # A charger that has reported the car's SoC and stopped, between sessions or while offline: the last
                # report is a better guess than an estimate from the session energy, which starts from 0% every session
                ev_soc = self._ev_last_soc[ev.charge_point_id]
            else:
                # SoC not reported by this charger — estimate from session energy and configured battery size
                # so the sensor always exists and the optimizer sees progress rather than a stuck 0%.
                battery_size_kwh = self._ev_battery_size_kwh(ev)
                # session_energy_wh is forced to 0 above while disconnected, so an
                # offline charger estimates 0% rather than replaying the last session.
                ev_soc = round(min((session_energy_wh / 1000.0) / battery_size_kwh * 100.0, 100.0), 1)
            self.dashboard_item(f"sensor.{pfx}_soc", ev_soc, attributes=GATEWAY_ATTRIBUTE_TABLE.get("ev_soc", {}), app="gateway")
            if ev.max_current_a:
                self._ev_max_current[ev.charge_point_id or ""] = ev.max_current_a
                self.dashboard_item(f"sensor.{pfx}_max_current", ev.max_current_a, attributes=GATEWAY_ATTRIBUTE_TABLE.get("ev_max_current", {}), app="gateway")
            if ev.voltage_v:
                self.dashboard_item(f"sensor.{pfx}_voltage", ev.voltage_v, attributes=GATEWAY_ATTRIBUTE_TABLE.get("ev_voltage", {}), app="gateway")
            if ev.eco_mode:
                self.dashboard_item(f"sensor.{pfx}_eco_mode", ev.eco_mode, attributes=GATEWAY_ATTRIBUTE_TABLE.get("ev_eco_mode", {}), app="gateway")

            self.dashboard_item(f"sensor.{pfx}_charge_rate", self._ev_charge_rate_kw(ev), attributes=GATEWAY_ATTRIBUTE_TABLE.get("ev_charge_rate", {}), app="gateway")

    def _needs_reconfigure(self, status):
        """Whether automatic_config should (re-)run for this status.

        Runs on first telemetry, and again when an inverter auto-config could act on
        appears for the first time (see ``_usable_serials``) — e.g. a second AIO is
        discovered later, which (per GivTCP) moves the control point from the AIO to
        the Gateway, or an inverter the hub could not read at start-up starts reporting
        battery data (#5471). Removals are deliberately ignored so a transient
        drop-out does not thrash the config; a permanent removal is handled by the
        onboarding/restart path. (NOTE: re-running re-selects the control target and
        rewrites the inverter args; whether PredBat core re-reads ``num_inverters`` at
        runtime vs. needing a component restart is tracked separately.)
        """
        if not self._auto_configured or self._ev_register_failed:
            return True
        # A queued status for the previous Gateway can arrive after a rewire.
        if self._conflicted_gateway and self._confirmed_rewire(status):
            return True
        sized = sorted(inv.serial for inv in status.inverters if inv.serial in self._slots_without_capacity and inv.battery.capacity_wh > 0)
        if sized:
            self.log(f"Info: GatewayMQTT: inverter(s) {sized} now report a battery size — re-running auto-config")
            return True
        # A late fragment can rule out an already bound serial even without
        # a change to the published serial list or the number of dongles.
        if any(inv.serial in self._inverter_slot_serials and self._excluded_solar(inv) for inv in status.inverters):
            return True
        # A nominal capacity may have put the serial in discovery before a real battery reading arrives.
        if any(inv.serial in self._pv_only_serials and self._solar_has_battery(inv) for inv in status.inverters):
            return True
        new_serials = self._usable_serials(status) - self._configured_inverter_serials
        if new_serials:
            self.log(f"Info: GatewayMQTT: new inverter(s) discovered {sorted(new_serials)} — re-running auto-config")
            return True
        # Re-run when an EV charger appears that we have not configured yet, so a charge
        # point connecting after first telemetry triggers car registration.
        new_chargers = frozenset(ev.charge_point_id for ev in status.ev_chargers if ev.charge_point_id) - self._configured_ev_chargers
        if new_chargers:
            self.log(f"Info: GatewayMQTT: new EV charger(s) discovered {sorted(new_chargers)} — re-running auto-config")
            return True
        return False

    def _auto_pv_only(self, candidates, battery_units):
        """The PV-only inverters on a site with no serial list and no coordinator.

        One that is not already a battery inverter and has a discovery record which has never
        shown a battery: so an inverter whose readings have not arrived yet is not taken for
        one, and one that has ever reported a battery never is. The primary flag is not used:
        it differs between hub firmware versions.

        Args:
            candidates: The non-coordinator units in the status.
            battery_units: The battery inverters auto-config selected.

        Returns:
            list: The PV-only units.
        """
        chosen = set(inv.serial for inv in battery_units)
        pv_only = []
        for inv in candidates:
            record = self._discovery.get(inv.serial.upper())
            if record is None or ((inv.serial in chosen or record.get("battery") or inv.battery.ByteSize() > 0) and not self._excluded_solar(inv)):
                continue
            pv_only.append(inv)
        return pv_only

    def _has_coordinator(self, inverters):
        """Whether the site has a Gateway or Plant EMS: in these inverters, or ever seen.

        Sticky, from this run or a stored discovery record: a status that briefly leaves the
        coordinator out (a hub rescan) must not make its battery-less AIOs PV-only inverters
        and move control to the AIOs behind it.

        Args:
            inverters: The ``predbat_InverterEntry`` items of a status.

        Returns:
            bool: True when the site has a coordinator.
        """
        if any(inv.type in GATEWAY_COORDINATOR_TYPES for inv in inverters):
            self._coordinator_seen = True
        return self._coordinator_seen or any(record.get("type") in GATEWAY_COORDINATOR_TYPES for record in self._discovery.values())

    def _update_topology(self, payload):
        """Retain a live election through missing data, but retire it on conflicting hardware or wiring."""
        try:
            doc = json.loads(payload)
            if doc["scope"] != "fragment" or doc["topologyVersion"] != "0.3.0" or doc["producer"]["provider"] != "predbat-gateway":
                return
        except (ValueError, KeyError, TypeError, RecursionError):
            return

        match = self._lattice_battery_and_pv(doc)
        previous = self._active_plant or self._verified_plant or self._lattice_plant or self._displaced_plant
        # A retained fragment can arrive before there are serials to compare it with.
        self._startup_topology = None if previous or match else doc
        # Remember the positive child count separately. An unknown count cannot
        # undo it, but the new fragment can still carry contradictory device types.
        serial, count = self._gateway_child_count(doc)
        gateway = serial if count > 1 else None
        multiple = gateway or self._startup_multiple
        if match or (count == 1 and serial == multiple):
            multiple = None
        if self._startup_multiple != multiple:
            self._startup_multiple = multiple
            self._discovery_dirty = True
        conflict = None
        retire = None
        if previous and match != previous and (match or self._topology_conflicts(doc, previous)):
            conflict = previous[0]
            if self._active_plant or previous[1] in self._inverter_slot_serials:
                retire = previous[1]
        elif not previous and not match and not self._conflicted_gateway:
            # A Gateway can report multiple children before the first complete
            # status. A later unknown count must not cancel that observation.
            if gateway and self._last_status and len(self._inverter_slot_serials) == 1:
                units = {inv.serial: inv.type for inv in self._last_status.inverters}
                bound = self._inverter_slot_serials[0]
                if units.get(gateway) == pb.INVERTER_TYPE_GIVENERGY_GATEWAY and units.get(bound) == pb.INVERTER_TYPE_GIVENERGY:
                    conflict, retire = gateway, bound
        if self._displaced_plant and (conflict or match):
            self._displaced_plant = None
            self._discovery_dirty = True
        if conflict:
            self._startup_topology = doc
            self._remember_plant(None)
            self._awaiting_plant_status = True
            self._conflicted_gateway = conflict
            self._discovery_dirty = True
            provisional = self._bound_gateway_serial in self._inverter_slot_serials and self._bound_gateway_serial != self._startup_multiple
            replacement = previous and any(serial not in previous and self._discovery.get(serial.upper(), {}).get("type") == pb.INVERTER_TYPE_GIVENERGY for serial in self._inverter_slot_serials)
            if retire or provisional or replacement:
                # Status can precede topology and bind the Gateway provisionally.
                # Preserve the stop-only exception for the sole replacement
                # battery that could already have received a positive rate.
                if replacement and not retire and len(self._inverter_slot_serials) == 1:
                    bound = self._inverter_slot_serials[0]
                    if self._discovery[bound.upper()].get("battery_read") or bound.upper() in self._listed_serials():
                        retire = bound
                self._retired_aio = retire
                self._active_plant = None
                self._auto_configured = False
                self._suffix_to_serial = {}
                self._inverter_slot_serials = []
                # The plan still reads these entities until the next successful binding.
                for serial in self._pv_only_serials:
                    self._inject_unread_inverter(_serial_suffix(serial))
                self._pv_only_serials = self._pv_only_counters = ()
                self.log("Warn: GatewayMQTT: topology changed, waiting for a complete status before choosing a control point")
        elif previous and not match and previous == self._lattice_plant:
            return
        if match and self._conflicted_gateway:
            if match[0] == self._conflicted_gateway:
                self._conflicted_gateway = None
                self._discovery_dirty = True
            else:
                # A like-for-like swap still needs status from the new Gateway.
                self._startup_topology = doc
        self._lattice_plant = match

    @staticmethod
    def _gateway_child_count(doc):
        """Unknown counts and stale single-child readings cannot clear a multi-battery observation."""
        if not doc:
            return None, 0
        nodes = doc.get("nodes")
        for node in nodes if isinstance(nodes, list) else ():
            if not isinstance(node, dict) or node.get("kind") != "gateway" or not isinstance(node.get("id"), str):
                continue
            attrs = node.get("attributes")
            if isinstance(attrs, dict):
                dtc, count = attrs.get("dtc"), attrs.get("configuredChildren")
                if node["id"] and type(dtc) is int and dtc >> 8 == 0x70 and type(count) is int and (count > 1 or (count == 1 and not attrs.get("stale"))):
                    return node["id"], count
        return None, 0

    def _lattice_battery_and_pv(self, doc):
        """Match a Gateway with one AIO and a separate GivEnergy PV inverter by their hardware codes and wiring."""
        try:
            nodes = {node["id"]: node for node in doc["nodes"]}
            if len(nodes) != len(doc["nodes"]) or nodes[self.gateway_device_id]["kind"] != "structural":
                return None
            units = {}
            for serial, node in nodes.items():
                attrs = node.get("attributes", {})
                if not serial:
                    return None
                if node["kind"] in ("structural", "battery"):
                    continue
                dtc = attrs["dtc"]
                if type(dtc) is not int or dtc >> 8 in units:
                    return None
                units[dtc >> 8] = serial
            if set(units) != {0x70, 0x80, 0x23}:
                return None
            gateway, aio, solar = units[0x70], units[0x80], units[0x23]
            if nodes[gateway]["kind"] != "gateway" or nodes[gateway]["attributes"]["configuredChildren"] != 1:
                return None
            if nodes[aio]["kind"] != "inverter" or nodes[solar]["kind"] != "inverter":
                return None
            # A 0x23xx is solar only. Do not accept it under the Gateway or with a pack of its own.
            expected = {(self.gateway_device_id, gateway), (self.gateway_device_id, solar), (gateway, aio)}
            expected.update((aio, serial) for serial, node in nodes.items() if node["kind"] == "battery")
            edges = {(edge["from"], edge["to"]) for edge in doc["relationships"] if edge["type"] == "contains"}
            # An inverter going dark does not change its hardware identity. Only
            # accept stale metadata if this same plant was already verified.
            plant = gateway, aio, solar
            if plant != self._verified_plant and any(node.get("attributes", {}).get("stale") for node in nodes.values()):
                return None
            if edges == expected:
                return plant
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            pass
        return None

    def _topology_conflicts(self, doc, plant):
        """Inspect available facts independently so one unreadable node cannot mask a changed sibling."""
        gateway, aio, solar = plant
        expected = {gateway: ("gateway", 0x70), aio: ("inverter", 0x80), solar: ("inverter", 0x23)}
        children = {gateway: self.gateway_device_id, solar: self.gateway_device_id, aio: gateway}
        nodes = doc.get("nodes")
        for node in nodes if isinstance(nodes, list) else ():
            if not isinstance(node, dict) or not isinstance(node.get("id"), str) or not node["id"]:
                continue
            serial, kind = node["id"], node.get("kind")
            if kind == "battery" and serial not in expected:
                children[serial] = aio
            if serial not in expected:
                if kind in ("gateway", "inverter") or (serial == self.gateway_device_id and kind and kind != "structural"):
                    return True
                continue
            role, family = expected[serial]
            if kind and kind != role:
                return True
            attrs = node.get("attributes")
            if isinstance(attrs, dict):
                dtc = attrs.get("dtc")
                if type(dtc) is int and dtc > 0 and dtc >> 8 != family:
                    return True
                count = attrs.get("configuredChildren")
                # Firmware reports zero while the child count is unknown.
                if serial == gateway and type(count) is int and count > 1:
                    return True
        edges = doc.get("relationships")
        for edge in edges if isinstance(edges, list) else ():
            if not isinstance(edge, dict) or edge.get("type") != "contains":
                continue
            child, parent = edge.get("to"), edge.get("from")
            if isinstance(child, str) and child in children and isinstance(parent, str) and parent and parent != children[child]:
                return True
        return False

    def _aio_unread(self, inv):
        """A primary AIO may still report PV or cached readings after losing its battery link."""
        if not inv.active or not inv.connected or not inv.battery.capacity_wh:
            return True
        # Proto3 cannot distinguish a real 0% from an omitted SOC. Preserve
        # zero on the elected AIO, but a default election and only a rating
        # cannot refresh the last reading after the election disappears.
        if self._solar_has_battery(inv):
            return False
        return not inv.primary or not self._last_status or sum(peer.primary for peer in self._last_status.inverters) != 1

    def _remember_plant(self, plant):
        """Persist only an exact hardware match confirmed by both topology and status."""
        if plant != self._verified_plant:
            self._verified_plant = plant
            self._discovery_dirty = True

    def _lost_election(self, status, plant):
        """An outage is not a new control election. At startup this can only defer selection."""
        if not plant or status.dongle_count > 3 or any(inv.serial not in plant for inv in status.inverters):
            return False
        gateway, aio, _ = plant
        primary = {inv.serial for inv in status.inverters if inv.primary}
        # The Hub marks everyone primary when there is no election.
        if primary and primary != {aio} and len(primary) != len(status.inverters):
            return False
        battery = next((inv for inv in status.inverters if inv.serial == aio), None)
        return not battery or self._aio_unread(battery) or any(inv.serial == gateway and not inv.active for inv in status.inverters)

    def _startup_outage(self, status):
        """Stored identity or a current PV label can rule out the Gateway, never authorise a write."""
        if self._verified_plant:
            # An explicit AIO list can restore its existing discovery slot
            # when the PV peer is absent. It cannot select the Gateway.
            gateway, aio, solar = self._verified_plant
            listed = self._listed_serials()
            if aio.upper() in listed and gateway.upper() not in listed and not any(inv.serial == solar for inv in status.inverters):
                return False
            return self._lost_election(status, self._verified_plant)
        if len(status.inverters) != 3 or self._conflicted_gateway:
            return False
        gateways = [inv for inv in status.inverters if inv.type == pb.INVERTER_TYPE_GIVENERGY_GATEWAY]
        leaves = [inv for inv in status.inverters if inv.type == pb.INVERTER_TYPE_GIVENERGY]
        if len(gateways) != 1 or len(leaves) != 2:
            return False
        aio, solar = sorted(leaves, key=lambda inv: inv.model == "PV")
        plant = gateways[0].serial, aio.serial, solar.serial
        return solar.model == "PV" and self._solar_evidence(solar, plant, status) and self._lost_election(status, plant)

    def _gateway_single_battery(self, status):
        """Use a positive PV classification only when the Hub also elects the sole battery in this status."""
        # A partial report can maintain a verified election, never create one.
        # In particular a missing AIO must not promote the remaining PV unit.
        # The publisher marks *every* entry primary if it has no election.
        # Treat that like an unmarked report only for the same unread AIO.
        hold_lost = self._lost_election(status, self._active_plant)
        if self._active_plant and status.dongle_count <= 3 and (hold_lost or len(status.inverters) < 3 or status.dongle_count < 3):
            gateway, aio, solar = self._active_plant
            units = {inv.serial: inv for inv in status.inverters}
            if len(units) != len(status.inverters) or not set(units).issubset(self._active_plant):
                return None
            for serial, inv in units.items():
                expected = pb.INVERTER_TYPE_GIVENERGY_GATEWAY if serial == gateway else pb.INVERTER_TYPE_GIVENERGY
                if inv.type != expected or (not hold_lost and inv.primary != (serial == aio)):
                    return None
            if solar in units and not self._solar_evidence(units[solar], self._active_plant, status):
                return None
            return aio
        if len(status.inverters) != 3 or status.dongle_count != 3:
            return None
        gateways = [inv for inv in status.inverters if inv.type == pb.INVERTER_TYPE_GIVENERGY_GATEWAY]
        leaves = [inv for inv in status.inverters if inv.type == pb.INVERTER_TYPE_GIVENERGY]
        if len(gateways) != 1 or len(leaves) != 2 or gateways[0].primary:
            return None
        if not all(inv.serial for inv in status.inverters) or len({inv.serial.upper() for inv in status.inverters}) != 3:
            return None
        battery, solar = sorted(leaves, key=lambda inv: not inv.primary)
        plant = gateways[0].serial, battery.serial, solar.serial
        if not battery.primary or solar.primary or (not gateways[0].active and plant != self._active_plant):
            return None
        if self._aio_unread(battery) and battery.serial + ":single" not in self._configured_inverter_serials:
            return None
        listed = self._listed_serials()
        if listed and (gateways[0].serial.upper() in listed or battery.serial.upper() not in listed):
            return None
        return battery.serial if self._solar_evidence(solar, plant, status) else None

    @staticmethod
    def _solar_has_battery(solar):
        """Nominal HR55 capacity and rate alone are not readings from a battery."""
        return any(field.name not in ("capacity_wh", "rate_max_w") for field, _ in solar.battery.ListFields())

    def _solar_evidence(self, solar, plant, status):
        """Match the explicit model or the topology on firmware with scanner labels."""
        if self._solar_has_battery(solar) or self._conflicted_gateway == plant[0]:
            return False
        if solar.model == "PV":
            if self._startup_multiple == plant[0]:
                return False
            return not (self._startup_topology and self._topology_conflicts(self._startup_topology, plant))
        return status.device_id == self.gateway_device_id and (not solar.model or solar.model.startswith("GivEnergy ")) and self._lattice_plant == plant

    def _excluded_solar(self, inv):
        """A positive solar identity can rule out a target even on an incomplete report."""
        if inv.type != pb.INVERTER_TYPE_GIVENERGY or inv.battery.soc_percent or inv.battery.power_w:
            return False
        stored = self._discovery.get(inv.serial.upper(), {})
        if stored.get("battery_read") and inv.model != "PV" and (self._solar_has_battery(inv) or (inv.primary and inv.serial in self._inverter_slot_serials)):
            return False
        return inv.model == "PV" or stored.get("model") == "PV" or inv.serial == self._last_solar_serial or bool(self._lattice_plant and inv.serial == self._lattice_plant[2])

    def _stored_solar(self, record):
        """A known solar peer has no battery to coordinate or monitor while absent."""
        return record.get("type") == pb.INVERTER_TYPE_GIVENERGY and (record.get("model") == "PV" or record["serial"] == self._last_solar_serial)

    def _usable_serials(self, status):
        """What auto-config could act on in this status, as a set of keys.

        A coordinator (Plant EMS / Gateway) and a battery inverter that is reporting battery
        data, by serial. An inverter the hub lists but is not yet reading is not usable, so it
        is still new - and re-runs auto-config - on the first status in which it is (#5471).

        With ``gateway_inverter_serial`` set, the listed inverters count by their discovery
        record instead (see ``_update_discovery``): the serial for a battery inverter and
        ``<serial>:pv`` for one with no battery, so one that turns out to have a battery
        after all is new again. With no serial list and no coordinator (see
        ``_has_coordinator``), a recorded inverter
        with no battery counts as ``<serial>:pv`` too, so a PV-only inverter the hub only
        starts reading later (one that powers off at night) re-runs auto-config.

        Args:
            status: A decoded GatewayStatus protobuf message.

        Returns:
            frozenset: The keys.
        """
        any_primary = any(inv.primary for inv in status.inverters if inv.type not in GATEWAY_COORDINATOR_TYPES)
        usable = set()
        for inv in status.inverters:
            if inv.type in GATEWAY_COORDINATOR_TYPES:
                usable.add(inv.serial)
            elif inv.battery.ByteSize() > 0 and (inv.primary or not any_primary):
                usable.add(inv.serial)
                if inv.type == pb.INVERTER_TYPE_GIVENERGY and self._solar_has_battery(inv):
                    usable.add(inv.serial + ":battery")
        if self.gateway_inverter_serial:
            for record in self._discovery.values():
                usable.add(record["serial"] if record.get("battery") else record["serial"] + ":pv")
        elif not self._has_coordinator(status.inverters):
            # With no serial list and no coordinator, a PV-only inverter the hub starts
            # reading after start-up (one that powers off at night) is new too
            for inv in status.inverters:
                record = self._discovery.get(inv.serial.upper())
                if record is not None and (self._excluded_solar(inv) or (not record.get("battery") and inv.battery.ByteSize() == 0)):
                    usable.add(inv.serial + ":pv")
        # The same serials can become a different control group after discovery.
        if max(status.dongle_count, len(status.inverters)) >= 3 and any(inv.type == pb.INVERTER_TYPE_GIVENERGY_GATEWAY for inv in status.inverters):
            single = self._gateway_single_battery(status)
            usable.add(single + ":single" if single else ":gateway")
            if single:
                usable.update(inv.serial + ":solar" for inv in status.inverters if inv.serial != single and inv.type == pb.INVERTER_TYPE_GIVENERGY)
        return frozenset(usable)

    def _discovery_filename(self):
        """Storage name of this hub's discovery records."""
        return f"discovery_{self.gateway_device_id}"

    def _listed_serials(self):
        """The serials in ``gateway_inverter_serial``, upper-cased."""
        return set(serial.upper() for serial in self.gateway_inverter_serial)

    def _update_discovery(self, status):
        """Record what the hub reports each inverter to be.

        The record - type, whether it has a battery, its size, ratings and model - is what lets a
        listed inverter keep its place when the hub cannot read it, including across a
        restart (#5471). It is taken only from an inverter the hub is reading, so an offline
        one never overwrites what is known about it. Having a battery only ever turns on: an
        early status can carry an inverter's other readings before its battery ones.

        With no serial list every inverter is recorded, for its last known size, ratings and
        export limit only: there auto-config uses the inverters it finds, and one that is in
        the records but not in the status is simply not there.

        Args:
            status: A decoded GatewayStatus protobuf message.
        """
        listed = self._listed_serials()
        # Losing a serial invalidates its saved election, but a late fragment
        # still has to be compared with the previous identities. This witness
        # can detect a conflict across a restart, never grant control.
        prior = self._active_plant or self._verified_plant
        if prior and self._displaced_plant != prior and any(inv.serial not in prior for inv in status.inverters):
            self._displaced_plant = prior
            self._discovery_dirty = True
        if len(status.inverters) >= 3 and (self._lattice_plant or self._verified_plant):
            match = self._lattice_plant
            if match and status.device_id == self.gateway_device_id and self._gateway_single_battery(status) == match[1] and {inv.serial for inv in status.inverters} == set(match):
                self._remember_plant(match)
            elif self._verified_plant:
                # Identity survives loss of readings. A new serial, a changed
                # device type or battery evidence on the solar peer invalidates it.
                gateway, aio, solar = self._verified_plant
                units = {inv.serial: inv for inv in status.inverters}
                if set(units) != set(self._verified_plant) or units[gateway].type != pb.INVERTER_TYPE_GIVENERGY_GATEWAY:
                    self._remember_plant(None)
                elif units[aio].type != pb.INVERTER_TYPE_GIVENERGY or units[solar].type != pb.INVERTER_TYPE_GIVENERGY or self._solar_has_battery(units[solar]):
                    self._remember_plant(None)
        for inv in status.inverters:
            key = inv.serial.upper()
            if not key or (listed and key not in listed) or not self._has_telemetry(inv):
                continue
            known = self._discovery.get(key, {})
            record = {
                "serial": inv.serial,
                "type": int(inv.type),
                "battery": bool(known.get("battery")) or inv.battery.ByteSize() > 0,
                "capacity_wh": int(inv.battery.capacity_wh) or int(known.get("capacity_wh", 0)),
                "rate_max_w": int(inv.battery.rate_max_w) or int(known.get("rate_max_w", 0)),
                "inverter_rate_max_w": int(inv.inverter.rate_max_w) or int(known.get("inverter_rate_max_w", 0)),
                # The hub's own value: 1 means a limit of zero, 0 means it has never reported one
                "export_limit_w": int(inv.control.export_limit_w) or int(known.get("export_limit_w", 0)),
                # A scanner label cannot demote a DTC-confirmed meter on restart.
                "model": "PV" if self._excluded_solar(inv) else inv.model or known.get("model", ""),
            }
            # "battery" includes a nominal HR55 capacity, so it cannot
            # distinguish a proven battery from a scanner-labelled meter.
            # Keep evidence across serial-list changes, but never promote a
            # nominal rating or a disconnected or foreign device's data.
            reading = status.device_id and status.device_id == self.gateway_device_id and inv.active and inv.connected and self._solar_has_battery(inv)
            if reading and record["model"] == "PV" and not inv.model and (inv.battery.soc_percent or inv.battery.power_w):
                record["model"] = ""
            if inv.type == pb.INVERTER_TYPE_GIVENERGY and record["model"] != "PV" and (known.get("battery_read") or reading or key in self._unlisted_batteries):
                record["battery_read"] = True
            if record != known:
                self._discovery = {**self._discovery, key: record}
                self._discovery_dirty = True

    async def _load_discovery(self):
        """Load the stored discovery records.

        With ``gateway_inverter_serial`` set, a record for a serial that is not listed is
        dropped: the list is the setting, and it wins over what was stored for an earlier one.
        """
        listed = self._listed_serials()
        storage = self.storage
        if storage is None:
            return
        try:
            saved = await storage.load(GATEWAY_STORAGE_MODULE, self._discovery_filename())
        except Exception as e:
            self.log(f"Warn: GatewayMQTT: failed to load stored inverter discovery: {e}")
            return
        records = saved.get("inverters") if isinstance(saved, dict) else None
        if not isinstance(records, dict):
            return
        # This is only a witness for a matching stale fragment. It never
        # elects a control point without matching status and topology.
        multiple = saved.get("multiple_child_gateway")
        if isinstance(multiple, str) and multiple.strip():
            self._startup_multiple = multiple
        conflict = saved.get("conflicted_gateway")
        if isinstance(conflict, str) and conflict.strip():
            self._conflicted_gateway = conflict
            self._awaiting_plant_status = True
            self.log(f"Warn: GatewayMQTT: stored topology conflict for {conflict}, waiting for matching Gateway status or verified replacement wiring")
        verified = "verified_plant" in saved
        plant = saved.get("verified_plant" if verified else "displaced_plant")
        if isinstance(plant, list) and len(plant) == 3 and all(isinstance(serial, str) and serial.strip() for serial in plant) and len({serial.upper() for serial in plant}) == 3:
            if verified:
                self._verified_plant = tuple(plant)
                self._last_solar_serial = plant[2]
            elif not self._conflicted_gateway:
                self._displaced_plant = tuple(plant)
        # A temporary serial filter must not erase evidence for an omitted
        # battery. Keep only its identity, never a dormant control binding.
        prior = saved.get("unlisted_batteries", [])
        witnesses = {s.upper() for s in prior if isinstance(s, str) and s.strip()} if isinstance(prior, list) else set()
        loaded = {}
        for key, stored in records.items():
            record = self._valid_record(stored)
            if record is None:
                self.log(f"Warn: GatewayMQTT: ignoring unreadable stored discovery for inverter {key}")
            elif not listed or record["serial"].upper() in listed:
                loaded[record["serial"].upper()] = record
            elif record.get("battery_read"):
                witnesses.add(record["serial"].upper())
        self._unlisted_batteries = frozenset(witnesses.difference(loaded))
        # Anything already learned from live telemetry is newer than the stored copy
        self._discovery = {**loaded, **self._discovery}
        if loaded:
            self.log(f"Info: GatewayMQTT: loaded stored discovery for inverter(s) {sorted(loaded)}")

    @staticmethod
    def _valid_record(stored):
        """A stored discovery record with every field checked, or None if it cannot be used.

        The file can be edited or cut short, and a record auto-config cannot read would stop
        it on every status message.

        Args:
            stored: One record as loaded from storage.

        Returns:
            dict: The record (see ``_update_discovery``), or None.
        """
        try:
            serial = str(stored["serial"]).strip()
            record = {
                "serial": serial,
                "type": int(stored.get("type", pb.INVERTER_TYPE_GIVENERGY)),
                "battery": stored.get("battery") is True,
                "capacity_wh": max(int(stored.get("capacity_wh") or 0), 0),
                "rate_max_w": max(int(stored.get("rate_max_w") or 0), 0),
                "inverter_rate_max_w": max(int(stored.get("inverter_rate_max_w") or 0), 0),
                "export_limit_w": max(int(stored.get("export_limit_w") or 0), 0),
                "model": str(stored.get("model") or ""),
            }
            if stored.get("battery_read") is True and record["battery"] and record["model"] != "PV":
                record["battery_read"] = True
        except (AttributeError, KeyError, TypeError, ValueError):
            return None
        return record if serial else None

    async def _save_discovery(self):
        """Save the discovery records when they have changed.

        A save that fails stays pending and is tried again after
        GATEWAY_DISCOVERY_SAVE_RETRY_SECONDS: without the stored record a configured
        inverter the hub cannot read would be left out after the next restart.
        """
        storage = self.storage
        if not self._discovery_dirty or storage is None or self.monotonic() < self._discovery_save_retry_at:
            return
        # Cleared before the save so a record that changes while it is being written is saved again
        self._discovery_dirty = False
        try:
            data = {"inverters": self._discovery}
            omitted = self._unlisted_batteries.difference(self._discovery)
            if omitted:
                data["unlisted_batteries"] = sorted(omitted)
            if self._startup_multiple:
                data["multiple_child_gateway"] = self._startup_multiple
            if self._conflicted_gateway:
                data["conflicted_gateway"] = self._conflicted_gateway
            if self._verified_plant:
                data["verified_plant"] = list(self._verified_plant)
            elif self._displaced_plant and not self._conflicted_gateway:
                data["displaced_plant"] = list(self._displaced_plant)
            saved = await storage.save(GATEWAY_STORAGE_MODULE, self._discovery_filename(), data, format="json")
        except Exception as e:
            self.log(f"Warn: GatewayMQTT: failed to save inverter discovery: {e}")
            saved = False
        else:
            if not saved:
                self.log("Warn: GatewayMQTT: failed to save inverter discovery, will retry")
        if saved:
            self._discovery_save_retry_at = 0
        else:
            self._discovery_dirty = True
            self._discovery_save_retry_at = self.monotonic() + GATEWAY_DISCOVERY_SAVE_RETRY_SECONDS

    @staticmethod
    def _stored_unit(record):
        """An inverter entry built from a discovery record, standing in for one the hub is not reporting.

        Args:
            record: A discovery record (see ``_update_discovery``).

        Returns:
            predbat_InverterEntry: The entry, with no readings other than the battery size.
        """
        inv = pb.InverterEntry()
        inv.serial = record["serial"]
        inv.type = int(record.get("type", pb.INVERTER_TYPE_GIVENERGY))
        inv.model = str(record.get("model", ""))
        if record.get("capacity_wh"):
            inv.battery.capacity_wh = int(record["capacity_wh"])
        return inv

    def _inject_unreported_inverters(self, status):
        """Give a configured inverter the hub is not reporting its entities, if it has none.

        After a restart a configured inverter, with a slot or PV only, can be known only from
        its discovery record. The core reads its entities all the same, so they are published
        once with defaults and the stored battery size. Ones that already exist are left as
        they are, stale, apart from the power readings (see ``_inject_unread_inverter``).

        Args:
            status: A decoded GatewayStatus protobuf message.
        """
        reported = set(inv.serial.upper() for inv in status.inverters)
        # The previous plan can still read a retired primary while a new binding is pending.
        if self._retired_aio and self._retired_aio.upper() not in reported:
            self._inject_unread_inverter(_serial_suffix(self._retired_aio))
        for serial in list(self._inverter_slot_serials) + list(self._pv_only_serials):
            if serial.upper() in reported:
                continue
            record = self._discovery.get(serial.upper())
            suffix = _serial_suffix(serial)
            if self.get_state_wrapper(f"sensor.{self.prefix}_gateway_{suffix}_soc") is not None:
                self._inject_unread_inverter(suffix)
            elif record is not None:
                self._inject_inverter_entities(self._stored_unit(record), suffix)

    @staticmethod
    def _has_telemetry(inv):
        """Whether the hub is reporting any readings for this unit.

        A coordinator is always taken to be reporting: it has no battery of its own, and
        what it sends differs by type.

        Args:
            inv: A ``predbat_InverterEntry`` from the gateway status.

        Returns:
            bool: False for a battery or PV inverter whose battery, PV, grid, load and inverter readings are all absent.
        """
        if inv.type in GATEWAY_COORDINATOR_TYPES:
            return True
        return any(block.ByteSize() > 0 for block in (inv.battery, inv.pv, inv.grid, inv.load, inv.inverter))

    def _check_configured_inverters(self, status):
        """Report the configured inverters that the hub is not reading, when ``gateway_inverter_serial`` is set.

        The serial list is the user's (or the cloud's) statement of what the site has. A
        listed inverter the hub has not discovered yet is left out until it is, with a
        warning. Once it has a slot it keeps it: if the hub then stops reporting it, its
        data goes stale and its writes fail, and that is an error for as long as it lasts
        (#5471). Discovered means the hub has reported readings for it at least once, now or
        in a stored record. Both are logged when the set changes, and every status with a configured
        inverter unread marks the run as having had errors.

        Args:
            status: A decoded GatewayStatus protobuf message.
        """
        if not self._auto_configured:
            return
        single = self._gateway_single_battery(status)
        if not self.gateway_inverter_serial and not single:
            return

        by_serial = {inv.serial.upper(): inv for inv in status.inverters}
        bound = set(serial.upper() for serial in self._inverter_slot_serials)
        undiscovered = sorted(serial for serial in self._listed_serials() if serial not in self._discovery and serial not in bound)
        # Every battery inverter the hub has discovered counts, not only the ones with a slot:
        # behind a Gateway or Plant EMS the coordinator holds the only slot, and one of its
        # inverters going unread would otherwise pass unnoticed
        watched = list(self._inverter_slot_serials)
        if not single:
            for key, record in sorted(self._discovery.items()):
                if key not in bound and record.get("battery") and record.get("type") not in GATEWAY_COORDINATOR_TYPES:
                    if record["serial"] not in self._pv_only_serials and (key in by_serial or not self._stored_solar(record)):
                        watched.append(record["serial"])
        unread = []
        for serial in watched:
            inv = by_serial.get(serial.upper())
            # The connected flag is only relied on for an inverter with a slot, as it was before
            disconnected = inv is not None and serial.upper() in bound and inv.type not in GATEWAY_COORDINATOR_TYPES and not inv.connected
            if inv is None or not self._has_telemetry(inv) or disconnected or (serial == single and self._aio_unread(inv)):
                unread.append(serial)

        unavailable = (tuple(undiscovered), tuple(unread))
        if unavailable != self._unavailable_inverters:
            if undiscovered:
                self.log(f"Warn: GatewayMQTT: inverter(s) {undiscovered} in gateway_inverter_serial have not been read by the hub yet; they are configured as soon as it reports their readings")
            if unread:
                self.log(f"Error: GatewayMQTT: configured inverter(s) {unread} are not being read by the hub; they stay configured with their last reported data, check the hub's connection to them")
            if self._unavailable_inverters[1] and not unread:
                self.log("Info: GatewayMQTT: every configured inverter is being read by the hub again")
            self._unavailable_inverters = unavailable
        if unread:
            self.non_fatal_error_occurred()

    def _discovery_unit(self, serial, units):
        """The status entry for *serial*, or one rebuilt from its discovery record when the hub is not reporting it."""
        if serial in units:
            return units[serial]
        record = self._discovery.get(serial.upper())
        return self._stored_unit(record) if record else None

    def _discovery_entities(self, inv, index, count):
        """Every setting automatic_config() binds for driven unit *index* of *count*, as discovery entity descriptors.

        Entity ids use the same {prefix}_gateway_{last six of the serial} stem automatic_config() uses;
        tests/test_gateway.py checks they agree both ways. On a shared CT (gateway_shared_ct, more than
        one unit) the later units read grid and load as a fixed 0, and with a shared CT or
        gateway_integrate_power the site counters (import, export, load) are bound from the first unit
        only. The rate entities carry step_percent_of_capacity on GivEnergy units, as published, and
        inverter.py reads it from the entity at runtime. Settings automatic_config() sets to None are
        left out.
        """
        stem = f"{self.prefix}_gateway_{inv.serial[-6:].lower()}"

        def sensor(leaf, unit=None, **fields):
            """A read-only binding to one of the unit's published sensors."""
            descriptor = {"entity_id": f"sensor.{stem}_{leaf}", "access": "r", **fields}
            if unit:
                descriptor["unit"] = unit
            return descriptor

        def control(domain, leaf, **fields):
            """A binding to one of the control entities Predbat writes."""
            return {"entity_id": f"{domain}.{stem}_{leaf}", "access": "rw", "domain": domain, **fields}

        rate_fields = {"unit": "W"}
        if inv.type in GIVENERGY_INVERTER_TYPES:
            rate_fields["step_percent_of_capacity"] = GIVENERGY_RATE_STEP_PERCENT_OF_CAPACITY
        shared = self.gateway_shared_ct and count > 1 and index > 0
        entities = {
            "soc_percent": sensor("soc", "%"),
            "battery_power": sensor("battery_power", "W"),
            "pv_power": sensor("pv_power", "W"),
            "grid_power": {"value": 0, "access": "r"} if shared else sensor("grid_power", "W"),
            "load_power": {"value": 0, "access": "r"} if shared else sensor("load_power", "W"),
            "charge_rate": control("number", "charge_rate", **rate_fields),
            "discharge_rate": control("number", "discharge_rate", **rate_fields),
            "reserve": control("number", "reserve_soc", unit="%"),
            "charge_limit": control("number", "target_soc", unit="%"),
            "battery_temperature": sensor("battery_temperature", "°C"),
            "charge_start_time": control("select", "charge_slot1_start", format="HH:MM:SS"),
            "charge_end_time": control("select", "charge_slot1_end", format="HH:MM:SS"),
            "discharge_start_time": control("select", "discharge_slot1_start", format="HH:MM:SS"),
            "discharge_end_time": control("select", "discharge_slot1_end", format="HH:MM:SS"),
            "scheduled_charge_enable": control("switch", "charge_enabled"),
            "scheduled_discharge_enable": control("switch", "discharge_enabled"),
            "schedule_write_button": control("switch", "schedule_write"),
            "export_limit": sensor("export_limit_w", "W"),
            "inverter_limit": sensor("inverter_rate_max", "W"),
            "battery_scaling": sensor("battery_dod"),
            "battery_rate_max": sensor("battery_rate_max", "W"),
            "inverter_time": sensor("inverter_time", format="%Y-%m-%dT%H:%M:%S%z"),
            "pv_today": sensor("pv_today", "kWh"),
        }
        if inv.battery.capacity_wh > 0 or self._discovery.get(inv.serial.upper(), {}).get("capacity_wh"):
            entities["soc_max"] = sensor("battery_capacity", "kWh")
        if index == 0 or not (self.gateway_shared_ct or self.gateway_integrate_power):
            for setting in ("import_today", "export_today", "load_today"):
                entities[setting] = sensor(setting, "kWh")
        if index == 0:
            entities["battery_temperature_history"] = sensor("battery_temperature", "°C")
        return entities

    def _discovery_ratings(self, inv):
        """The figures the unit itself reports, under Predbat's setting names (spec D14).

        Each falls back to the unit's discovery record, which keeps the last non-zero figure the hub sent.
        The 6000 W battery rate publish_data() assumes when none is reported is not a rating. An export
        limit of 0 means never reported and 1 means a limit of zero (the proto's sentinels).
        """
        known = self._discovery.get(inv.serial.upper(), {})
        ratings = {}
        capacity_wh = int(inv.battery.capacity_wh) or int(known.get("capacity_wh", 0))
        if capacity_wh:
            ratings["soc_max"] = round(capacity_wh / 1000.0, 3)
        rate_w = int(inv.battery.rate_max_w) or int(known.get("rate_max_w", 0))
        if rate_w:
            ratings["battery_rate_max"] = rate_w
        inverter_w = int(inv.inverter.rate_max_w) or int(known.get("inverter_rate_max_w", 0))
        if inverter_w:
            ratings["inverter_limit"] = inverter_w
        export_w = int(inv.control.export_limit_w) or int(known.get("export_limit_w", 0))
        if export_w:
            ratings["export_limit"] = 0 if export_w == 1 else export_w
        return ratings

    def build_discovery(self):
        """
        Describe the inverters this gateway drives for the discovery catalogue.

        Built from automatic_config()'s own selection - the serials it bound to Predbat's inverter slots
        and the PV-only units it counts - rather than a second copy of its topology rules, so the record
        and the binding cannot disagree about which unit is driven. One record per driven unit, keyed
        "gateway:{serial}" by the inverter's own serial: GivTCP and GE Cloud key the same hardware by the
        same serial, so the coordinator's duplicate_serial observation sees two integrations claiming
        one box. A Plant EMS or a GivEnergy Gateway driven in front of the AIOs is an "ems" or "gateway"
        record listing the GivEnergy battery units it fronts (never another brand the hub also reads). A battery-less unit counted for PV gets a solar-only
        record with its generation and no inverter type (spec D12).

        An "ems" or "gateway" record always reports `hybrid` False: a GivEnergy Gateway fronts All-in-Ones or AC3s
        and an EMS AC-coupled inverters, none of them hybrid (GE Cloud reports the same topology the same way). A
        direct unit reports it from its own inv.model by GE Cloud's rule (utils.givenergy_model_is_hybrid), and
        leaves it out when that says neither - the hub can report a network-scan name ("GivEnergy <dongle serial>")
        rather than a model class - so the user's switch is kept. The solar-only records carry none. The discovery
        coordinator sets inverter_hybrid from it.

        Every OCPP EV charger the hub reports is a chargers record with a stub car (the charger knows
        nothing about the vehicle), keyed "gateway:evc:{charge point id}", or "gateway:evc:unknown" before it
        has one, whether or not gateway_evc_automatic makes it a car (_discovery_ev_records()).

        Never reported: the hub's MQTT username (gateway_device_id) and token, IP addresses, the Wi-Fi
        network, and the dongle serial.

        Returns None until automatic_config() has chosen the units it drives and no charger is reported either.
        """
        status = self._last_status
        if status is None:
            return None
        chargers, cars = self._discovery_ev_records(status)
        units = {inv.serial: inv for inv in status.inverters}
        driven = [unit for unit in (self._discovery_unit(serial, units) for serial in self._inverter_slot_serials) if unit is not None]
        if not driven and not chargers:
            return None
        pv_only = set(self._pv_only_serials)
        # A GivEnergy EMS or Gateway fronts every GivEnergy battery inverter on the site (one beside it that is not behind it is
        # not supported), and never another brand the hub also reads, so only GivEnergy inverters are listed behind it
        fronted = sorted(inv.serial for inv in status.inverters if inv.type == pb.INVERTER_TYPE_GIVENERGY and inv.serial not in pv_only and inv.battery.ByteSize() > 0)
        inverters = []
        for index, inv in enumerate(driven):
            composition = "direct"
            if inv.type == pb.INVERTER_TYPE_GIVENERGY_EMS:
                composition = "ems"
            elif inv.type == pb.INVERTER_TYPE_GIVENERGY_GATEWAY:
                composition = "gateway"
            capabilities = dict(GATEWAY_CAPABILITIES)
            if inv.type == pb.INVERTER_TYPE_GIVENERGY_EMS:
                # An EMS accepts same-day windows only (_slot_attributes), which inverter.py reads from the select
                capabilities["can_span_midnight"] = False
            info = {}
            if inv.type in GIVENERGY_INVERTER_TYPES:
                info["vendor"] = "GivEnergy"
            if inv.model:
                info["model"] = inv.model
            # hybrid: a GivEnergy Gateway fronts All-in-Ones or AC3s and an EMS AC-coupled inverters, none of them hybrid,
            # so a coordinator record is never hybrid (as GE Cloud reports the same topology). A direct unit is judged from
            # its own model, and left out when that says neither - the hub can report a network-scan name, not a class.
            if composition != "direct":
                hybrid = False
            else:
                hybrid = givenergy_model_is_hybrid(inv.model)
            inverters.append(
                inverter_record(
                    "gateway:{}".format(inv.serial),
                    connection="local",
                    inverter_type="GWMQTT",
                    composition=composition,
                    serials=fronted if composition != "direct" else None,
                    functions=["solar", "battery"],
                    capabilities=capabilities,
                    hardware_ids={"serial": inv.serial},
                    info=info,
                    ratings=self._discovery_ratings(inv),
                    entities=self._discovery_entities(inv, index, len(driven)),
                    hybrid=hybrid,
                )
            )
        for serial in sorted(pv_only):
            inv = self._discovery_unit(serial, units)
            if inv is None:
                continue
            stem = f"{self.prefix}_gateway_{_serial_suffix(serial)}"
            entities = {"pv_power": {"entity_id": f"sensor.{stem}_pv_power", "access": "r", "unit": "W"}}
            if serial in self._pv_only_counters:
                entities["pv_today"] = {"entity_id": f"sensor.{stem}_pv_today", "access": "r", "unit": "kWh"}
            info = {"vendor": "GivEnergy"} if inv.type in GIVENERGY_INVERTER_TYPES else {}
            if inv.model:
                info["model"] = inv.model
            inverters.append(inverter_record("gateway:{}".format(serial), composition="direct", connection="local", functions=["solar"], hardware_ids={"serial": serial}, info=info, entities=entities))
        return {"automatic": not self.gateway_display_only, "automatic_chargers": False, "inverters": inverters, "chargers": chargers, "cars": cars}

    def _discovery_ev_records(self, status):
        """(chargers, cars) records for every OCPP EV charger in *status*, and the registered one even when it is not.

        A status that leaves the registered charger out, or lists none, must not cost it its car: the chargers after it would
        change number and back, and GivEnergy Cloud would take over its copy of the same charger, stop it, and start it again on
        letting go. So it is kept, in its place, until _register_ev_car() chooses another. That holds over a restart of this
        component too (_take_back_ev_charger()).

        The entities are the five the coordinator writes the car settings from, under the
        {prefix}_gateway_{_ev_suffix()} stem. Their names are fixed by the charger, so none is left out for not
        having been published yet. _connected is whether there is a car to plan for, and _plugged the cable alone, for the
        manual SoC's reset on unplug - unavailable while the charger is offline, not "no". car_charging_now is the
        charger's own "charging" sensor rather than the power: it holds the battery for the car while it draws power, and
        never adds a charging slot, so it cannot keep a session going through gateway_evc_control's window start/stop.
        car_charging_rate is set through expose_config() rather than bound, so it is not an entity.

        No car_charging_soc: a charger rarely knows the car's SoC, and when it does only during a session, so the
        _soc sensor is mostly an estimate from the session energy that starts from 0% every session. With the
        energy and plugged-in sensors the car is tracked as a manual SoC car instead, which the user can set to its real level.

        A charger with no charge point id yet is reported as unknown, with no serial. An id, or none, is reported
        once: a second has the same entities, and the hub can list a charger twice across a reconnect.

        The charge point id is declared as the charger's serial: most chargers use their serial as their
        OCPP id, and the catalogue keeps a declared serial readable wherever it appears (the device_id and
        the cross-links included) rather than taking a long digit run in it for a misfiled identifier.
        """
        self._take_back_ev_charger()
        chargers = []
        cars = []
        reported = {self._ev_discovery_id(ev): ev for ev in status.ev_chargers}
        order = list(reported)
        if self._ev_device_id and self._ev_device_id not in reported:
            reported[self._ev_device_id] = pb.EvCharger(charge_point_id=self._ev_control_cp_id or "")
            order.insert(self._ev_place, self._ev_device_id)
        for device_id in order:
            ev = reported[device_id]
            stem = f"{self.prefix}_gateway_{self._ev_suffix(ev, multi=False)}"
            entities = {
                "car_charging_planned": {"entity_id": f"binary_sensor.{stem}_connected", "domain": "binary_sensor", "access": "r"},
                "car_charging_plugged": {"entity_id": f"binary_sensor.{stem}_plugged", "domain": "binary_sensor", "access": "r"},
                "car_charging_now": {"entity_id": f"binary_sensor.{stem}_charging", "domain": "binary_sensor", "access": "r"},
                "car_charging_energy": {"entity_id": f"sensor.{stem}_session_energy", "domain": "sensor", "access": "r"},
                "car_charging_power": {"entity_id": f"sensor.{stem}_power", "domain": "sensor", "access": "r"},
            }
            charger, car = charger_with_stub_car(
                device_id,
                hardware_ids={"serial": ev.charge_point_id} if ev.charge_point_id else None,
                entities=entities,
                connection="local",
            )
            chargers.append(charger)
            cars.append(car)
        return chargers, cars

    def automatic_config(self):
        """Hand the hub's inverters to the discovery coordinator, which configures them from build_discovery()'s records.

        Called on first telemetry and re-run when a new inverter serial appears (see ``_needs_reconfigure``). Chooses
        the units it drives (``_choose_units``), writes the settings that are not bindings, opts in to the coordinator
        with every binding and site setting kept where apps.yaml gives it a value (GATEWAY_KEEP_USER_SETTINGS), files the
        report, and hands it the EV charger as a car. The hub never writes an inverter binding itself:
        check_automatic_config() compares the coordinator's result with ``_legacy_bindings``. With no coordinator (a
        bare base) it logs one warning and configures no inverter.
        """
        if not self._choose_units():
            return
        status = self._last_status
        num_inverters = len(self._inverter_slot_serials)

        units = {inv.serial: inv for inv in status.inverters}
        inv0 = self._discovery_unit(self._inverter_slot_serials[0], units)
        if inv0.type == pb.INVERTER_TYPE_GIVENERGY_EMS and inv0.ems.num_inverters > 0:
            self.log(f"Info: GatewayMQTT: EMS mode with {inv0.ems.num_inverters} sub-inverters")

        self.set_arg("givtcp_rest", None)
        # Gateway provides all inverter data directly — disable GE Cloud to
        # prevent double-counting (cloud API + MQTT would sum the same energy).
        self.set_arg("ge_cloud_data", False)
        self.set_arg("ge_cloud_direct", False)

        # AC-coupled vs hybrid is not set here either: build_discovery() reports hybrid on each record from
        # inv.model and the discovery coordinator sets the inverter_hybrid switch from the records
        # File this choice's report first: the coordinator does not configure a component that has not opted in, so the
        # opt-in's pass then runs once, on the report just filed, rather than on the previous one (which may name no inverter)
        self.refresh_discovery()
        if not self.allow_automatic_config(keep_user_settings=GATEWAY_KEEP_USER_SETTINGS, include_pv_only=True) and not self._automatic_unavailable_warned:
            self._automatic_unavailable_warned = True
            self.log("Warn: GatewayMQTT: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured")

        # Register the gateway's OCPP EV charger as a PredBat car (opt-in). Done after the
        # inverter config, and a failure is only logged and tried again on the next status, so it
        # never blocks battery control.
        try:
            self._register_ev_car(status)
            self._ev_register_failed = False
        except Exception as e:
            self._ev_register_failed = True
            self.log(f"Warn: GatewayMQTT: failed to register the EV charger: {e}")

        self._auto_configured = True
        self._configured_inverter_serials = self._usable_serials(status) | frozenset(self._inverter_slot_serials)
        if not self._ev_register_failed:
            self._configured_ev_chargers |= frozenset(ev.charge_point_id for ev in status.ev_chargers if ev.charge_point_id)
            if self._ev_rate_kw is None:
                # Taken back but not seen yet: registered when it is, which gives its charge rate
                self._configured_ev_chargers -= {self._ev_control_cp_id}
        self.log(f"Info: GatewayMQTT: auto-config complete: {num_inverters} inverter(s) registered")
        return num_inverters

    def _unproven_peer(self, inv):
        """A different, unidentified GivEnergy unit needs more than a nominal battery size."""
        if inv.type != pb.INVERTER_TYPE_GIVENERGY or (inv.model and not inv.model.startswith("GivEnergy ")):
            return False
        if inv.serial in self._inverter_slot_serials or self._solar_has_battery(inv):
            return False
        if not self._last_status.device_id or self._last_status.device_id != self.gateway_device_id:
            return True
        return not self._discovery.get(inv.serial.upper(), {}).get("battery_read")

    def _confirmed_rewire(self, status):
        """Require matching positive wiring and live election before retiring an absent Gateway."""
        doc = self._startup_topology
        if not doc or status.device_id != self.gateway_device_id or status.dongle_count != len(status.inverters):
            return False
        units = {inv.serial: inv for inv in status.inverters}
        elected = {inv.serial for inv in status.inverters if inv.primary}
        if not elected or len(units) != len(status.inverters) or not all(units):
            return False
        if any(not units[key].active or not units[key].connected for key in elected):
            return False
        try:
            nodes = {node["id"]: node for node in doc["nodes"]}
            if len(nodes) != len(doc["nodes"]) or nodes[self.gateway_device_id]["kind"] != "structural":
                return False
            if any(node.get("attributes", {}).get("stale") for node in nodes.values()):
                return False
            packs = {key for key, node in nodes.items() if node["kind"] == "battery"}
            if set(nodes) != {self.gateway_device_id, *units, *packs}:
                return False
            # Validate the complete wiring, not just a list of known layouts.
            # A Gateway controls multiple children. A single child or directly
            # connected batteries must each be elected and reading a battery.
            hub = self.gateway_device_id
            gateway, count = self._gateway_child_count(doc)
            expected = {(hub, gateway)} if gateway else set()
            batteries = set()
            for serial, inv in units.items():
                node = nodes[serial]
                dtc = node["attributes"]["dtc"]
                if type(dtc) is not int:
                    return False
                if serial == gateway:
                    if inv.type != pb.INVERTER_TYPE_GIVENERGY_GATEWAY:
                        return False
                elif node["kind"] != "inverter" or inv.type != pb.INVERTER_TYPE_GIVENERGY:
                    return False
                elif dtc >> 8 == 0x80 and inv.model != "PV":
                    batteries.add(serial)
                    expected.add((gateway or hub, serial))
                elif dtc >> 8 == 0x23 and not self._solar_has_battery(inv):
                    expected.add((hub, serial))
                else:
                    return False
            if not batteries or (gateway and len(batteries) != count):
                return False
            if count > 1:
                if elected != {gateway}:
                    return False
            elif elected != batteries or any(self._aio_unread(units[key]) or not self._solar_has_battery(units[key]) for key in batteries):
                return False
            edges = {(edge["from"], edge["to"]) for edge in doc["relationships"] if edge["type"] == "contains"}
            for pack in packs:
                parents = [parent for parent, child in edges if child == pack]
                if len(parents) != 1 or parents[0] not in batteries:
                    return False
                expected.add((parents[0], pack))
            return edges == expected
        except (KeyError, TypeError, AttributeError):
            return False

    def _choose_units(self):
        """Choose the units the hub drives, by the rules automatic_config() has always used.

        Sets ``_inverter_slot_serials`` (sorted by serial, so a re-discovery never changes which
        unit a slot is), ``_pv_only_serials``, ``_pv_only_counters``, ``_suffix_to_serial`` and
        ``_slots_without_capacity``. Returns False, choosing nothing new, when there is nothing
        to configure yet: display-only, no status, no inverters, no battery telemetry yet, or a
        ``gateway_inverter_serial`` that matches none of them (the last two leave
        ``_auto_configured`` False so the next status retries).

        Returns:
            bool: True when the units are chosen.
        """
        if self.gateway_display_only:
            return False
        if not self._last_status:
            self.log("Error: GatewayMQTT: automatic_config called with no status data")
            return False

        status = self._last_status
        # Persisted identity can veto a fallback, never elect a control target.
        if not self._active_plant and self._startup_outage(status):
            return False
        if self._conflicted_gateway:
            old = next((inv for inv in status.inverters if inv.serial == self._conflicted_gateway and inv.type == pb.INVERTER_TYPE_GIVENERGY_GATEWAY), None)
            nodes = self._startup_topology.get("nodes") if self._startup_topology else None
            if self._confirmed_rewire(status):
                if old is None:
                    self._discovery = {key: record for key, record in self._discovery.items() if key != self._conflicted_gateway.upper()}
                gateway, count = self._gateway_child_count(self._startup_topology)
                self._startup_multiple = gateway if count > 1 else None
                self._conflicted_gateway = None
                self._coordinator_seen = bool(gateway)
                self._last_solar_serial = next((inv.serial for inv in status.inverters if not inv.primary), None) if not gateway else None
                self._awaiting_plant_status = False
                self._discovery_dirty = True
            elif old is None:
                return False
            elif not isinstance(nodes, list) or not nodes:
                # No usable fragment since restart. Only a positive count
                # belonging to this Gateway can distinguish it from a removal.
                if self._startup_multiple != old.serial:
                    return False
            elif not any(isinstance(node, dict) and node.get("id") == old.serial for node in nodes):
                # A queued status for hardware absent from the replacement
                # fragment cannot supersede the existing stop-only route.
                return False
            # A count of two can itself be partial when a peer goes dark.
            # Without a known multi-battery Gateway, require an actual
            # election among peers before accepting it during a conflict.
            # A stale peer can still be listed, including while the child count is unknown.
            uncertain = False
            if self._conflicted_gateway and self._startup_multiple != self._conflicted_gateway:
                uncertain = len(status.inverters) < 3
                for node in nodes if isinstance(nodes, list) else ():
                    attrs = node.get("attributes") if isinstance(node, dict) else None
                    if isinstance(attrs, dict) and (attrs.get("stale") or (node.get("id") == self._conflicted_gateway and attrs.get("configuredChildren") == 0)):
                        uncertain = True
                        break
            if uncertain and len(status.inverters) == 1:
                return False
            if uncertain or (self._awaiting_plant_status and (len(status.inverters) < 2 or status.dongle_count != len(status.inverters))):
                if not (status.device_id == self.gateway_device_id and old.active and old.connected and old.primary and sum(inv.primary for inv in status.inverters) == 1):
                    return False
        elif self._awaiting_plant_status and (len(status.inverters) < 3 or status.dongle_count != len(status.inverters)):
            return False
        all_inverters = list(status.inverters)

        # With gateway_inverter_serial set, a listed inverter the hub has reported before is
        # part of the site even when this status leaves it out (#5471). The records are brought
        # up to date here as well as in _process_telemetry(), for a caller that comes straight here.
        self._update_discovery(status)
        serial_set = self._listed_serials()
        reported = set(inv.serial.upper() for inv in all_inverters)
        # Keep absent listed meters for their zero readings and for sunrise. They
        # must not count as extra batteries behind the Gateway.
        stored_solar = set()
        if serial_set:
            for key, record in sorted(self._discovery.items()):
                if key not in reported:
                    all_inverters.append(self._stored_unit(record))
                    if self._stored_solar(record):
                        stored_solar.add(record["serial"])

        if not all_inverters:
            self.log("Error: GatewayMQTT: no inverters in gateway status")
            return False
        # Classify discovered units and route control per GivTCP / GE-Cloud. Neither a
        # GivEnergy Gateway (INVERTER_TYPE_GIVENERGY_GATEWAY) nor a Plant EMS
        # (INVERTER_TYPE_GIVENERGY_EMS) is itself a battery inverter — they are
        # coordinators with no usable charge window of their own. The battery inverters
        # (AIO / AC / AC3 / hybrid / HV — all reported as INVERTER_TYPE_GIVENERGY) are
        # the controllable units. Control-target priority mirrors GivTCP:
        #   * Plant EMS present     -> control the EMS (it manages all inverters)
        #   * Gateway + >=2 AIOs    -> control the Gateway (it coordinates the parallel AIOs)
        #   * Gateway + 1 AIO / none-> control the AIO(s) directly
        # Selection is by type/count and slots are bound by serial below, so a
        # re-discovery that reorders the units never changes which unit is controlled.
        # (The 2026-06-04 incident bound the Gateway as "inverter 0" — which has no
        # charge window — and broke control after an NVS wipe re-ordered discovery.)
        ems_units = [inv for inv in all_inverters if inv.type == pb.INVERTER_TYPE_GIVENERGY_EMS]
        gateway_units = [inv for inv in all_inverters if inv.type == pb.INVERTER_TYPE_GIVENERGY_GATEWAY]
        candidate_aios = [inv for inv in all_inverters if inv.type not in GATEWAY_COORDINATOR_TYPES]

        # Filter AIOs to primary units with battery data for planning.
        any_primary = any(inv.primary for inv in candidate_aios)
        if any_primary:
            aios = [inv for inv in candidate_aios if inv.primary and inv.battery.ByteSize() > 0]
            if not aios:
                # All primary AIOs lack battery — fall back to any with battery
                aios = [inv for inv in candidate_aios if inv.battery.capacity_wh > 0]
        else:
            # Old firmware: no primary flags, use all with battery data
            aios = [inv for inv in candidate_aios if inv.battery.ByteSize() > 0]

        pv_only = []
        pv_only_counted = True
        # A Gateway coordinates when two or more AIOs sit behind it. Every AIO the hub lists
        # counts, whether or not it is reading it: one the hub has lost is still behind the
        # Gateway, and on such a plant the remaining AIO refuses its own charge-enable write.
        # Counting only the AIOs reporting battery data sent a two-AIO plant that lost one to
        # direct AIO control, and with a list naming only the Gateway left nothing to bind.
        single = self._gateway_single_battery(status)
        incomplete = status.dongle_count >= 3 and status.dongle_count > len(status.inverters)
        # An omitted peer alone tells us nothing about how many batteries there
        # are. Keep a previously elected coordinator or a positive Hub election.
        # With no election the Hub marks every reported unit primary, even a lone Gateway.
        coordinated = any(inv.serial in self._inverter_slot_serials or inv.serial.upper() in serial_set or (len(status.inverters) > 1 and inv.primary and not any_primary) for inv in gateway_units)
        confirmed = self._conflicted_gateway is not None or any(inv.serial == self._startup_multiple for inv in gateway_units)
        gateway_coordinates = confirmed or len(candidate_aios) - len(stored_solar) > 1 or (incomplete and coordinated)
        if single:
            if len(status.inverters) == 3:
                solar = next(inv.serial for inv in status.inverters if inv.type == pb.INVERTER_TYPE_GIVENERGY and inv.serial != single)
                self._active_plant = gateway_units[0].serial, single, solar
                if self._displaced_plant:
                    # The Hub now has a complete, positive election. The old
                    # identities must not override this one on the next boot.
                    self._displaced_plant = None
                    self._discovery_dirty = True
            solar = self._active_plant[2]
            self._last_solar_serial = solar
            units = {inv.serial: inv for inv in status.inverters}
            battery = self._discovery_unit(single, units)
            aios = [battery] if battery is not None else []
            # Per-inverter watts add up. Daily counters are opt-in because
            # the AIO's counter may already include the separate solar unit.
            peer = self._discovery_unit(solar, units)
            if peer is not None and (not serial_set or solar.upper() in serial_set):
                pv_only = [peer]
            pv_only_counted = solar.upper() in serial_set
            gateway_coordinates = False
        elif serial_set:
            # gateway_inverter_serial wins: every listed inverter the hub has discovered is
            # used, by its discovery record and not by what the hub reports for it right now.
            # Judging a listed inverter on its start-up telemetry dropped one the hub could
            # not read until the next restart (#5471). One with no battery is a PV source only.
            aios = [inv for inv in candidate_aios if self._discovery.get(inv.serial.upper(), {}).get("battery")]
            pv_only = [inv for inv in candidate_aios if inv.serial.upper() in self._discovery and (not self._discovery[inv.serial.upper()].get("battery") or self._excluded_solar(inv))]
        elif aios and not self._has_coordinator(all_inverters):
            # No serial list: a battery-less inverter the hub reads alongside the battery
            # inverter(s), with no Gateway or Plant EMS on the site, is a PV-only inverter
            # (an AC-coupled PV inverter, or a hybrid with no battery fitted). The hub does not
            # elect one primary, so it used to be dropped and its generation missed.
            # Behind a coordinator the battery-less units are AIOs whose readings the
            # coordinator already carries, so they stay out.
            pv_only = self._auto_pv_only(candidate_aios, aios)
            # Only its pv_power is counted. Each inverter's pv_power is its own panels, but on
            # some sites the battery inverter's pv_today already includes the PV inverter's
            # generation, and adding its counter would count it twice in the day's PV and in
            # an integrated load. So the day's PV (and the PV calibration that reads it) is
            # unchanged; a site where it misses the PV inverter needs gateway_inverter_serial.
            pv_only_counted = False

        if not single:
            # Never promote a known solar peer because the count fell as well.
            # An unelected peer reporting only a nominal capacity on a partial
            # Gateway plant is ambiguous until the Hub supplies a usable role.
            aios = [inv for inv in aios if not self._excluded_solar(inv)]
            # A returning scanner-labelled meter can be the only visible
            # peer, even alongside a Gateway. A nominal HR55 rating and
            # default primary flags do not identify a battery.
            if not serial_set and not ems_units:
                aios = [inv for inv in aios if not self._unproven_peer(inv)]
            if incomplete and gateway_units and not any_primary:
                aios = [inv for inv in aios if self._solar_has_battery(inv) or inv.serial in self._inverter_slot_serials or inv.serial.upper() in serial_set]
            self._active_plant = None
        if ems_units:
            # A Plant EMS is the single control point for the whole system.
            inverters = ems_units[:1]
        elif gateway_units and gateway_coordinates:
            # Multiple AIOs behind a Gateway: the Gateway is the single control point.
            # NOTE: control commands are addressed to the Gateway/EMS serial — the firmware
            # must fan these out to the AIOs (tracked separately in command_handler.cpp).
            inverters = gateway_units[:1]
        elif aios:
            inverters = aios
        elif serial_set and not any(inv.serial.upper() in serial_set for inv in all_inverters):
            # A serial list naming none of the inverters, reported below
            inverters = []
        else:
            # A retained startup frame can contain the discovered inverter list before
            # battery telemetry has been populated.  Treating every discovered unit as
            # a last-resort control target makes a PV-only inverter writable and the
            # decision then stays sticky because its serial is not new on later frames.
            # Keep auto-config incomplete so _needs_reconfigure() retries when the next
            # status supplies enough capability data to identify a battery inverter.
            available = [inv.serial for inv in candidate_aios]
            self.log(f"Warn: GatewayMQTT: no battery-capable inverter telemetry yet (discovered serials: {available}); auto-config deferred")
            self._suffix_to_serial = {}
            self._inverter_slot_serials = []
            self._pv_only_serials = self._pv_only_counters = ()
            self._auto_configured = False
            return False

        # Apply serial filter if configured. A no-match is an error — configuring the
        # wrong inverter set is worse than not configuring at all. Leave _auto_configured
        # False so the run loop stays blocked and we retry on the next telemetry.
        if serial_set:
            filtered = [inv for inv in inverters if inv.serial.upper() in serial_set]
            if filtered:
                inverters = filtered
            else:
                available = [inv.serial for inv in (inverters or all_inverters)]
                self.log(f"Error: GatewayMQTT: gateway_inverter_serial filter {self.gateway_inverter_serial} matched no inverters" f" (available serials: {available}); auto-config aborted — will retry on next telemetry")
                # Entity events can still arrive for the previous configuration.
                self._suffix_to_serial = {}
                self._inverter_slot_serials = []
                self._pv_only_serials = self._pv_only_counters = ()
                self._auto_configured = False
                return False

        # Bind PredBat inverter slots to a stable key (serial), not discovery order, so
        # a given physical inverter always maps to the same slot/entities across a
        # re-discovery (NVS wipe, gateway reboot, repair). PredBat core is positional;
        # sorting by serial makes the slot index a deterministic function of identity.
        inverters = sorted(inverters, key=lambda inv: inv.serial)
        pv_only = sorted(pv_only, key=lambda inv: inv.serial)

        num_inverters = len(inverters)
        self._inverter_slot_serials = [inv.serial for inv in inverters]
        # A subsequent partial status may omit the Gateway. Its command
        # route is still live until this binding is withdrawn or replaced.
        self._bound_gateway_serial = next((inv.serial for inv in inverters if inv.type == pb.INVERTER_TYPE_GIVENERGY_GATEWAY), None)
        self._pv_only_serials = tuple(inv.serial for inv in pv_only)
        self._pv_only_counters = self._pv_only_serials if pv_only_counted else ()
        self.log(f"Info: GatewayMQTT: auto-config: {num_inverters} primary inverter(s) of {len(all_inverters)} total")

        # A failed serial filter must not re-enable the retired AIO on a partial report.
        self._awaiting_plant_status = False
        self._retired_aio = None
        self._suffix_to_serial = {_serial_suffix(inv.serial): inv.serial for inv in inverters}
        slots_without_capacity = []
        for inv in inverters:
            if not (inv.battery.capacity_wh > 0 or self._discovery.get(inv.serial.upper(), {}).get("capacity_wh")):
                slots_without_capacity.append(inv.serial)
                self.log(f"Warn: GatewayMQTT: inverter {inv.serial} has no battery capacity, setting to None for automatic discovery")
        self._slots_without_capacity = frozenset(slots_without_capacity)
        if pv_only:
            self.log(f"Info: GatewayMQTT: inverter(s) {list(self._pv_only_serials)} have no battery — configured as PV only")
        # Inverters sharing one grid CT clamp each report the same grid and load reading (see _legacy_bindings())
        if self.gateway_shared_ct and num_inverters > 1:
            self.log("Info: GatewayMQTT: Multiple inverters sharing a single CT clamp (gateway_shared_ct) — using first inverter only for grid and load measurements")
        return True

    def _legacy_bindings(self):
        """What the previous automatic configuration bound for the chosen units: {setting: value}. Pure - writes nothing, logs nothing.

        Kept so check_automatic_config() can compare the discovery configuration against it, as GE Cloud and GivTCP keep
        theirs; to be removed once discovery is trusted. Covers inverter_type, num_inverters, every binding setting the
        hub wrote (None for the ones it has no entity for) and battery_temperature_history. The settings that are not
        bindings (givtcp_rest, ge_cloud_data, ge_cloud_direct, the EV charger's) are not in it. {} until _choose_units()
        has chosen the units.
        """
        status = self._last_status
        if status is None or not self._inverter_slot_serials:
            return {}
        units = {inv.serial: inv for inv in status.inverters}
        inverters = [self._discovery_unit(serial, units) for serial in self._inverter_slot_serials]
        num_inverters = len(inverters)
        bases = [f"{self.prefix}_gateway_{inv.serial[-6:].lower()}" for inv in inverters]

        def per_inverter(domain, leaf):
            """One entity per driven unit, in slot order."""
            return [f"{domain}.{base}_{leaf}" for base in bases]

        bound = {"inverter_type": ["GWMQTT"] * num_inverters, "num_inverters": num_inverters}
        bound["soc_percent"] = per_inverter("sensor", "soc")
        bound["soc_max"] = [f"sensor.{base}_battery_capacity" if inv.battery.capacity_wh > 0 or self._discovery.get(inv.serial.upper(), {}).get("capacity_wh") else None for inv, base in zip(inverters, bases)]
        bound["battery_power"] = per_inverter("sensor", "battery_power")
        # A listed inverter with no battery is a PV source and nothing else: it has no slot, so it is never written to,
        # and its generation is counted through the entries past num_inverters in pv_power and pv_today, which Predbat sums
        pv_only_bases = [f"{self.prefix}_gateway_{_serial_suffix(serial)}" for serial in self._pv_only_serials]
        bound["pv_power"] = per_inverter("sensor", "pv_power") + [f"sensor.{base}_pv_power" for base in pv_only_bases]
        grid_power = per_inverter("sensor", "grid_power")
        load_power = per_inverter("sensor", "load_power")
        # Inverters sharing one grid CT clamp each report the same grid and load reading, so they must not be summed.
        # Same "single source + zeros" pattern as gecloud.py's ge_cloud_automatic_shared_ct.
        if self.gateway_shared_ct and num_inverters > 1:
            grid_power = grid_power[:1] + [0 for _ in range(num_inverters - 1)]
            load_power = load_power[:1] + [0 for _ in range(num_inverters - 1)]
        bound["grid_power"] = grid_power
        bound["load_power"] = load_power
        bound["charge_rate"] = per_inverter("number", "charge_rate")
        bound["discharge_rate"] = per_inverter("number", "discharge_rate")
        bound["reserve"] = per_inverter("number", "reserve_soc")
        bound["charge_limit"] = per_inverter("number", "target_soc")
        bound["battery_temperature"] = per_inverter("sensor", "battery_temperature")
        bound["charge_start_time"] = per_inverter("select", "charge_slot1_start")
        bound["charge_end_time"] = per_inverter("select", "charge_slot1_end")
        bound["discharge_start_time"] = per_inverter("select", "discharge_slot1_start")
        bound["discharge_end_time"] = per_inverter("select", "discharge_slot1_end")
        bound["scheduled_charge_enable"] = per_inverter("switch", "charge_enabled")
        bound["scheduled_discharge_enable"] = per_inverter("switch", "discharge_enabled")
        bound["schedule_write_button"] = per_inverter("switch", "schedule_write")
        bound["export_limit"] = per_inverter("sensor", "export_limit_w")
        bound["inverter_limit"] = per_inverter("sensor", "inverter_rate_max")

        # Energy counters. PV is measured by each inverter itself, so every inverter's counter is bound and Predbat sums
        # them. Import, export and load are the same when each inverter has its own clamp. Only the first inverter's are
        # bound where they describe the whole site once: on one shared clamp (gateway_shared_ct), and when
        # _update_integrated_energy() fills them in (gateway_integrate_power).
        pv_today_bases = [f"{self.prefix}_gateway_{_serial_suffix(serial)}" for serial in self._pv_only_counters]
        site_bases = bases[:1] if self.gateway_shared_ct or self.gateway_integrate_power else bases
        bound["pv_today"] = [f"sensor.{base}_pv_today" for base in bases + pv_today_bases]
        bound["import_today"] = [f"sensor.{base}_import_today" for base in site_bases]
        bound["export_today"] = [f"sensor.{base}_export_today" for base in site_bases]
        bound["load_today"] = [f"sensor.{base}_load_today" for base in site_bases]

        # Battery health (first inverter)
        bound["battery_temperature_history"] = f"sensor.{bases[0]}_battery_temperature"

        # Per-inverter: inverter.py reads these at index=self.id, so each needs one entry per inverter
        bound["battery_scaling"] = per_inverter("sensor", "battery_dod")
        bound["battery_rate_max"] = per_inverter("sensor", "battery_rate_max")
        # Clock drift detection — uses GatewayStatus.timestamp
        bound["inverter_time"] = per_inverter("sensor", "inverter_time")

        # Unsupported features are None. The Hub manages idle (demand) time itself. On an EMS the discharge slot selects
        # are the export slot, so binding idle time to them overwrote the export window.
        for setting in ("idle_start_time", "idle_end_time", "charge_rate_percent", "discharge_rate_percent", "pause_mode", "pause_start_time", "pause_end_time", "discharge_target_soc"):
            bound[setting] = None
        return bound

    def check_automatic_config(self, slots):
        """Compare _legacy_bindings() with live args at the slots discovery gave the hub's units; log and return one line per unexpected difference.

        Called by the coordinator after a configure pass that wrote one of this component's slots. Each driven unit is
        found by its device_id (gateway:{serial}) in discovery_slot_map(), so slot order does not matter (slots, the
        coordinator's per-record list, is accepted for the interface and not needed). A unit on the coordinator's standby
        list is skipped, and while any is, so are the site and summed settings: the source driving it binds those. A site
        setting is not compared either while another source's discovered unit holds a lower slot than the hub's first unit, since
        the coordinator takes it from that unit's record. Legacy
        entry n is compared with args at unit n's slot (a setting the old code set to None as None at each of the hub's slots);
        SUMMED_SETTINGS as totals (each legacy entity present, in any order); SITE_SETTINGS and other scalars directly; num_inverters not at all. A difference where apps.yaml gives the slot
        a value (or one single value for every slot) is the user's value kept, and one on a GATEWAY_KNOWN_DIFFERENCES key
        is known: both Info. Any other is a Warn line, returned. Each distinct line is logged once per process.

        Threading contract, as GE Cloud's and GivTCP's: synchronous, no I/O, takes no lock of its own, never calls
        refresh_discovery() or allow_automatic_config(), changes no configuration and no health, and never raises - a
        failure is one Info line and gives [].
        """
        try:
            return self._check_automatic_config()
        except Exception as e:
            self._log_check_once("Info: GatewayMQTT: could not compare the discovery configuration with the previous automatic configuration: {}".format(e))
            return []

    def _log_check_once(self, line):
        """Log one check_automatic_config() line the first time it is seen in this process."""
        if line not in self._automatic_check_logged:
            self._automatic_check_logged = self._automatic_check_logged | {line}
            self.log(line)

    def _check_automatic_config(self):
        """The body of check_automatic_config(), which catches anything it raises."""
        legacy = self._legacy_bindings()
        if not legacy:
            return []
        slot_of = self.discovery_slot_map()
        standby = {entry.get("device_id") for entry in self.discovery_standby()}
        slots = {}
        for n, serial in enumerate(self._inverter_slot_serials):
            device_id = "gateway:{}".format(serial)
            if device_id in slot_of:
                slots[n] = slot_of[device_id]
        any_standby = any("gateway:{}".format(serial) in standby for serial in self._inverter_slot_serials)
        # The coordinator takes a site setting from the lowest discovered slot whose record carries it, so the hub's own
        # (from its first unit) is only expected when no other source's discovered unit sits in a lower slot
        first_slot = slot_of.get("gateway:{}".format(self._inverter_slot_serials[0]))
        site_elsewhere = first_slot is None or any(slot < first_slot for device_id, slot in slot_of.items() if not str(device_id).startswith("gateway:"))
        args = self.base.args
        warnings = []
        known = []

        def differs(setting, where, actual, expected, slot=None):
            """Classify and log one difference."""
            reason = GATEWAY_KNOWN_DIFFERENCES.get(setting)
            user_value = self.apps_yaml_value(setting)
            if reason is None and user_value is not None and (not isinstance(user_value, (list, tuple)) or (slot is not None and slot_value(user_value, slot) is not None)):
                reason = "the user's apps.yaml value for the slot is kept"
            if reason is not None:
                known.append(setting)
                self._log_check_once("Info: GatewayMQTT: discovery differs on {} ({}): {} is {}, the previous automatic configuration would set {}".format(setting, reason, where, actual, expected))
            else:
                line = "Warn: GatewayMQTT: discovery set {} to {}, the previous automatic configuration would set {}".format(where, actual, expected)
                warnings.append(line)
                self._log_check_once(line)

        for setting, value in legacy.items():
            if setting == "num_inverters":
                continue
            live = args.get(setting)
            if any_standby and (setting in SITE_SETTINGS or setting in SUMMED_SETTINGS):
                continue
            if setting in SITE_SETTINGS and site_elsewhere:
                continue
            if setting in SITE_SETTINGS or (not isinstance(value, list) and value is not None):
                if live != value:
                    differs(setting, setting, live, value)
            elif value is None:
                # Set to None for every unit: only the hub's own slots are compared, so a hand-configured slot's entry is not a difference
                for n, slot in sorted(slots.items()):
                    if slot_value(live, slot) is not None:
                        differs(setting, "{}[{}]".format(setting, slot), slot_value(live, slot), None, slot=slot)
            elif setting in SUMMED_SETTINGS:
                # Totals: each entity the old configuration summed is summed now, wherever it sits in the list
                live_entries = list(live) if isinstance(live, (list, tuple)) else ([] if live is None else [live])
                if not all(entry in live_entries for entry in value if entry is not None):
                    differs(setting, setting, live, value, slot=min(slots.values()) if slots else None)
            else:
                for n, slot in sorted(slots.items()):
                    expected = slot_value(value, n)
                    if slot_value(live, slot) != expected:
                        differs(setting, "{}[{}]".format(setting, slot), slot_value(live, slot), expected, slot=slot)

        if not warnings:
            self._log_check_once("GatewayMQTT: discovery configuration matches the previous automatic configuration{}".format(" apart from {} known difference(s)".format(len(set(known))) if known else ""))
        return warnings

    def _register_ev_car(self, status):
        """Choose the OCPP EV charger PredBat plans for and hand it to the discovery coordinator as a car.

        The coordinator writes the ``car_charging_*`` settings and num_cars from the report
        ``automatic_config()`` has just filed (``_discovery_ev_records()``), alongside every other
        integration's chargers and over any value of the user's, except that num_cars is only raised.
        Gated behind ``gateway_evc_automatic``; does nothing when no EV charger is present in telemetry.
        Battery size, target SoC and ready-time have no source from the charger and are left to the
        existing ``car_charging_battery_size`` / ``car_charging_limit`` settings. The charge rate is
        written later (``_write_ev_charge_rate()``).

        Args:
            status: A decoded GatewayStatus protobuf message.
        """
        if not self.gateway_evc_automatic:
            return

        # Prefer a connected charger. Gateway firmware now reports known-but-offline
        # chargers with connected=false (previously it omitted them entirely), so
        # slot 0 can be a stale entry — registering that as the car would wire
        # car_charging_* to a charger that is not there. Fall back to the first
        # entry so a charger that is merely offline right now still registers.
        chargers = list(status.ev_chargers)
        if not chargers:
            return
        order = list(dict.fromkeys(self._ev_discovery_id(c) for c in chargers))
        new = {c.charge_point_id for c in chargers if c.charge_point_id} - self._configured_ev_chargers - {self._ev_control_cp_id}
        if self._ev_device_id and self._ev_rate_kw is None and not new:
            # Taken back (_take_back_ev_charger()) and not registered by this instance yet. A restart alone must not move its car
            # to another charger that was there before, so it is this one, or none until it is seen
            chargers = [c for c in chargers if self._ev_discovery_id(c) == self._ev_device_id]
            if not chargers:
                return

        # Every charger is reported, but only one is a car; multi-charger support needs work
        ev = next((c for c in chargers if c.connected), chargers[0])
        # gateway_evc_control drives this charger and no other, so it enforces the plan made for it
        self._ev_control_cp_id = ev.charge_point_id or None
        self._ev_device_id = self._ev_discovery_id(ev)
        self._ev_place = order.index(self._ev_device_id)
        self._ev_rate_kw = self._ev_charge_rate_kw(ev)
        if self.allow_automatic_charger_config(device_ids=(self._ev_device_id,)):
            self.log(f"Info: GatewayMQTT: registered EV charger '{ev.charge_point_id or 'unknown'}' as a car")
        elif not self._ev_unavailable_warned:
            self._ev_unavailable_warned = True
            self.log("Warn: GatewayMQTT: automatic configuration needs the discovery coordinator, which is not available - no charger is configured")
        # Drops the charger chosen before, if this is another. After the opt-in, so the coordinator never has a report without
        # the charger it was told to use, which would move the chargers after it down a number and back
        self.refresh_discovery()

    async def _publish_predbat_data(self):
        """Publish price/timeline data to the gateway device for display.

        Reads PredBat entities (rates, cost_today, ppkwh_today, plan_html raw)
        and publishes JSON to predbat/devices/{device_id}/predbat_data.
        """
        try:
            # Current price from rates entity (current half-hour import rate)
            current_price = float(self.get_state_wrapper(self.prefix + ".rates") or 0)
            cost_today = self.get_state_wrapper(self.prefix + ".cost_today")
            avg_price = self.get_state_wrapper(self.prefix + ".ppkwh_today")

            timeline = [TIMELINE_IDLE] * 12  # 12 x 30-min slots, default idle
            timeline_sub = [TIMELINE_SUB_NONE] * 12  # Per-slot hold/freeze modifier for timeline
            block_soc = []  # SOC % values for current plan block only
            block_state_name = ""  # Current block state for display label

            # Build timeline and extract current block SOC from plan JSON rows
            plan_raw = self.get_state_wrapper(self.prefix + ".plan_html", attribute="raw")
            if plan_raw and isinstance(plan_raw, dict) and "rows" in plan_raw:
                rows = plan_raw["rows"]
                now = datetime.datetime.now(self.local_tz)

                slot_idx = 0
                for row in rows:
                    try:
                        row_time = strptime_aware(row.get("time", ""), "%Y-%m-%dT%H:%M:%S%z")
                    except (ValueError, TypeError):
                        continue

                    if row_time < now - datetime.timedelta(minutes=30):
                        continue

                    state = row.get("state", "")
                    code, sub = timeline_slot_codes(state, row.get("pv_forecast", 0))

                    if slot_idx < 12:
                        timeline[slot_idx] = code
                        timeline_sub[slot_idx] = sub

                    if slot_idx == 0:
                        block_state_name = state

                    if slot_idx < 24:
                        try:
                            block_soc.append(int(float(row.get("soc_percent", 0) or 0)))
                        except (ValueError, TypeError):
                            # One bad row must not drop the whole publish - repeat the previous SoC so the sparkline has no false dip
                            block_soc.append(block_soc[-1] if block_soc else 0)

                    slot_idx += 1

                # Ensure at least 2 points so sparkline renderers have a valid range
                if len(block_soc) == 1:
                    block_soc.append(block_soc[0])

            # Build payload
            saving_start_date = self.get_state_wrapper(self.prefix + ".savings_total_predbat", attribute="start_date")
            saving_total = self.get_state_wrapper(self.prefix + ".savings_total_predbat") or 0
            saving_yesterday = self.get_state_wrapper(self.prefix + ".savings_yesterday_predbat") or 0
            predbat_status = self.get_state_wrapper(self.prefix + ".status") or "Unknown"
            predbat_status_detail = self.get_state_wrapper(self.prefix + ".status", attribute="detail") or ""
            if "error" in predbat_status.lower():
                # Remove long complex text
                predbat_status_detail = predbat_status
                predbat_status = "Server Error"
            if "warn" in predbat_status.lower():
                predbat_status_detail = predbat_status
                predbat_status = "Server warning"

            try:
                saving_total = float(saving_total) / 100.0  # pence → pounds
                saving_yesterday = float(saving_yesterday) / 100.0  # pence → pounds
            except ValueError:
                saving_total = 0
                saving_yesterday = 0
            total_days_of_savings = 1
            if saving_start_date:
                try:
                    start_date = datetime.datetime.strptime(saving_start_date, "%Y-%m-%d").date()
                    total_days_of_savings = max((datetime.date.today() - start_date).days, 1)
                except ValueError:
                    pass
            saving_month_average = round(float(saving_total) * 365 / 12 / total_days_of_savings, 2)

            # Marginal cost matrix — "what does an extra 1/2/4/8 kWh of load cost
            # me right now and in each of the next 6 two-hour windows?". Computed
            # by the Marginal mixin via what-if prediction runs. Used by the
            # gateway's appliance RAG to pick a colour that actually reflects the
            # cost of running the dryer/EV/etc, rather than inferring from slot
            # categories alone.
            rate_anchors = extract_rate_anchors(
                self.get_state_wrapper("sensor." + self.prefix + "_marginal_energy_costs", attribute="rate_min"),
                self.get_state_wrapper("sensor." + self.prefix + "_marginal_energy_costs", attribute="rate_max"),
                self.get_state_wrapper("sensor." + self.prefix + "_marginal_energy_costs", attribute="import_rate_base"),
                self.get_state_wrapper("sensor." + self.prefix + "_marginal_energy_costs", attribute="export_rate_base"),
            )
            marginal_costs = []
            marginal_time_labels = []
            try:
                matrix = self.get_state_wrapper("sensor." + self.prefix + "_marginal_energy_costs", attribute="matrix")
                if isinstance(matrix, dict) and matrix:
                    # Canonical level order matches MARGINAL_EXTRA_KWH_LEVELS in marginal.py.
                    # Keys are integers when the HA state cache holds the dict directly;
                    # defensive fallback to the string form covers any JSON-round-tripped path.
                    levels = [1, 2, 4, 8]
                    # Determine the column shape first from the first non-empty row, then
                    # build all rows against that fixed set of labels so the matrix stays
                    # rectangular even when lower levels are missing.
                    time_labels = []
                    for lvl in levels:
                        row = matrix.get(lvl) or matrix.get(str(lvl)) or {}
                        if isinstance(row, dict) and row:
                            time_labels = list(row.keys())
                            break

                    # Only publish once we have something meaningful.
                    if time_labels:
                        tmp_costs = []
                        for lvl in levels:
                            row = matrix.get(lvl) or matrix.get(str(lvl)) or {}
                            if not isinstance(row, dict):
                                row = {}
                            # Missing rows or columns are padded with 0 rather than dropped.
                            tmp_costs.append([round(float(row.get(tl, 0) or 0), 2) for tl in time_labels])

                        marginal_time_labels = time_labels
                        marginal_costs = tmp_costs
            except (TypeError, ValueError, AttributeError, KeyError) as exc:
                self.log(f"Warn: GatewayMQTT: failed to read marginal costs: {exc}")
                marginal_costs = []
                marginal_time_labels = []

            payload = {
                "current_price": round(float(current_price), 1),
                "avg_price": round(float(avg_price or 0), 1),
                "total_cost": round(float(cost_today or 0) / 100.0, 2),  # pence → pounds
                "timeline": timeline,
                "timeline_sub": timeline_sub,
                "block_soc": block_soc,
                "block_state": block_state_name,
                "savings_yesterday": saving_yesterday,
                "savings_total": saving_total,
                "savings_total_days": total_days_of_savings,
                "savings_month_average": saving_month_average,
                "predbat_status": predbat_status,
                "predbat_status_detail": predbat_status_detail,
                "marginal_costs": marginal_costs,
                "marginal_time_labels": marginal_time_labels,
                "rate_min": (rate_anchors or {}).get("rate_min"),
                "rate_max": (rate_anchors or {}).get("rate_max"),
                "import_rate": (rate_anchors or {}).get("import_rate"),
                "export_rate": (rate_anchors or {}).get("export_rate"),
            }

            live_enabled = self.gateway_display_only and self.gateway_live_display
            if live_enabled:
                payload["live_display"] = live_display_payload(self.base, self.gateway_device_id, self.gateway_inverter_serial, int(self.wall_time()))
                if not self._live_display_binding()["enabled"]:
                    payload["live_display"] = {"v": 1, "enabled": True, "device_id": self.gateway_device_id, "available": False}
                # Bound existing optional strings/matrices too: predbat_data's
                # MQTT decoder receives a single chunk, not a reassembled blob.
                payload["predbat_status"] = truncate_utf8(payload["predbat_status"], 31)
                payload["predbat_status_detail"] = truncate_utf8(payload["predbat_status_detail"], 63)
                payload["block_state"] = truncate_utf8(payload["block_state"], 15)

            # Live readings need a heartbeat even at genuine zero/unchanged SOC.
            if payload == self._last_predbat_data and (not live_enabled or (self._last_live_display_publish and self.monotonic() - self._last_live_display_publish < 60)):
                return

            dedup_payload = dict(payload)
            payload["timestamp"] = int(self.wall_time())
            topic = f"{self._topic_base}/predbat_data"
            payload_json = json.dumps(payload, separators=(",", ":")) if live_enabled else json.dumps(payload)
            # Include UTF-8 topic bytes and a conservative MQTT header budget.
            if live_enabled and len(payload_json.encode()) + len(topic.encode()) + 16 > 1400:
                payload["marginal_costs"] = []
                payload["marginal_time_labels"] = []
                payload_json = json.dumps(payload, separators=(",", ":"))
                if len(payload_json.encode()) + len(topic.encode()) + 16 > 1400:
                    # Rebuilt every cycle while it stays too big: warn at most every 15 minutes.
                    now = self.monotonic()
                    if self._last_oversize_warn is None or now - self._last_oversize_warn >= 15 * 60:
                        self._last_oversize_warn = now
                        self.log("Warn: Live Hub display packet exceeds 1400-byte limit; not published")
                    return

            if not await self._publish_raw(topic, payload_json.encode(), retain=True):
                return  # not sent (disconnected or blocked): leave dedup so it goes out next time
            self._last_predbat_data = dedup_payload
            if live_enabled:
                self._last_live_display_publish = self.monotonic()
            self.log(f"Info: Published predbat_data: price={payload['current_price']}p avg={payload['avg_price']}p cost=£{payload['total_cost']}")

        except Exception as e:
            self.log(f"Warn: Failed to publish predbat_data: {e}")

    @writes
    async def _check_read_only_state(self):
        """Publish a set_read_only command whenever PredBat's read-only mode changes.

        Called on every run() cycle. Sends the current state once on startup (when
        _last_read_only is still None) and again on each subsequent transition, so the
        gateway firmware always knows whether PredBat is permitted to control the
        inverter. To guard against the gateway losing sync (the command is not retained,
        so a single missed message would leave it stale), the state is also re-sent at
        least every 30 minutes even when unchanged. The command is gateway-wide, so it
        carries no inverter serial. Gated only on an active MQTT connection — it does not
        depend on auto-config, so the state is established as early as possible.

        Enabling read-only is held back while the switch's handover reset is still pending (see
        _hold_read_only_for_reset), because the Hub rejects writes once it is read-only and the
        reset's safe-state writes would never land. Disabling is never held back. If a new handover
        reset is pending while the Hub is already read-only (the switch went off and on between two
        cycles, so no change was seen), read-only is first disabled to reopen the Hub, then held.
        """
        if not self._mqtt_connected:
            # Force a re-send after reconnect (command is not retained).
            self._last_read_only = None
            return
        read_only = bool(self.get_arg("set_read_only", False))
        reset_pending = getattr(self.base, "inverter_needs_reset_force", "") == "set_read_only"
        if not read_only or not reset_pending:
            self._read_only_held_since = None
        now = self.monotonic()
        if read_only and reset_pending and self._last_read_only and self._read_only_held_since is None:
            # The switch went off and on again between two cycles, so the Hub is still read-only from the
            # earlier enable and would reject the new handover reset's writes: reopen it, then hold as usual.
            await self.publish_command("set_read_only", enable=False)
            self._last_read_only = False
            self._last_read_only_sent_time = now
            self.log("Info: GatewayMQTT: set_read_only command sent (read_only=False) so the inverter can be reset to a safe state")
        changed = read_only != self._last_read_only
        stale = not self._last_read_only_sent_time or now - self._last_read_only_sent_time >= 30 * 60
        if not changed and not stale:
            return
        if read_only and self._hold_read_only_for_reset(now):
            return
        await self.publish_command("set_read_only", enable=read_only)
        self._last_read_only = read_only
        self._last_read_only_sent_time = now
        self.log(f"Info: GatewayMQTT: set_read_only command sent (read_only={read_only})")

    def _hold_read_only_for_reset(self, now):
        """True while enabling read-only on the Hub should wait for reset_inverter()'s safe-state writes.

        Turning the switch on arms inverter_needs_reset_force = "set_read_only", and reset_inverter()
        clears it once it has written the safe state at the next plan execution. Until then the Hub
        must stay writable. The wait is bounded by _READ_ONLY_HANDOVER_WAIT_SECONDS so a reset that
        never runs does not leave the Hub writable indefinitely: after that this returns False even
        though the reset is still pending.
        """
        if getattr(self.base, "inverter_needs_reset_force", "") != "set_read_only":
            self._read_only_held_since = None
            return False
        if self._read_only_held_since is None:
            self._read_only_held_since = now
            self.log("Info: GatewayMQTT: set_read_only held back until the inverter has been reset to a safe state")
        if now - self._read_only_held_since < _READ_ONLY_HANDOVER_WAIT_SECONDS:
            return True
        self.log(f"Warn: GatewayMQTT: inverter reset for read-only not done after {_READ_ONLY_HANDOVER_WAIT_SECONDS // 60} minutes, sending set_read_only anyway")
        return False

    def _check_read_only_mismatch(self, reported):
        """Warn when the gateway's enforced read-only state differs from what PredBat asked for.

        Observe-only: called from the telemetry path with the value the gateway reports in
        its status, and never sends a command. _last_read_only holds the value of the last
        set_read_only command PredBat published, so the two are directly comparable; it is
        None before the first send (and after a disconnect forces a re-send), in which case
        there is nothing to compare against yet.

        The status arrives every cycle, so the warning is latched and logged once per
        transition into disagreement, and the latch is cleared as soon as the two agree
        again — otherwise a stuck gateway would fill the log.
        """
        requested = self._last_read_only
        if requested is None or reported == requested:
            self._read_only_mismatch_logged = False
            return
        if not self._read_only_mismatch_logged:
            self.log(f"Warn: GatewayMQTT: gateway reports read_only={reported} but PredBat requested {requested}")
            self._read_only_mismatch_logged = True

    @writes
    async def _check_inverter_resets(self):
        """Send inverter_reset for each configured inverter not yet reset in control mode.

        Called on every run() cycle. Skips when is_alive() is False, auto-config has
        not yet run, or set_read_only is active. Each serial is reset at most once per
        process lifetime (tracked in _inverter_reset_done).
        """
        if self.get_arg("set_read_only", False):
            self._inverter_reset_done.clear()  # allow re-send if read-only is later disabled
            return
        if not self.is_alive() or not self._auto_configured:
            return
        for _suffix, serial in self._suffix_to_serial.items():
            if serial not in self._inverter_reset_done:
                await self.publish_command("inverter_reset", serial=serial)
                self._inverter_reset_done.add(serial)
                self.log(f"Info: GatewayMQTT: inverter_reset sent for inverter {serial}")

    def _slot_serials(self):
        """{PredBat inverter slot: hub serial} for the units the hub drives.

        The discovery coordinator places each unit's record (gateway:{serial}) in a slot and keeps it there, after any
        inverter configured by hand, so slot N is the serial its slot map gives - not the Nth of the sorted
        _inverter_slot_serials. Until a pass has given the hub's units a slot (or with no coordinator), slot N is the Nth
        chosen serial, as automatic_config() bound them before discovery configured the hub.
        """
        chosen = set(self._inverter_slot_serials)
        slot_of = {}
        try:
            slot_of = self.discovery_slot_map()
        except Exception:
            slot_of = {}
        placed = {slot: device_id[len("gateway:") :] for device_id, slot in slot_of.items() if isinstance(device_id, str) and device_id.startswith("gateway:") and device_id[len("gateway:") :] in chosen and isinstance(slot, int)}
        if placed:
            return placed
        return dict(enumerate(self._inverter_slot_serials))

    def _inverter_rate_caps(self):
        """Return {serial: (charge_w, discharge_w)} - the rate cap of each inverter the hub drives.

        The cap is the inverter's own battery_rate_max_charge / discharge, which is already
        limited by inverter_limit_charge / inverter_limit_discharge and battery_rate_max.

        Which serial an inverter is comes from the slot the discovery coordinator gave each hub
        unit (_slot_serials()). An inverter of another type has no hub slot
        and is left out, as is one whose limits PredBat has not read yet - a cap of 0 would
        tell the hub there is no cap.
        """
        inverters = getattr(self.base, "inverters", None)
        if not isinstance(inverters, (list, tuple)):
            return {}
        caps = {}
        serial_at = self._slot_serials()
        for inverter in inverters:
            slot = getattr(inverter, "id", None)
            if getattr(inverter, "inverter_type", None) != "GWMQTT" or not isinstance(slot, int) or slot not in serial_at:
                continue
            charge_cap_w = int(round((inverter.battery_rate_max_charge or 0) * MINUTE_WATT))
            discharge_cap_w = int(round((inverter.battery_rate_max_discharge or 0) * MINUTE_WATT))
            if charge_cap_w <= 0 or discharge_cap_w <= 0:
                continue
            caps[serial_at[slot]] = (charge_cap_w, discharge_cap_w)
        return caps

    def _driven_serials(self):
        """Return the sorted serials of the inverters PredBat drives through the hub.

        The discovery coordinator gives each hub unit a PredBat inverter slot (_slot_serials());
        an inverter of another type has no hub slot and is left out.
        """
        inverters = getattr(self.base, "inverters", None)
        if not isinstance(inverters, (list, tuple)):
            return []
        serials = set()
        serial_at = self._slot_serials()
        for inverter in inverters:
            slot = getattr(inverter, "id", None)
            if getattr(inverter, "inverter_type", None) != "GWMQTT" or not isinstance(slot, int) or slot not in serial_at:
                continue
            serial = serial_at[slot]
            if serial:
                serials.add(serial)
        return sorted(serials)

    @writes
    async def _check_commanded_serials(self):
        """Send set_commanded_serials: the set of inverters PredBat drives through the hub.

        The hub only acts on its own (running the cached plan when the cloud link is lost,
        restoring a safe state after a power cut) for inverters PredBat drives. Without this it
        learns them one control command at a time, so a hub that has been reset or replaced, or
        a newly fitted inverter, gets no such cover until PredBat next changes a setting on it.

        The declaration means "PredBat controls these inverters", not "PredBat is configured",
        so it is sent only in a control mode and never in Monitor mode. Control is judged from
        the mode alone - one attribute, written once per cycle - rather than from the control
        flags, which fetch.py rewrites one by one on another thread. PredBat starts in Monitor
        mode, so a half-loaded configuration only ever means "do not send yet". An empty
        declaration is never sent: nothing here may clear the hub's set.

        Nothing is sent in read-only mode (including a read-only hold during a VPP event),
        while the gateway is not online or alive, or before auto-config. Sent when the set
        changes, when the hub comes back online, and at least every 30 minutes, since the
        command is not retained.
        """
        if self.get_arg("set_read_only", False) or bool(getattr(self.base, "set_read_only", False)) or not self._gateway_online:
            self._commanded_serials_sent = None  # send afresh once control resumes
            return
        if not self.is_alive() or not self._auto_configured:
            return
        mode = getattr(self.base, "predbat_mode", None)
        if mode not in PREDBAT_MODE_OPTIONS or mode == PREDBAT_MODE_OPTIONS[PREDBAT_MODE_MONITOR]:
            self._commanded_serials_sent = None
            return
        inverters = getattr(self.base, "inverters", None)
        hub_inverters = [inv for inv in inverters if getattr(inv, "inverter_type", None) == "GWMQTT"] if isinstance(inverters, (list, tuple)) else []
        if len(hub_inverters) != len(self._slot_serials()):
            return  # PredBat's hub inverters and the hub's slots disagree mid-rebuild: a subset would drop units
        serials = self._driven_serials()
        if not serials:
            return  # no inverter bound to the hub yet
        now = self.monotonic()
        if serials == self._commanded_serials_sent and self._commanded_serials_sent_time and now - self._commanded_serials_sent_time < 30 * 60:
            return
        await self.publish_command("set_commanded_serials", serials=serials)
        self._commanded_serials_sent = serials
        self._commanded_serials_sent_time = now
        self.log(f"Info: GatewayMQTT: set_commanded_serials sent: {', '.join(serials)}")

    @writes
    async def _check_rate_caps(self):
        """Send set_rate_cap for each inverter whose charge/discharge rate cap the hub does not have yet.

        When the hub loses the cloud it runs the cached plan itself, and outside a charge or
        export window it has to choose a rate. Without this it only knows the inverter's rated
        power, which can be above the limit PredBat works to (predbat-gateway#424).

        Called on every run() cycle and gated like _check_inverter_resets(): nothing is sent in
        read-only mode, while the gateway is not alive, or before auto-config. Each inverter's
        cap is sent once, and again only if it changes, read-only mode is switched off, or the
        hub comes back online. The hub stores it, so it is not repeated with every plan.
        """
        if self.get_arg("set_read_only", False):
            self._rate_caps_sent.clear()  # re-send once read-only is later disabled
            return
        if not self._gateway_online:
            # The command is not retained, so one sent now would be lost. Forget what was
            # sent so a hub that comes back - possibly on new firmware, or with its stored
            # caps wiped - is told again.
            self._rate_caps_sent.clear()
            return
        if not self.is_alive() or not self._auto_configured:
            return
        for serial, caps in self._inverter_rate_caps().items():
            if self._rate_caps_sent.get(serial) == caps:
                continue
            if _serial_suffix(serial) in self._assumed_ratings:
                # The cap comes from a rating the inverter has not reported yet (see _rate_write_held)
                continue
            charge_cap_w, discharge_cap_w = caps
            await self.publish_command("set_rate_cap", serial=serial, charge_cap_w=charge_cap_w, discharge_cap_w=discharge_cap_w)
            self._rate_caps_sent[serial] = caps
            self.log(f"Info: GatewayMQTT: set_rate_cap sent for inverter {serial}: charge {charge_cap_w}W discharge {discharge_cap_w}W")

    def _plan_changed(self, plan_entries):
        """Check if the plan differs from the last published plan."""
        if self._last_published_plan is None:
            return True
        return plan_entries != self._last_published_plan

    @writes
    async def publish_plan(self, plan_entries, timezone_str):
        """Build and publish an ExecutionPlan protobuf to the gateway.

        Args:
            plan_entries: List of plan entry dicts.
            timezone_str: IANA timezone string (e.g. "Europe/London").
        """
        if self.gateway_display_only:
            return
        if not self._plan_changed(plan_entries):
            return  # No change, skip publish

        if not self._mqtt_connected:
            # Re-queue so the next run() cycle retries once reconnected. Crucially, none
            # of the publish state (version, timestamp, cached plan) is mutated here, so
            # the periodic re-publish gate stays armed and fires immediately on reconnect.
            self._pending_plan = (plan_entries, timezone_str)
            self.log("Warn: GatewayMQTT: Not connected — plan queued for next publish")
            return

        self._plan_version += 1
        data = self.build_execution_plan(plan_entries, plan_version=self._plan_version, timezone=timezone_str, timestamp=self.wall_time())
        self._last_plan_data = data
        self._last_plan_entries = plan_entries
        self._last_plan_timezone = timezone_str
        self._last_plan_publish_time = self.monotonic()

        self._debug_dump(f"TX execution plan v{self._plan_version}", raw=data, message_type=pb.ExecutionPlan)
        await self._publish_raw(self.topic_schedule, data, retain=True)
        self._last_published_plan = plan_entries
        self.log(f"Info: GatewayMQTT: Published execution plan v{self._plan_version} ({len(plan_entries)} entries)")

    @writes
    async def _republish_plan_if_stale(self):
        """Re-publish the last plan periodically so its embedded timestamp stays fresh.

        Called on every run() cycle. When more than _PLAN_REPUBLISH_INTERVAL has elapsed
        since the last publish, the plan protobuf is rebuilt (which stamps a fresh
        timestamp) and re-published. Rebuilding is essential: re-sending the cached bytes
        would carry the original timestamp, so the device would still treat the plan as
        stale. The version is left unchanged because the plan content has not changed.
        Gated on an active MQTT connection and a previously built plan.
        """
        if self._last_plan_entries is None or self._last_plan_timezone is None or not self._mqtt_connected:
            return
        if self._last_plan_publish_time and self.monotonic() - self._last_plan_publish_time <= _PLAN_REPUBLISH_INTERVAL:
            return
        data = self.build_execution_plan(self._last_plan_entries, plan_version=self._plan_version, timezone=self._last_plan_timezone, timestamp=self.wall_time())
        self._debug_dump("TX execution plan (re-publish)", raw=data, message_type=pb.ExecutionPlan)
        await self._publish_raw(self.topic_schedule, data, retain=True)
        self._last_plan_data = data
        self._last_plan_publish_time = self.monotonic()
        self.log("Info: GatewayMQTT: Re-published execution plan (refreshed timestamp)")

    def _next_command_id(self):
        """Allocate the next command id number (callers may be on different threads)."""
        with self._command_lock:
            self._command_id += 1
            return self._command_id

    @writes
    async def publish_command(self, command, command_id=None, **kwargs):
        """Build and publish a JSON command to the gateway.

        Args:
            command: Command name (set_charge_rate, set_reserve, etc.)
            command_id: Pre-allocated id number (from _next_command_id); allocated here when None.
            **kwargs: Command-specific fields (power_w, target_soc, etc.).

        Returns:
            True when the command was sent, False when it was not (not connected, display
            mode, or handed to the gateway's loop and not sent in time). Callers that track the
            command's ack re-send it when no ack arrives, so most of them need not check this.
        """
        if command_id is None:
            command_id = self._next_command_id()
        cmd_json = self.build_command(command, command_id=command_id, **kwargs)

        self.log("Info: GatewayMQTT: publish_command: command={}, payload={}".format(command, cmd_json))

        if not self._mqtt_connected:
            self.log(f"Warn: GatewayMQTT: Not connected — cannot publish command: {command}")
            return False
        if not await self._publish_raw(self.topic_command, cmd_json.encode("utf-8")):
            self.log(f"Warn: GatewayMQTT: Command {command} was not sent")
            return False
        self.log(f"Info: GatewayMQTT: Published command: {command} payload={cmd_json}")
        return True

    def _live_display_binding(self):
        """Validate only the server-issued binding for this selected display role."""
        # A screen turned off takes no feed: renewing the binding would keep the Hub
        # waiting for data that _publish_raw will never send.
        enabled = self.gateway_live_display is True and self.gateway_display_enabled is True
        return validated_binding(self.gateway_live_display_binding, self.gateway_device_id, self.gateway_inverter_serial, enabled)

    async def _publish_display_binding(self, force=False):
        """Publish whitelist-only display metadata, never general config or control.

        The existing raw publisher remains restricted to predbat_data in display
        mode. This private path constructs its topic and every payload field,
        validates presentation preferences, and cannot carry bus/control config.
        """
        if not self._mqtt_connected or self._mqtt_client is None:
            return
        if not re.fullmatch(r"pbgw_[a-f0-9]{12}", self.gateway_device_id) or self._topic_base != f"predbat/devices/{self.gateway_device_id}":
            return
        now = self.wall_time()  # goes in the payload; the duplicate window below runs on the monotonic clock
        visibility = visibility_payload(self.gateway_display_visibility, self.gateway_device_id, int(now))
        binding = {"live_display": self._live_display_binding()} if self.gateway_display_only else {}
        if visibility is not None:
            binding["display_visibility"] = visibility
        if not binding:
            return
        # Ignore refreshed timestamps for the 60s duplicate suppression.
        preference = {**binding}
        if visibility is not None:
            preference["display_visibility"] = {k: v for k, v in visibility.items() if k not in ("issued_at", "expires_at")}
        if not force and preference == self._last_live_binding and self._last_live_binding_publish and self.monotonic() - self._last_live_binding_publish < 60:
            return
        topic = f"{self._topic_base}/config"
        payload = json.dumps(binding, separators=(",", ":")).encode()
        if len(topic.encode()) + len(payload) + 16 > 1400:
            return
        try:
            sent = await self._publish_on_component_loop(topic, payload, retain=False)
        except Exception as error:
            self.log(f"Warn: GatewayMQTT: Display binding publish failed: {error}")
            return
        if not sent:
            return
        self._last_live_binding = preference
        self._last_live_binding_publish = self.monotonic()

    async def _publish_raw(self, topic, payload, retain=False):
        """Publish raw bytes to an MQTT topic.

        The publish runs on the gateway's own loop; see _publish_on_component_loop().

        Args:
            topic: MQTT topic string.
            payload: Bytes to publish.
            retain: Whether to set the retain flag.

        Returns:
            True when the message was handed to the client, False when it was
            blocked (display mode), dropped (not connected), or handed to the
            gateway's loop and not sent within _PUBLISH_HANDOVER_SECONDS.
        """
        if self.gateway_display_only and (not self.gateway_display_enabled or topic != f"{self._topic_base}/predbat_data"):
            self.log(f"Warn: GatewayMQTT: Display mode blocked publish to {topic}")
            return False
        if not (self._mqtt_client and self._mqtt_connected):
            return False

        return await self._publish_on_component_loop(topic, payload, retain=retain)

    async def _publish_on_component_loop(self, topic, payload, retain=False):
        """Publish on the event loop that owns self._mqtt_client, returning True once it is sent.

        Callers reached via ha.py::run_async() (every control write issued from the
        synchronous engine thread) run on a different, throwaway loop. Publishing
        directly from there binds aiomqtt's publish-confirmation Future to the wrong
        loop and stalls for the client's ~10s default timeout instead of completing
        near-instantly, so ComponentBase.on_component_loop() hands the publish over.
        On the owning loop (periodic publishes from run()) it is sent in place.

        Returns False when the handed-over publish was not sent within
        _PUBLISH_HANDOVER_SECONDS, or the gateway's loop stopped first. A publish
        that raises still raises here.
        """
        client = self._mqtt_client

        async def publish():
            """Send the message, reporting it as sent."""
            await client.publish(topic, payload, qos=1, retain=retain)
            return True

        return await self.on_component_loop(publish(), timeout=_PUBLISH_HANDOVER_SECONDS, what="GatewayMQTT publish to {}".format(topic))

    def _update_display_health(self):
        """Report optional display connectivity separately from the component loop's health."""
        online = self._mqtt_connected and self._gateway_online and self._last_telemetry_time > 0 and self.monotonic() - self._last_telemetry_time < _TELEMETRY_STALE_THRESHOLD
        self.dashboard_item(
            f"binary_sensor.{self.prefix}_gateway_display_online",
            state="on" if online else "off",
            attributes={"friendly_name": "PredBat Hub display online", "device_class": "connectivity"},
            app="gateway",
        )
        # A disconnected desk display cannot make the working inverter provider
        # fail its run or liveness probe. Components still checks the owning
        # thread and timestamp; a stopped component thread remains unhealthy.
        self.update_success_timestamp()

    def is_alive(self):
        """Check if the gateway component is alive and receiving data.

        Returns True when MQTT is connected AND either the gateway is
        offline (LWT says so — we're still connected, just no data) OR
        we've received telemetry within the last 2 minutes.

        In display mode only the component must be started: optional transport
        availability is reported separately by _update_display_health().

        Returns:
            bool: True if healthy, False otherwise.
        """
        if self.gateway_display_only:
            return self.api_started
        if not self._mqtt_connected:
            return False

        if not self._gateway_online:
            # Gateway is offline but we're connected to broker — that's OK here. How long it may stay
            # away is bounded by the components check, as only telemetry records a success
            return True

        # Gateway is online — check telemetry freshness
        if self._last_telemetry_time == 0:
            return False

        return (self.monotonic() - self._last_telemetry_time) < _TELEMETRY_STALE_THRESHOLD

    def get_error_count(self):
        """Return the cumulative error count (decode failures, MQTT disconnects, publish failures)."""
        return self._error_count

    def _serial_from_entity_id(self, entity_id):
        """Extract the full inverter serial from a gateway entity_id.

        Entity IDs follow the pattern {domain}.{prefix}_gateway_{suffix}_{attribute}
        e.g. select.predbat_gateway_30g499_charge_slot1_start
        where suffix is the last 6 chars of the inverter serial, lowercased.
        Returns the full serial string, or None if the suffix is not in the map.
        """
        marker = "_gateway_"
        idx = entity_id.find(marker)
        if idx == -1:
            return None
        after = entity_id[idx + len(marker) :]
        # Extract everything up to the next underscore (handles serials shorter than 6 chars)
        underscore = after.find("_")
        suffix = after[:underscore].lower() if underscore != -1 else after.lower()
        serial = self._suffix_to_serial.get(suffix)
        if serial is None:
            self.log(f"Warn: GatewayMQTT: _serial_from_entity_id: no serial found for suffix '{suffix}' in entity '{entity_id}'")
        return serial

    async def select_event(self, entity_id, value):
        """Handle schedule select entity changes.

        A slot start or end is staged, not sent: the Hub only ever gets the complete window,
        when the schedule write switch is pressed. A start sent on its own that equals the
        old end is a zero-length window, which an enabled EMS refuses.

        Args:
            entity_id: The entity ID that changed.
            value: The new selected value (HH:MM:SS).
        """

        self.log("Info: GatewayMQTT: select_event: entity_id={}, value={}".format(entity_id, value))
        serial = self._serial_from_entity_id(entity_id)
        if serial is None:
            self.log(f"Warn: GatewayMQTT: select_event: cannot resolve serial for entity '{entity_id}' — command not sent")
            return
        hhmm = self._time_str_to_hhmm(value)
        if hhmm is None:
            return
        for side in ("discharge", "charge"):
            for field in ("start", "end"):
                if entity_id.endswith(f"_{side}_slot1_{field}"):
                    self._stage_slot(entity_id, serial, side, field, hhmm)
                    return

    @staticmethod
    def _time_str_to_hhmm(value):
        """Convert an HH:MM[:SS] string to an HHMM integer, or None if it does not parse."""
        parts = str(value).strip().split(":")
        if len(parts) < 2:
            return None
        try:
            return int(parts[0]) * 100 + int(parts[1])
        except ValueError:
            return None

    @staticmethod
    def _slot_attributes(name, inv_type):
        """Attributes for a slot select; an EMS only accepts same-day windows, unlike other Hub inverters."""
        attributes = GATEWAY_ATTRIBUTE_TABLE.get(name, {}).copy()
        if inv_type == pb.INVERTER_TYPE_GIVENERGY_EMS:
            attributes["can_span_midnight"] = False
        return attributes

    def _staged_entry(self, suffix, side):
        """The staged window for one side of an inverter, or None. Expiry is _prune_staged()'s job."""
        return getattr(self, "_staged", {}).get((suffix, side))

    def _prune_staged(self):
        """Drop staged windows nobody wrote to the Hub within _STAGED_EXPIRY_SECONDS.

        Called once per status frame and before each commit or new staged write, so an entry
        for an inverter that has left the status frame is dropped too.
        """
        now = self.monotonic()
        with self._staged_lock:
            staged = getattr(self, "_staged", {})
            expired = [key for key, entry in staged.items() if now - entry["at"] > _STAGED_EXPIRY_SECONDS]
            if expired:
                self._staged = {key: entry for key, entry in staged.items() if key not in expired}
        for suffix, side in expired:
            self.log(f"Warn: GatewayMQTT: staged {side} window for {suffix} was never written to the Hub, showing the Hub's schedule again")

    def _stage_slot(self, entity_id, serial, side, field, hhmm):
        """Hold one slot endpoint until the schedule write switch sends the complete window.

        The other endpoint starts from what its select shows, so the staged pair is always the
        complete window the Hub should end up with.
        """
        suffix = _serial_suffix(serial)
        other = "end" if field == "start" else "start"
        self._prune_staged()
        with self._staged_lock:
            entry = self._staged_entry(suffix, side)
            if entry is None:
                entry = {"start": None, "end": None, "enable": None}
                entry[other] = self._time_str_to_hhmm(self.get_state_wrapper(entity_id[: -len(field)] + other))
            entry = {**entry, field: hhmm, "at": self.monotonic()}
            self._staged = {**getattr(self, "_staged", {}), (suffix, side): entry}
        if entry[other] is None:
            self.log(f"Warn: GatewayMQTT: {side} slot {other} for {serial} is unknown, so the staged {side} window stays incomplete until it is written too")
        inv_type = getattr(self, "_discovery", {}).get(serial.upper(), {}).get("type")
        self.dashboard_item(entity_id, self._hhmm_to_time_str(hhmm), attributes=self._slot_attributes(f"{side}_slot1_{field}", inv_type), app="gateway")
        self.log(f"Info: GatewayMQTT: {side} slot {field} {hhmm:04d} for {serial} staged until the schedule is written")

    def _clear_staged(self, serial, side, entry=None):
        """Forget a staged window, so its selects follow the Hub's schedule again.

        Given the entry that was sent, only that entry is cleared: a window staged after it
        stays, to be sent in turn.

        Returns:
            bool: True if the side has nothing staged now.
        """
        key = (_serial_suffix(serial), side)
        with self._staged_lock:
            staged = getattr(self, "_staged", {})
            if entry is not None and staged.get(key) is not entry:
                return key not in staged
            self._staged = {kept_key: kept for kept_key, kept in staged.items() if kept_key != key}
        return True

    @writes
    async def number_event(self, entity_id, value):
        """Handle number entity changes (e.g. charge rate, target SOC).

        Args:
            entity_id: The entity ID that changed.
            value: The new numeric value.
        """

        self.log("Info: GatewayMQTT: number_event: entity_id={}, value={}".format(entity_id, value))
        try:
            val = int(float(value))
        except (ValueError, TypeError):
            self.log(f"Warn: GatewayMQTT: Invalid number value: {value}")
            return

        # Until the replacement is known the previous AIO accepts only explicit stops.
        retired = self._retired_aio
        if retired and float(value) == 0:
            for side in ("charge", "discharge"):
                if entity_id == f"number.{self.prefix}_gateway_{_serial_suffix(retired)}_{side}_rate":
                    await self._send_control(entity_id, f"set_{side}_rate", power_w=0, serial=retired)
                    return
        serial = self._serial_from_entity_id(entity_id)
        if serial is None:
            self.log(f"Warn: GatewayMQTT: number_event: cannot resolve serial for entity '{entity_id}' — command not sent")
            return
        if ("_discharge_rate" in entity_id or "_charge_rate" in entity_id) and self._rate_write_held(serial, val):
            return
        if "_discharge_rate" in entity_id:
            await self._send_control(entity_id, "set_discharge_rate", power_w=val, serial=serial)
        elif "_charge_rate" in entity_id:
            await self._send_control(entity_id, "set_charge_rate", power_w=val, serial=serial)
        elif "_reserve" in entity_id:
            await self._send_control(entity_id, "set_reserve", target_soc=val, serial=serial)
            if val == 0:
                # A reserve of 0% asked for here is real, so the next 0 from the hub is not a gap
                # to fill with the last value (see _last_rating). Only once the write has gone
                # out, and the value is set aside in case the hub refuses it (see _process_ack).
                key = (_serial_suffix(serial), "reserve")
                self._reserve_before_zero = {suffix: kept for suffix, kept in self._reserve_before_zero.items() if suffix != key[0]}
                if key in self._last_ratings:
                    self._reserve_before_zero = {**self._reserve_before_zero, key[0]: self._last_ratings[key]}
                    self._last_ratings = {kept_key: kept for kept_key, kept in self._last_ratings.items() if kept_key != key}
        elif "_target_soc" in entity_id:
            await self._send_control(entity_id, "set_target_soc", target_soc=val, serial=serial)

    def _rate_write_held(self, serial, power_w):
        """Whether a charge or discharge rate write must wait for the inverter's rating.

        Until an inverter has reported its maximum rate, the rate Predbat works to is the 6000W
        default, and writing that to a 3kW inverter is the fault in #5478. Such a write is not
        sent. Predbat reads the unchanged rate back as a write that did not complete and tries
        again, so it goes through once the rating is known. A rate of zero is safe on any
        inverter and is always sent, so a charge or discharge can still be stopped.

        Args:
            serial: The inverter the write is for.
            power_w: The rate being written.

        Returns:
            bool: True if the write is held.
        """
        if power_w <= 0 or _serial_suffix(serial) not in self._assumed_ratings:
            return False
        self.log(f"Warn: GatewayMQTT: inverter {serial} has not reported its maximum rate — rate write of {power_w}W held until it does")
        return True

    @writes
    async def switch_event(self, entity_id, service):
        """Handle switch entity service calls (charge/discharge enable).

        Args:
            entity_id: The entity ID being controlled.
            service: The service being called (turn_on/turn_off).
        """

        self.log("Info: GatewayMQTT: switch_event: entity_id={}, service={}".format(entity_id, service))

        old_value = self.get_state_wrapper(entity_id)
        old_value = True if old_value in [True, "on"] else False
        if service == "turn_on":
            is_on = True
        elif service == "turn_off":
            is_on = False
        elif service == "toggle":
            is_on = not old_value
        else:
            self.log("Warn: GatewayMQTT: switch_event: Unsupported service={} for entity_id={}".format(service, entity_id))
            return

        retired = self._retired_aio
        if retired and service == "turn_off":
            for side in ("charge", "discharge"):
                if entity_id == f"switch.{self.prefix}_gateway_{_serial_suffix(retired)}_{side}_enabled":
                    self._clear_staged(retired, side)
                    await self._send_control(entity_id, f"set_{side}_enable", enable=False, serial=retired)
                    return
        serial = self._serial_from_entity_id(entity_id)
        if serial is None:
            self.log(f"Warn: GatewayMQTT: switch_event: cannot resolve serial for entity '{entity_id}' — command not sent")
            return
        if entity_id.endswith("_schedule_write"):
            self.dashboard_item(entity_id, "off", attributes=GATEWAY_ATTRIBUTE_TABLE.get("schedule_write", {}), app="gateway")
            if is_on:
                await self._start_commit(serial)
            return
        side = "charge" if "_charge_enabled" in entity_id else "discharge" if "_discharge_enabled" in entity_id else None
        if side is None:
            return
        suffix = _serial_suffix(serial)
        self._prune_staged()
        with self._staged_lock:
            entry = self._staged_entry(suffix, side)
            if entry is not None:
                # Written alongside a staged window: an EMS will not enable onto a window it does
                # not have yet, so the enable goes after the window when the schedule is written
                self._staged = {**self._staged, (suffix, side): {**entry, "enable": is_on, "at": self.monotonic()}}
        if entry is not None:
            self.dashboard_item(entity_id, "on" if is_on else "off", attributes=GATEWAY_ATTRIBUTE_TABLE.get(f"{side}_enabled", {}), app="gateway")
            self.log(f"Info: GatewayMQTT: {side.capitalize()} {'enable' if is_on else 'disable'} for {serial} staged until the schedule is written")
            return
        await self._send_control(entity_id, f"set_{side}_enable", enable=is_on, serial=serial)
        self.log(f"Info: GatewayMQTT: {side.capitalize()} {'enabled' if is_on else 'disabled'}")

    @writes
    async def _start_commit(self, serial):
        """Write what is staged for an inverter to the Hub, without making the caller wait.

        The press comes from Predbat's control loop, which must not block on Hub acks, so the
        commit runs on the gateway's own loop. With no loop running (tests), or one that has
        closed with the component, it runs inline, where a stopped connection fails it at once.
        """
        loop = self.component_loop
        if loop is None or loop.is_closed():
            await self._commit_staged(serial)
        elif loop is not asyncio.get_running_loop():
            asyncio.run_coroutine_threadsafe(self._commit_staged(serial), loop)
        else:
            task = asyncio.ensure_future(self._commit_staged(serial))
            self._commit_tasks.add(task)
            task.add_done_callback(self._commit_tasks.discard)

    @writes
    async def _commit_staged(self, serial):
        """Write each staged side of an inverter to the Hub. A side already being written is left to that commit."""
        suffix = _serial_suffix(serial)
        self._prune_staged()
        for side in ("charge", "discharge"):
            key = (suffix, side)
            if key in self._commit_inflight or self._staged_entry(suffix, side) is None:
                continue
            self._commit_inflight.add(key)
            try:
                await self._commit_side(serial, side)
            except Exception as error:
                self.log(f"Error: GatewayMQTT: writing the {side} window for {serial} failed: {error}")
                self._clear_staged(serial, side)
            finally:
                self._commit_inflight.discard(key)

    @writes
    async def _commit_side(self, serial, side):
        """Send one staged window, and its enable, to the Hub.

        The window always goes as a complete start/end pair. An EMS that is off only records it
        (ack "recorded"), and does not enable onto a window it does not have, so a staged enable
        goes after the window. A staged disable goes first, so a refused window cannot leave the
        side enabled. A staged enable is always sent: Predbat only writes one when it saw the
        other state, and the last status frame may predate a disable sent this cycle. Success or
        failure, the staged entry that was sent is then dropped: on failure the selects show the
        Hub's schedule again, so Predbat sees the mismatch on its next cycle and writes it again.
        A window staged while this one was in flight is sent next.

        Returns:
            bool: True if the Hub took the window (and enable).
        """
        suffix = _serial_suffix(serial)
        base = f"{self.prefix}_gateway_{suffix}"
        slot_entity = f"select.{base}_{side}_slot1_start"
        enable_entity = f"switch.{base}_{side}_enabled"
        while True:
            entry = self._staged_entry(suffix, side)
            if entry is None:
                return True
            if entry["start"] is None or entry["end"] is None:
                if await self._commit_failed(serial, side, entry, f"incomplete window {entry['start']}-{entry['end']}"):
                    return False
                continue
            confirmed = True
            if entry["enable"] is False:
                state, _ = await self._send_and_await(enable_entity, f"set_{side}_enable", enable=False, serial=serial)
                if state not in ("applied", "published"):
                    if await self._commit_failed(serial, side, entry, f"disable {state or 'not acknowledged'}"):
                        return False
                    continue
                confirmed = state == "applied"
            window = f"{entry['start']:04d}-{entry['end']:04d}"
            state, outcome = await self._send_and_await(slot_entity, f"set_{side}_slot", **{"schedule_json": json.dumps({"start": entry["start"], "end": entry["end"]}), "serial": serial})
            if state not in ("applied", "published"):
                if await self._commit_failed(serial, side, entry, f"window {window} {state or 'not acknowledged'}", window_refused=state == "refused"):
                    return False
                continue
            confirmed = confirmed and state == "applied"
            recorded = bool(outcome.get("recorded"))
            slot_kwargs = {"schedule_json": json.dumps({"start": entry["start"], "end": entry["end"]}), "serial": serial}
            if entry["enable"] is True and self._attempt_outcome(slot_entity, f"set_{side}_slot", slot_kwargs)[0] == "refused":
                # Another unit refused the window after one applied it: do not enable onto it
                if await self._commit_failed(serial, side, entry, f"window {window} refused by another unit", window_refused=True):
                    return False
                continue
            if entry["enable"] is True:
                state, _ = await self._send_and_await(enable_entity, f"set_{side}_enable", enable=True, serial=serial)
                if state not in ("applied", "published"):
                    if await self._commit_failed(serial, side, entry, f"enable after window {window} {state or 'not acknowledged'}"):
                        return False
                    continue
                confirmed = confirmed and state == "applied"
            if not self._clear_staged(serial, side, entry):
                continue  # written again while this was in flight: send the newer window too
            if confirmed:
                self.log(f"Info: GatewayMQTT: {side} window {window} for {serial} written to the Hub{' (recorded while off)' if recorded else ''}")
            else:
                self.log(f"Info: GatewayMQTT: {side} window {window} for {serial} published to the Hub without an ack; the next status frame shows whether it landed")
            return True

    @writes
    async def _commit_failed(self, serial, side, entry, reason, window_refused=False):
        """Give up on a staged window: show the Hub's schedule again so the next cycle retries.

        If a newer window was staged while this one was in flight, that one is sent instead.

        An export window the Hub refused to move while the old one may still be armed would
        export on a schedule the plan has left, so export is turned off until a window lands
        (#5532). Telemetry is not consulted: the last status frame can predate an enable ack,
        and turning export off when it is already off changes nothing. Only an explicit
        refusal does this: an unanswered window may well have applied (a slow EMS write), and
        the plan still wants to export, so it is left running.

        Returns:
            bool: True if the commit has given up, False if a newer staged window is to be sent.
        """
        self.log(f"Warn: GatewayMQTT: {side} window for {serial} not written to the Hub: {reason}")
        if not self._clear_staged(serial, side, entry):
            self.log(f"Info: GatewayMQTT: a newer {side} window for {serial} was staged meanwhile, sending that")
            return False
        if window_refused and side == "discharge":
            await self._export_fail_safe(serial)
        if self._last_status is not None:
            self._inject_entities(self._last_status)
        return True

    @writes
    async def _export_fail_safe(self, serial):
        """Turn scheduled export off after the Hub refused an export window (#5532)."""
        self.log(f"Warn: GatewayMQTT: turning off scheduled export for {serial} until its window is written")
        try:
            await self._send_control(f"switch.{self.prefix}_gateway_{_serial_suffix(serial)}_discharge_enabled", "set_discharge_enable", enable=False, serial=serial)
        except Exception as error:
            self.log(f"Warn: GatewayMQTT: turning off scheduled export for {serial} failed: {error}")

    def _spawn(self, coro):
        """Run a coroutine from synchronous code: as a task on the running loop, else to completion."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(coro)
            return
        task = loop.create_task(coro)
        self._commit_tasks.add(task)
        task.add_done_callback(self._commit_tasks.discard)

    @writes
    async def _send_and_await(self, entity_id, command, **kwargs):
        """Send a schedule-write command and wait for the Hub to apply it.

        Unanswered, it is sent again, up to _COMMIT_ATTEMPTS sends one ack window apart. With
        the Hub disconnected nothing can be sent, so it fails at once. Without an ack
        subscription there is nothing to wait for, and on a connection where nothing has been
        acknowledged yet the Hub gets one ack window to answer: after that the command counts as
        published, and the next status frame shows whether it landed.

        Returns:
            tuple: ("applied", the ack's applied payload or {}), ("published", {}) when sent with
            no ack to wait for, ("refused", None), or (None, None) if unanswered or not sent.
        """
        answered_before = self._acks_seen  # a Hub that stops answering mid-commit is not one that never sends acks
        for _attempt in range(_COMMIT_ATTEMPTS):
            # The Hub can elect a different control point during the preceding
            # acknowledgement wait. Never retry or enable on a retired serial.
            if self._serial_from_entity_id(entity_id) != kwargs["serial"]:
                # A queued disable must still disarm the original schedule.
                if command not in ("set_charge_enable", "set_discharge_enable") or kwargs.get("enable") is not False:
                    return None, None
            if not self._mqtt_connected:
                return None, None
            try:
                await self._send_control(entity_id, command, **kwargs)
            except Exception as error:
                self.log(f"Warn: GatewayMQTT: {command} for {kwargs.get('serial')} could not be published: {error}")
                return None, None
            if not getattr(self, "_ack_subscribed", False):
                return "published", {}
            state, applied = await self._await_command_outcome(entity_id, command, kwargs)
            if state == "applied":
                return state, applied if isinstance(applied, dict) else {}
            if state == "refused":
                return state, None
            if not answered_before and not self._acks_seen:
                return "published", {}
        return None, None

    def _attempt_outcome(self, entity_id, command, kwargs):
        """The outcome of the latest attempt at a tracked command, judged on that attempt's ids only.

        The tracked entry keeps the outcomes of earlier attempts at the same value (so a late ack
        still matches), which makes its overall state "applied" after any earlier success: a
        refused retry of a window applied in an earlier cycle would read as applied. Any refusal
        in the attempt outranks an ok, as when one unit applies a fanned-out command and another
        refuses it.

        Returns:
            tuple: ("applied" or "refused", the ack's applied payload), (None, None) while unanswered,
            or ("gone", None) if the entry was dropped (a replay) or replaced by another value.
        """
        with self._command_lock:
            entry = self._pending_commands.get(entity_id)
            if entry is None or entry["command"] != command or entry["kwargs"] != kwargs:
                return "gone", None
            outcomes = [entry["outcomes"].get(ref) for ref in entry["attempt_ids"]]
            if "refused" in outcomes:
                return "refused", None
            if "ok" in outcomes:
                return "applied", entry.get("applied")
        return None, None

    async def _await_command_outcome(self, entity_id, command, kwargs, timeout=_COMMAND_ACK_WINDOW):
        """Wait up to one ack window for the latest attempt's outcome (see _attempt_outcome()).

        Returns:
            tuple: ("applied" or "refused", the ack's applied payload), or (None, None) if unanswered.
        """
        deadline = self.monotonic() + timeout
        while True:
            state, applied = self._attempt_outcome(entity_id, command, kwargs)
            if state == "gone":
                return None, None
            if state is not None:
                return state, applied
            if self.monotonic() >= deadline:
                return None, None
            await self.sleep(_COMMIT_POLL_SECONDS)

    @writes
    async def _send_control(self, entity_id, command, **kwargs):
        """Publish a control write once and let the hub's ack confirm it.

        The generic write_and_poll loop calls the event handlers again on every retry
        until the read-back matches. Publishing on every call queued a fresh
        Modbus write on the hub each time, so a slow dongle write turned into a storm.
        Once the hub has shown it acks commands on this connection, an identical command
        (same entity, command and payload) is published only once per _COMMAND_ACK_WINDOW:
        while it waits for its ack, after an ok ack (telemetry may lag), and after a
        refusal (re-sending cannot change the answer). A different value is published
        immediately and replaces the tracked one. A command still unanswered after the window
        is re-sent once; if that goes unanswered too, acks stop being relied on until the
        next one arrives. With no ack subscription, or before any ack has been seen,
        every call publishes exactly as before.

        Args:
            entity_id: The entity being written, used as the tracking key.
            command: Command name (set_charge_slot, set_charge_enable, ...).
            **kwargs: Command fields passed on to publish_command.
        """
        if not (getattr(self, "_ack_subscribed", False) and self._mqtt_connected):
            await self.publish_command(command, **kwargs)
            return

        now = self.monotonic()
        with self._command_lock:
            entry = self._pending_commands.get(entity_id)
            same = entry is not None and entry["command"] == command and entry["kwargs"] == kwargs
            if same and self._acks_seen:
                if now - entry["sent_at"] < _COMMAND_ACK_WINDOW:
                    self.log(f"Info: GatewayMQTT: {command} for {kwargs.get('serial')} already sent as {entry['command_ids'][-1]} ({entry['state']}), not re-sending")
                    return
                if entry["state"] == "sent" and entry["resent"]:
                    self._acks_seen = False
                    self.log(f"Warn: GatewayMQTT: {command} for {kwargs.get('serial')} was never acknowledged, re-sending until telemetry confirms it")
            if not same:
                entry = {"command_ids": [], "outcomes": {}, "command": command, "kwargs": dict(kwargs), "state": "sent", "sent_at": now, "resent": False, "cached": None, "cached_ids": [], "attempt_ids": [], "acks": 0, "applied": None}
                self._pending_commands[entity_id] = entry
            previous = {"attempt_ids": list(entry["attempt_ids"]), "state": entry["state"], "sent_at": entry["sent_at"], "resent": entry["resent"], "cached": entry["cached"]}
            if entry["state"] != "sent":
                # A fresh attempt after the previous one was answered. Earlier ids and their
                # outcomes stay, so a late ack from another unit is still logged and acted on and
                # a refusal still outranks that id's later ok.
                entry.update(state="sent", resent=False, cached=None, attempt_ids=[], applied=None)
            elif self._acks_seen and entry["command_ids"]:
                entry["resent"] = True  # the one re-send after an unanswered window
            command_id = self._command_id = self._command_id + 1
            command_ref = f"PBAT{command_id}"
            # Earlier ids of the same value stay matchable: an ack for any of them confirms it.
            # The oldest id is only pruned once this send has gone out (see below).
            entry["command_ids"] = entry["command_ids"] + [command_ref]
            entry["attempt_ids"] = entry["attempt_ids"] + [command_ref]
            entry["sent_at"] = now
            acks_before = entry["acks"]

        try:
            await self.publish_command(command, command_id=command_id, **kwargs)
        except BaseException:
            # This id was never sent, so it must not hold back the next attempt; ids that
            # were sent earlier stay matchable
            with self._command_lock:
                # An ack for this id may already have arrived while the publish was awaiting its
                # broker confirmation: then the command did reach the hub, so keep it
                if self._pending_commands.get(entity_id) is entry and command_ref in entry["command_ids"] and command_ref not in entry["outcomes"]:
                    entry["command_ids"].remove(command_ref)
                    entry["attempt_ids"].remove(command_ref)
                    if not entry["command_ids"]:
                        del self._pending_commands[entity_id]
                    elif entry["acks"] == acks_before:
                        # No ack arrived meanwhile: back to how the earlier attempt left it
                        entry.update(previous)
            raise

        with self._command_lock:
            # Keep the id history bounded now that this send is out
            if self._pending_commands.get(entity_id) is entry and len(entry["command_ids"]) > _COMMAND_ACK_IDS_KEPT:
                entry["command_ids"] = entry["command_ids"][-_COMMAND_ACK_IDS_KEPT:]
                entry["outcomes"] = {key: value for key, value in entry["outcomes"].items() if key in entry["command_ids"]}
                entry["attempt_ids"] = [ref for ref in entry["attempt_ids"] if ref in entry["command_ids"]]
                entry["cached_ids"] = [ref for ref in entry["cached_ids"] if ref in entry["command_ids"]]

    def _process_ack(self, data):
        """Handle a command ack from the hub.

        Every id sent for a tracked value carries the same payload, so an ok for any of
        them means the value was applied. A command reaching several units acks once per
        unit under the same id: there a refusal outranks an ok.

        Args:
            data: Raw JSON payload from predbat/devices/<id>/ack/<command_id>.
        """
        try:
            ack = json.loads(data)
        except (ValueError, TypeError) as e:
            self.log(f"Warn: GatewayMQTT: Failed to decode command ack: {e}")
            return
        if not isinstance(ack, dict):
            return
        command_id = str(ack.get("command_id", ""))
        ok = ack.get("ok") is True
        error = ack.get("error") or "unknown"
        replay = not ok and error == "replay"
        apply_cache = restore_status = keep_entry = late_refusal = False

        with self._command_lock:
            entity_id, entry = next(((e, r) for e, r in self._pending_commands.items() if command_id in r["command_ids"]), (None, None))
            # Acks for other senders or superseded values are ignored
            if entry is None or ack.get("command", entry["command"]) != entry["command"]:
                return
            self._acks_seen = True
            entry["acks"] += 1  # lets a failing publish tell whether any ack arrived meanwhile
            # A replay for the newest id, before any unit answered it, means the hub has seen that
            # id before and never considered this send. Drop the id; if nothing else has answered
            # the value, let the next attempt go out under a fresh id straight away. For an older
            # or already-answered id a replay is just another unit's refusal.
            drop_replay = replay and entry["command_ids"][-1] == command_id and command_id not in entry["outcomes"]
            keep_entry = drop_replay and any(entry["outcomes"].get(ref) == "ok" for ref in entry["attempt_ids"])
            if keep_entry:
                # Another send in this attempt already applied the value: only forget this id
                entry["command_ids"].remove(command_id)
                entry["attempt_ids"].remove(command_id)
                entry["sent_at"] = self.monotonic()  # still a refusal: the window runs from it
            elif drop_replay:
                del self._pending_commands[entity_id]
            else:
                if ok and entry["outcomes"].get(command_id) == "refused":
                    return  # a refusal for this id outranks any other unit's ok
                # A refusal after this attempt was already applied by another unit: a commit may
                # have moved on and armed export onto the window, so the fail-safe must run here
                late_refusal = not ok and any(entry["outcomes"].get(ref) == "ok" for ref in entry["attempt_ids"])
                entry["outcomes"][command_id] = "ok" if ok else "refused"
                entry["state"] = "applied" if "ok" in entry["outcomes"].values() else "refused"
                if ok:
                    entry["applied"] = ack.get("applied")  # e.g. {"recorded": true} from an EMS that is off
                if not ok:
                    entry["sent_at"] = self.monotonic()  # the window runs from the latest refusal
                    # Another unit refused an id whose ok updated the cache (in this attempt or an
                    # earlier one): that update overstated what was applied, so put back the last
                    # telemetry until the next status arrives
                    restore_status = command_id in entry["cached_ids"]
                    if restore_status:
                        entry["cached_ids"].remove(command_id)
                    if entry["cached"] == command_id:
                        entry["cached"] = None
                apply_cache = ok and entry["cached"] is None
            command = entry["command"]
            serial = entry["kwargs"].get("serial")
            zero_reserve = entry["kwargs"].get("target_soc") == 0

        if ok:
            self.log(f"Info: GatewayMQTT: {command} for {serial} acknowledged by hub ({command_id}) applied={ack.get('applied')}")
            if apply_cache and self._apply_ack(entity_id, command, ack.get("applied")):
                with self._command_lock:
                    if self._pending_commands.get(entity_id) is entry and entry["outcomes"].get(command_id) == "ok":
                        entry["cached"] = command_id
                        entry["cached_ids"] = entry["cached_ids"][-(_COMMAND_ACK_IDS_KEPT - 1) :] + [command_id]
        elif drop_replay:
            action = "already applied by another send" if keep_entry else "re-sending with a new id"
            self.log(f"Warn: GatewayMQTT: {command} for {serial} refused by hub: replay ({command_id} already used), {action}")
        else:
            self.log(f"Warn: GatewayMQTT: {command} for {serial} refused by hub: {error}")
            if late_refusal and command == "set_discharge_slot" and serial:
                self._spawn(self._export_fail_safe(serial))
            if command == "set_reserve" and zero_reserve and serial:
                # The reserve of 0 was not applied, so a 0 from the hub is a gap again and the
                # reserve it had before is still the last real one
                key = (_serial_suffix(serial), "reserve")
                if key[0] in self._reserve_before_zero and key not in self._last_ratings:
                    self._last_ratings = {**self._last_ratings, key: self._reserve_before_zero[key[0]]}
                    restore_status = True
            if restore_status and self._last_status is not None:
                self._inject_entities(self._last_status)

    def _apply_ack(self, entity_id, command, applied):
        """Update the cached entity from an ok ack so the write's read-back matches without waiting for telemetry.

        Only the values that map cleanly are applied: slot start/end actually written and
        charge/discharge enables. Staged or recorded EMS slot endpoints are not written to
        the inverter, and numbers wait for telemetry.

        Returns:
            bool: True if a cached entity was updated.
        """
        if not isinstance(applied, dict):
            return False
        if command in ("set_charge_slot", "set_discharge_slot"):
            if applied.get("staged") or applied.get("recorded"):
                return False
            start, end = applied.get("start"), applied.get("end")
            if not all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 2400 for v in (start, end)):
                return False
            name = "discharge_slot1" if command == "set_discharge_slot" else "charge_slot1"
            suffix = next((f"_{name}_{field}" for field in ("start", "end") if entity_id.endswith(f"_{name}_{field}")), None)
            if suffix is None:
                return False
            base = entity_id[: -len(suffix)]
            for field, hhmm in (("start", start), ("end", end)):
                self.dashboard_item(f"{base}_{name}_{field}", self._hhmm_to_time_str(hhmm), attributes=GATEWAY_ATTRIBUTE_TABLE.get(f"{name}_{field}", {}), app="gateway")
            return True
        elif command in ("set_charge_enable", "set_discharge_enable"):
            enable = applied.get("enable")
            if not isinstance(enable, bool):
                return False
            name = "discharge_enabled" if command == "set_discharge_enable" else "charge_enabled"
            self.dashboard_item(entity_id, "on" if enable else "off", attributes=GATEWAY_ATTRIBUTE_TABLE.get(name, {}), app="gateway")
            return True
        return False

    @staticmethod
    def _hhmm_to_time_str(hhmm):
        """Convert an HHMM integer to the HH:MM:SS string the schedule selects use (2400 -> 00:00:00)."""
        hours = hhmm // 100
        minutes = hhmm % 100
        if hours >= 24:
            hours = 0  # firmware sends 2400 for midnight end-of-day
        return f"{hours:02d}:{minutes:02d}:00"

    async def final(self):
        """Cleanup: cancel listener task, disconnect."""
        # Cancel the MQTT listener task
        if self._mqtt_task and not self._mqtt_task.done():
            self._mqtt_task.cancel()
            try:
                await self._mqtt_task
            except (asyncio.CancelledError, Exception):
                pass

        self._mqtt_connected = False
        self._mqtt_client = None
        # Staged windows can no longer be written, and a commit in flight dies with this loop
        for task in list(self._commit_tasks):
            task.cancel()
        with self._staged_lock:
            self._staged = {}
        self._commit_inflight = set()
        self.log("Info: GatewayMQTT: Finalized")

    def _mqtt_token_expiry(self):
        """Prefer the JWT expiry, then use expiry metadata if available."""
        jwt_expiry = self.extract_jwt_expiry(self.mqtt_token)
        if isinstance(jwt_expiry, (int, float)) and jwt_expiry > 0:
            return jwt_expiry
        return self.mqtt_token_expires_at

    def _mqtt_token_is_expired(self):
        """Check the local clock against a known token expiry."""
        return 0 < self._mqtt_token_expiry() <= self.wall_time()

    async def _check_token_refresh(self):
        """Refresh the MQTT JWT during housekeeping when it nears expiry."""
        if not HAS_AIOHTTP:
            return

        expiry = self._mqtt_token_expiry()
        if expiry <= 0 and self.mqtt_token:
            if self.mqtt_token_expires_at != -1:
                self.mqtt_token_expires_at = -1
                self.log("Warn: GatewayMQTT: could not extract JWT expiry, token refresh disabled")
            return

        if expiry > 0 and not self.token_needs_refresh(expiry, now=self.wall_time()):
            return

        await self._do_token_refresh()

    @staticmethod
    def _is_auth_failure(error):
        """True if a broker error means our MQTT credentials were rejected.

        Matches MQTT CONNACK auth reason codes 134 (bad user name or password) and
        135 (not authorized) plus their text. An expired MQTT JWT shows up as code
        134, so the reconnect loop uses this to decide it must refresh the token
        rather than retry the same rejected one forever.
        """
        text = str(error).lower()
        return "bad user name or password" in text or "not authorized" in text or "not authorised" in text or "unauthorized" in text or "code:134" in text or "code:135" in text

    async def _maybe_refresh_on_auth_error(self, error):
        """Force an MQTT token refresh when the broker rejected authentication.

        Returns True if a refresh was attempted and succeeded. Non-auth errors
        (network drops, "Disconnected during message iteration") are ignored so we
        don't hammer the refresh endpoint for problems a new token cannot fix.
        """
        if not self._is_auth_failure(error):
            return False
        self.log("Info: GatewayMQTT: Broker rejected auth — refreshing MQTT token before reconnect")
        return await self._do_token_refresh(reason="mqtt_auth_rejected")

    def _apply_refresh_response(self, data, rejected_token=None):
        """Apply an oauth-refresh JSON reply to the in-memory token. Returns success.

        rejected_token is the token that expired or was rejected by the broker. A forced refresh
        that returns the same token is treated as a failure (GH#6284).
        """
        if not data.get("success"):
            self.log(f"Warn: GatewayMQTT: Token refresh failed: {data.get('error', 'unknown')}")
            return False

        if rejected_token and data["access_token"] == rejected_token:
            backoff = self._back_off_same_token()
            self.log(f"Warn: GatewayMQTT: Token refresh after an auth rejection returned the same token the broker refused, next refresh in {backoff}s")
            return False

        unchanged = data["access_token"] == self.mqtt_token
        self.mqtt_token = data["access_token"]
        if not unchanged:
            self.mqtt_token_expires_at = 0
        if data.get("expires_at"):
            try:
                if isinstance(data["expires_at"], (int, float)):
                    self.mqtt_token_expires_at = float(data["expires_at"])
                else:
                    dt = datetime.datetime.fromisoformat(data["expires_at"].replace("Z", "+00:00"))
                    self.mqtt_token_expires_at = dt.timestamp()
            except (ValueError, AttributeError):
                self.mqtt_token_expires_at = 0
        if unchanged:
            backoff = self._back_off_same_token()
            self.log(f"Info: GatewayMQTT: Token refresh returned the token already held, next refresh in {backoff}s")
        else:
            self._same_token_count = 0
            self._token_refresh_after = 0
            self.log("Info: GatewayMQTT: MQTT token refreshed")
        return True

    def _back_off_same_token(self):
        """Hold off the next token refresh after a reply carrying the token already held (GH#6284); returns the wait in seconds."""
        self._same_token_count += 1
        backoff = min(_SAME_TOKEN_REFRESH_BACKOFF * (2 ** (self._same_token_count - 1)), _SAME_TOKEN_REFRESH_BACKOFF_MAX)
        self._token_refresh_after = self.wall_time() + backoff
        return backoff

    def _same_token_backoff_active(self, now):
        """True while the last refresh handed back the token already held and that token has not expired yet."""
        return now < self._token_refresh_after and self._mqtt_token_expiry() > now

    async def _do_token_refresh(self, reason=None):
        """Refresh the MQTT JWT via the oauth-refresh edge function, unconditionally.

        Shared by the proactive near-expiry check and the auth-failure reconnect
        path. The refresh token is held server-side in instance secrets. reason is
        set when the token expired or the broker rejected it, so the request asks for a forced
        refresh and a reply with the same token counts as a failure. Returns True
        if a new access token was obtained and applied.
        """
        if not HAS_AIOHTTP:
            return False
        from oauth_mixin import refresh_hook_kwargs  # here, not at module top: oauth_mixin needs aiohttp, which this module treats as optional

        if self._refresh_in_progress:
            return False

        if self._same_token_backoff_active(self.wall_time()):
            # Both callers land here: the proactive near-expiry check every cycle and the reconnect loop's forced refresh
            if reason:
                self.log(f"Warn: GatewayMQTT: the last token refresh returned the token already held, not asking again for {int(self._token_refresh_after - self.wall_time())}s")
            return False

        self._refresh_in_progress = True
        rejected_token = self.mqtt_token if reason else None
        try:
            instance_id = self.args.get("user_id", "") if isinstance(self.args, dict) else ""

            refresh_provider = getattr(getattr(self, "base", None), "oauth_refresh_provider", None)
            if refresh_provider is not None:
                data = await refresh_provider(instance_id, "predbat_gateway", "", **refresh_hook_kwargs(refresh_provider, reason))
                if data is None:
                    self.log("Warn: GatewayMQTT: Token refresh provider returned no answer")
                    return False
                return self._apply_refresh_response(data, rejected_token=rejected_token)

            supabase_url = os.environ.get("SUPABASE_URL", "")
            supabase_key = os.environ.get("SUPABASE_KEY", "")

            if not supabase_url or not supabase_key or not instance_id:
                self.log("Warn: GatewayMQTT: Token refresh skipped — missing env vars or instance_id")
                return False

            url = f"{supabase_url}/functions/v1/oauth-refresh"
            headers = {
                "Authorization": f"Bearer {supabase_key}",
                "Content-Type": "application/json",
            }
            payload = {
                "instance_id": instance_id,
                "provider": "predbat_gateway",
            }
            if reason:
                payload["force"] = True
                payload["reason"] = reason

            self.log("Info: GatewayMQTT: Refreshing MQTT token")

            timeout = aiohttp.ClientTimeout(total=30)
            async with self.http_session(timeout=timeout) as session:
                async with session.post(url, headers=headers, json=payload) as response:
                    if response.status != 200:
                        self.log(f"Warn: GatewayMQTT: Token refresh HTTP {response.status}")
                        return False

                    data = await response.json()

            return self._apply_refresh_response(data, rejected_token=rejected_token)

        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            self.log(f"Warn: GatewayMQTT: Token refresh network error: {e}")
            return False
        except Exception as e:
            self.log(f"Warn: GatewayMQTT: Token refresh error: {e}")
            return False
        finally:
            self._refresh_in_progress = False

    @staticmethod
    def iana_to_posix_tz(iana_tz):
        """Convert an IANA timezone name to a POSIX TZ string for ESP32 firmware.

        TZif v2/v3 binary files embed the POSIX TZ string as the last newline-delimited
        record. This method looks up the tzfile in the pytz package's bundled
        ``zoneinfo`` directory and reads the string directly — no lookup table
        required, works for any valid zone.

        Args:
            iana_tz: IANA timezone string (e.g. "Europe/London").

        Returns:
            POSIX TZ string (e.g. "GMT0BST,M3.5.0/1,M10.5.0"), or "UTC0" on failure.
        """

        iana_tz = str(iana_tz)
        rel_path = iana_tz.replace("/", os.sep)
        pytz_zones = os.path.join(os.path.dirname(_pytz.__file__), "zoneinfo")
        path = os.path.join(pytz_zones, rel_path)

        if os.path.isfile(path):
            try:
                with open(path, "rb") as f:
                    data = f.read()
                # TZif v2/v3: POSIX string is appended after the main data block as \nSTRING\n
                if data[:4] == b"TZif" and data[4:5] in (b"2", b"3") and data[-1:] == b"\n":
                    nl = data.rfind(b"\n", 0, -1)
                    if nl >= 0:
                        posix = data[nl + 1 : -1].decode("ascii", errors="replace").strip()
                        if posix:
                            return posix
            except OSError:
                pass

        # Fall back: derive a no-DST POSIX string from the pytz UTC offset
        try:
            tz = _pytz.timezone(iana_tz)
            # Probe both hemispheres' winters to find standard time (smaller UTC offset).
            # Jan is winter in NH but summer in SH, so we take whichever probe gives the
            # smaller (less positive) offset — that is always the non-DST offset.
            dt_jan = datetime.datetime(2024, 1, 15, 12, 0, 0)
            dt_jul = datetime.datetime(2024, 7, 15, 12, 0, 0)
            off_jan = tz.utcoffset(dt_jan).total_seconds()
            off_jul = tz.utcoffset(dt_jul).total_seconds()
            std_dt = dt_jan if off_jan <= off_jul else dt_jul
            offset = tz.utcoffset(std_dt)
            total_minutes = int(offset.total_seconds() / 60)
            # POSIX sign is opposite to UTC offset; use divmod to avoid floor-division
            # errors on negative fractional offsets (e.g. UTC-03:30 → -210 min)
            posix_total_minutes = -total_minutes
            posix_hours, posix_mins = divmod(abs(posix_total_minutes), 60)
            if posix_total_minutes < 0:
                posix_hours = -posix_hours
            abbr = tz.tzname(std_dt) or "TZ"
            if posix_mins:
                return "{}{:d}:{:02d}".format(abbr, posix_hours, posix_mins)
            return "{}{:d}".format(abbr, posix_hours)
        except Exception:
            return "UTC0"

    @staticmethod
    def build_execution_plan(entries, plan_version, timezone, timestamp=None):
        """Build protobuf ExecutionPlan from a list of plan entry dicts.

        Args:
            entries: List of dicts with keys matching PlanEntry fields.
            plan_version: Monotonic version number.
            timezone: IANA timezone string (e.g. "Europe/London") — converted to POSIX format internally.
            timestamp: Epoch seconds to stamp the plan with (the component passes its wall clock); the system clock when None.

        Returns:
            Serialized protobuf bytes.
        """
        plan = pb.ExecutionPlan()
        plan.timestamp = int(time.time() if timestamp is None else timestamp)
        plan.plan_version = plan_version
        plan.timezone = GatewayMQTT.iana_to_posix_tz(timezone)

        for entry_dict in entries:
            pe = plan.entries.add()
            pe.enabled = entry_dict.get("enabled", True)
            pe.start_hour = entry_dict.get("start_hour", 0)
            pe.start_minute = entry_dict.get("start_minute", 0)
            pe.end_hour = entry_dict.get("end_hour", 0)
            pe.end_minute = entry_dict.get("end_minute", 0)
            pe.mode = entry_dict.get("mode", 0)
            pe.power_w = entry_dict.get("power_w", 0)
            pe.target_soc = entry_dict.get("target_soc", 0)
            pe.days_of_week = entry_dict.get("days_of_week", 0x7F)
            pe.use_native = entry_dict.get("use_native", False)

        return plan.SerializeToString()

    @staticmethod
    def extract_jwt_expiry(jwt_token):
        """Extract the exp claim from a JWT without verifying signature.

        Args:
            jwt_token: JWT string (header.payload.signature).

        Returns:
            Unix timestamp of expiry, or 0 if parsing fails.
        """
        import base64

        try:
            parts = jwt_token.split(".")
            if len(parts) != 3:
                return 0
            # Add padding
            payload_b64 = parts[1] + "=" * (4 - len(parts[1]) % 4)
            payload = json.loads(base64.urlsafe_b64decode(payload_b64))
            return payload.get("exp", 0)
        except Exception:
            return 0

    @staticmethod
    def token_needs_refresh(exp_epoch, now=None):
        """Check if token should be refreshed (1 hour before expiry).

        Args:
            exp_epoch: Unix timestamp of token expiry.
            now: Current epoch seconds (the component passes its wall clock); the system clock when None.

        Returns:
            True if token expires within 1 hour.
        """
        return (exp_epoch - int(time.time() if now is None else now)) < 3600

    @staticmethod
    def build_command(command, **kwargs):
        """Build JSON command string for ad-hoc control.

        Args:
            command: Command name (set_charge_enable, set_charge_rate, etc.)
            **kwargs: Command-specific fields (mode, power_w, target_soc).

        Returns:
            JSON string ready to publish to /command topic.
        """
        cmd = {
            "command": command,
            "command_id": "PBAT" + str(kwargs.get("command_id", 0)),
        }

        if "mode" in kwargs:
            cmd["mode"] = kwargs["mode"]
        if "power_w" in kwargs:
            cmd["power_w"] = kwargs["power_w"]
        if "target_soc" in kwargs:
            cmd["target_soc"] = kwargs["target_soc"]
        if "charge_cap_w" in kwargs:
            cmd["charge_cap_w"] = kwargs["charge_cap_w"]
        if "discharge_cap_w" in kwargs:
            cmd["discharge_cap_w"] = kwargs["discharge_cap_w"]
        if "schedule_json" in kwargs:
            cmd["schedule_json"] = kwargs["schedule_json"]
        if "enable" in kwargs:
            cmd["enable"] = bool(kwargs["enable"])
        if "serials" in kwargs:
            cmd["serials"] = list(kwargs["serials"])
        if "serial" in kwargs:
            # The value here is the inverter serial (e.g. "CH2330G499"), not the
            # dongle serial, so the wire key is "serial". The gateway resolver
            # matches either the dongle or the inverter serial, and firmware
            # accepts both "serial" and "dongle_serial" — do not rename this to
            # "dongle_serial" (it would mislabel an inverter serial).
            cmd["serial"] = kwargs["serial"]

        return json.dumps(cmd)
