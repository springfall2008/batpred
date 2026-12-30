# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Sigenergy Cloud API integration component.

REST polling client for Sigenergy inverters (Sigenstor) with OAuth2 Client
Credentials authentication.  Publishes realtime energy-flow and battery state
to Home Assistant entities and issues charge/discharge/eco commands via the
Sigenergy MQTT broker.

Authentication is via the Key-based endpoint:
  POST /openapi/auth/login/key  {"key": base64(AppKey:AppSecret)}

Data endpoints used:
  GET  /openapi/system                                   — system list
  GET  /openapi/system/{systemId}/devices                — device inventory
  GET  /openapi/systems/{systemId}/energyFlow            — realtime power & SOC
  GET  /openapi/systems/{systemId}/summary               — daily/lifetime yield
  GET  /openapi/systems/{systemId}/v1/history             — lifetime energy totals (Sankey nodes)
  GET  /openapi/instruction/{systemId}/settings          — current operating mode

Control endpoints:
  MQTT openapi/instruction/mode                          — switch operating mode (MSC/FFG)
  MQTT openapi/instruction/command                       — charge / discharge / idle (via MQTT broker)

The MQTT broker hostname is derived from the REST base URL (same host, port 8883, TLS).
Authentication to the MQTT broker uses app_key as username and the current
access_token as password.

The component maps onto the existing 'SIG' inverter type already defined in
config.py so no changes are needed there.

Registered in components.py under key 'sigenergy'.


Example apps.yaml config:

  sigenergy_system_id: 'TESTA1700000000'
  sigenergy_app_key: !secret sigenergy_app_key
  sigenergy_app_secret: !secret sigenergy_app_secret
  sigenergy_client_pem: !secret sigenergy_client_pem
  sigenergy_client_key: !secret sigenergy_client_key
  sigenergy_ca_pem: !secret sigenergy_ca_pem
  sigenergy_automatic: True


TODO:
- Need a way for the user to toggle onboard vs offboard as when onboard they can't control in the app.
- Need to check why test system reports as 24kw max battery rate but 12kw inverter limit, is this real?

"""

import argparse
import asyncio
import base64
import json
import math
import random
import ssl
import tempfile
import traceback
import os

try:
    import aiohttp
    HAS_AIOHTTP = True
except ImportError:
    aiohttp = None
    HAS_AIOHTTP = False

try:
    import aiomqtt
    HAS_AIOMQTT = True
except ImportError:
    aiomqtt = None
    HAS_AIOMQTT = False

from datetime import datetime, timedelta, timezone
from axle import fetch_axle_active
from bindings import SUMMED_SETTINGS, WRITTEN_TUNING, slot_value
from component_base import ComponentBase, writes
from coordinator import charger_record, inverter_record
from mock_base import MockBase as SharedMockBase
from oauth_mixin import OAuthMixin, TOKEN_REFRESH_THRESHOLD
from predbat_metrics import record_api_call


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SIGENERGY_DEFAULT_BASE_URL = "https://openapi-eu.sigencloud.com"  # cspell:disable-line
SIGENERGY_DEFAULT_MQTT_HOST = "mqtt-eu.sigencloud.com"  # cspell:disable-line
SIGENERGY_TIMEOUT = 20                # seconds per HTTP request
SIGENERGY_MAX_RETRIES = 5  # must be >= len(SIGENERGY_RATE_LIMIT_BACKOFF) for full backoff coverage
SIGENERGY_COMMAND_RETRY_DELAY = 2.0

# Sigenergy API response codes
SIGENERGY_CODE_SUCCESS = 0
SIGENERGY_CODE_PARAM_ILLEGAL = 1000
SIGENERGY_CODE_WRONG_SERIAL = 1101
SIGENERGY_CODE_REGISTRATION_INCOMPLETE = 1102
SIGENERGY_CODE_IN_OTHER_VPP = 1103
SIGENERGY_CODE_DEVICE_OFFLINE = 1104
SIGENERGY_CODE_SOFTWARE_NO_VPP = 1105
SIGENERGY_CODE_STATION_NOT_FOUND = 1106
SIGENERGY_CODE_AIO_INVERTER_ONLY = 1107
SIGENERGY_CODE_STATION_INFO_NOT_FOUND = 1108
SIGENERGY_CODE_RPC_FAIL = 1109
SIGENERGY_CODE_INTERFACE_CURRENT_LIMITED = 1110
SIGENERGY_CODE_STATION_NOT_PERMITTED = 1111
SIGENERGY_CODE_IN_OTHER_VPP_EVERGEN = 1112
SIGENERGY_CODE_SYSTEM_PENDING_REVIEW = 1116 # Guess, seems to give this until user approves onboarding
SIGENERGY_CODE_ACCESS_RESTRICTION = 1201
SIGENERGY_CODE_CLIENT_NOT_FOUND = 1301
SIGENERGY_CODE_STATION_STATUS_ANOMALY = 1302
SIGENERGY_CODE_CLIENT_EXISTS = 1303
SIGENERGY_CODE_FIRMWARE_MISMATCH = 1304
SIGENERGY_CODE_NO_PERMISSION_STATION = 1401
SIGENERGY_CODE_NO_PERMISSION = 1402
SIGENERGY_CODE_COMMAND_FAILED = 1501
SIGENERGY_CODE_INTERNAL_ERROR = 1502
SIGENERGY_CODE_ANTI_BACKFLOW_ENABLED = 1503
SIGENERGY_CODE_PEAK_SHAVING_ENABLED = 1504
SIGENERGY_CODE_INVITATION_INVALID = 1600
SIGENERGY_CODE_ACCOUNT_SYSTEM_ERROR = 1601
SIGENERGY_CODE_ACCOUNT_ALREADY_REGISTERED = 1602
SIGENERGY_CODE_ACCOUNT_UNREVIEWED = 1603
SIGENERGY_CODE_DEVELOPER_NOT_APPROVED = 1604
SIGENERGY_CODE_STATION_INFO_NOT_FOUND_TOP = 13001  # Top-level "station info not found", seen for a mistyped system ID (#5691)
SIGENERGY_TOKEN_EXPIRY_BUFFER = 600   # refresh token 10 min before expiry
SIGENERGY_MIN_REQUEST_INTERVAL = 6.0  # enforce ≥10 req/min API limit
SIGENERGY_POLL_INTERVAL = 300         # realtime data poll every 5 minutes
SIGENERGY_HOLD_DURATION_MIN = 15      # hold commands lapse after this unless resent (apply_controls resends every ~5 min), so a
                                      # hold left behind when Predbat stops sending does not keep the battery idle for 12 hours
SIGENERGY_MQTT_STALE_SECONDS = 300    # an MQTT period reading older than this on arrival is stale - poll REST instead
# MQTT counts as keeping energy_flow live if a message arrived within this long. Wider than the poll
# interval because the broker's ~5 min period cadence jitters to ~410s: a 300s window sent REST polls
# on healthy feeds, and REST energyFlow is the weaker source (no third-party PV, for one).
SIGENERGY_MQTT_FRESH_SECONDS = 450
SIGENERGY_LOAD_DAYS = 14
SIGENERGY_VPP_RECLAIM_INTERVAL = 60   # re-assert VPP ownership every minute (see _manage_vpp_registration)
SIGENERGY_DEVICE_POLL_INTERVAL = 1800  # device list refresh every 30 minutes
SIGENERGY_RATE_LIMIT_BACKOFF = [15, 30, 60, 120, 480]  # seconds to wait after code 1201
# Seconds before the login endpoint is tried again after it rejects the key (1201 Access restriction,
# 2036 requested too frequently, bad credentials). Every request, MQTT command and broker login needs a
# token, so without this each one re-posted the login at once - several times a minute per client, which
# keeps a throttled key throttled. Escalates per consecutive rejection, capped at the last step.
SIGENERGY_AUTH_REJECT_BACKOFF = [60, 120, 300]  # the cap bounds how long control stays lost after the key is accepted again
SIGENERGY_AUTH_REJECT_JITTER = 0.2  # up to this fraction added to each cooldown so many clients do not retry in lockstep
SIGENERGY_BATTERY_NOMINAL_VOLTAGE_V = 28.8  # 8S LiFePO4 pack: 8 × 3.6V; used to convert ratedEnergy (Ah) → kWh
SIGENERGY_RATED_ENERGY_AH_THRESHOLD = 100.0  # a ratedEnergy above this is Ah (e.g. 314), below it kWh (e.g. 9.04) - see _get_battery_capacity_kwh
SIGENERGY_MQTT_PORT = 8883             # TLS MQTT port on the Sigenergy broker
SIGENERGY_MQTT_RESUBSCRIBE_DELAY = 5   # seconds between cancelling and re-requesting the change push (see _mqtt_listener_loop)
SIGENERGY_MQTT_RESTORE_TIMEOUT = 10  # maximum additional wait for interrupted subscription setup

# MQTT topic patterns — format with app_key and system_id
SIGENERGY_MQTT_TOPIC_CHANGE = "openapi/change/{app_key}/{system_id}"    # system data (device state)
SIGENERGY_MQTT_TOPIC_PERIOD = "openapi/period/{app_key}/{system_id}"    # telemetry data
SIGENERGY_MQTT_TOPIC_ALARM = "openapi/alarm/{app_key}/{system_id}"      # alarm data
SIGENERGY_MQTT_TOPIC_UNSUBSCRIBE_CHANGE = "openapi/unsubscription/change"  # cancel change push (see _mqtt_listener_loop)
SIGENERGY_MQTT_TOPIC_COMMAND = "openapi/instruction/command"            # battery command publish
SIGENERGY_MQTT_TOPIC_MODE = "openapi/instruction/mode"                  # V1 operating mode switch (MQTT)
MQTT_RC_NO_MATCHING_SUBSCRIBERS = 0x10  # MQTT 5 PUBACK: accepted, but no client is subscribed so the message went nowhere

# Payload keys masked before a payload is written to the log. The MQTT command payloads
# carry the live accessToken (it doubles as the MQTT broker password), and Predbat logs are
# routinely pasted into GitHub issues, so anything credential-bearing has to be masked first.
SIGENERGY_LOG_REDACT_KEYS = ("accessToken", "refreshToken", "appKey", "appSecret", "password", "token", "key")

# Operating mode enums (REST mode switch endpoint — MSC and FFG only; NBI is not used)
SIGENERGY_MODE_MSC = 0   # Maximum Self-Consumption (eco)
SIGENERGY_MODE_FFG = 5   # Fully Feed-in to Grid
SIGENERGY_MODE_VPP = 6   # VPP mode
SIGENERGY_MODE_NBI = 8   # NorthBound (defined for completeness; not switched to by this component)

# Modes that mean a third party is driving the inverter rather than the owner's app.
# A Sigenergy accepts one controller at a time, so finding the system in one of these
# means Predbat's VPP registration has been displaced — see _manage_vpp_registration.
SIGENERGY_THIRD_PARTY_MODES = (SIGENERGY_MODE_NBI,)

# Human-readable names for operationalMode integer values
SIGENERGY_MODE_NAMES = {
    0: "Maximum Self-Consumption",
    5: "Fully Feed-in to Grid",
    6: "VPP",
    8: "Northbound Integration",
}

# API mode name strings for the V1 MQTT switch-mode endpoint (openapi/instruction/mode).
# The 'mode' field takes these string values from the Operational Mode Enum.
SIGENERGY_MODE_API_NAMES = {
    SIGENERGY_MODE_MSC: "MSC",
    SIGENERGY_MODE_FFG: "FFG",
    SIGENERGY_MODE_VPP: "VPP",
    SIGENERGY_MODE_NBI: "NBI",
}

# Human-readable names for systemStatus integer values
SIGENERGY_SYSTEM_STATUS_NAMES = {
    0: "Off",
    1: "Online",
    2: "Standby",
    3: "Fault",
}

# Battery command activeMode strings
SIGENERGY_ACTIVE_MODE_CHARGE = "charge"
SIGENERGY_ACTIVE_MODE_DISCHARGE = "discharge"
SIGENERGY_ACTIVE_MODE_IDLE = "idle"
SIGENERGY_ACTIVE_MODE_SELF = "selfConsumption"
SIGENERGY_ACTIVE_MODE_SELF_GRID = "selfConsumption-grid"

# Device type strings returned by the device-list endpoint
SIGENERGY_DEVICE_INVERTER = "Inverter"
SIGENERGY_DEVICE_AIO = "AIO"

# The SIGCLOUD INVERTER_DEF row's behaviour, stated in every discovery record so the record alone rebuilds
# the row (coordinator.inverter_definition()).
SIGENERGY_CAPABILITIES = {
    "support_charge_freeze": True,
    "support_discharge_freeze": True,
    "support_feedin_first": False,
    "can_span_midnight": True,
    "charge_discharge_with_rate": False,
    "charge_control_immediate": False,
    "target_soc_used_for_discharge": False,
}

# The format the inverter_time sensor publishes ("2026-11-01T21:30:00+00:00"), reported in discovery records
SIGENERGY_DISCOVERY_CLOCK_FORMAT = "%Y-%m-%dT%H:%M:%S%z"
SIGENERGY_DEVICE_BATTERY = "Battery"
SIGENERGY_DEVICE_GATEWAY = "Gateway"
SIGENERGY_DEVICE_METER = "Meter"

# Time options for schedule selects (HH:MM:SS, one per minute)
_BASE_TIME = datetime.strptime("00:00:00", "%H:%M:%S")
SIGENERGY_OPTIONS_TIME = [(_BASE_TIME + timedelta(seconds=m * 60)).strftime("%H:%M:%S") for m in range(0, 24 * 60)]

# Sankey node IDs returned by the /v1/history endpoint (level=Lifetime), mapped to the
# entity slug and friendly name used to publish each as a lifetime-cumulative kWh sensor.
# There is no native "today" load/import/export sensor on the Sigenergy Cloud API, so
# Predbat is wired to these ever-growing totals — the same pattern used for lifetime
# energy counters on other inverter brands, where load_today/import_today/export_today
# derive "today" by diffing against midnight rather than reading a daily-reset sensor.
SIGENERGY_HISTORY_NODES = [
    ("TO_LOAD", "load_lifetime", "Load Lifetime"),
    ("FROM_GRID", "grid_import_lifetime", "Grid Import Lifetime"),
    ("TO_GRID", "grid_export_lifetime", "Grid Export Lifetime"),
    ("FROM_SOLAR", "pv_lifetime", "PV Lifetime"),
    ("FROM_THIRD_PARTY_INV", "third_party_pv_lifetime", "Third-Party PV Lifetime"),
    ("TO_BATTERY", "battery_charge_lifetime", "Battery Charge Lifetime"),
    ("FROM_BATTERY", "battery_discharge_lifetime", "Battery Discharge Lifetime"),
    ("TO_EVDC", "ev_charge_lifetime", "EV Charge Lifetime"),
    ("FROM_EVDC", "ev_discharge_lifetime", "EV Discharge Lifetime"),
    # The Sigen EV AC charger (EVAC). Published as 0 when a system's history has no such node.
    ("TO_EVAC", "ac_ev_charge_lifetime", "AC EV Charge Lifetime"),
    # TO_EVDC again under its own name, for car_charging_energy. ev_charge_lifetime above has recorder history
    # from before load_lifetime included the DC charger, so subtracting it would take the car out of days whose
    # load never held it. This sensor starts with no history, so only charges that load_lifetime also holds count.
    ("TO_EVDC", "dc_ev_charge_lifetime", "DC EV Charge Lifetime"),
]

# Sankey nodes summed into the published load_lifetime. TO_LOAD leaves the AC charger out - a
# lifetime sankey balanced only with TO_EVAC beside it, and an hour holding an 8-minute 22kW charge
# showed import 6.48 = TO_LOAD 2.43 + battery charge 1.33 + 2.72 kWh that the charger's own meter
# recorded. But grid import and the live load power (MQTT derives it as pv + battery - grid) both
# include the charger, so it is added back: load history then agrees with them, and
# car_charging_energy (TO_EVAC, from the charger's discovery record, _ev_chargers()) subtracts the car exactly once.
# TO_LOAD leaves the DC charger (TO_EVDC) out too. On a DC-charger site two overnight car charges balanced
# only with TO_EVDC as its own branch: import 17.99 + battery discharge 0.15 = 18.14 kWh against TO_LOAD 4.78
# + TO_EVDC 12.92 + battery charge 0.44 = 18.14, and 41.31 + 0.21 = 41.52 against 15.11 + 26.24 + 0.18 = 41.53.
# It is added for the same reason, and subtracted through the DC charger's dc_ev_charge_lifetime.
SIGENERGY_LOAD_NODES = ("TO_LOAD", "TO_EVAC", "TO_EVDC")

# The EV chargers a system can have: (its lifetime node, the kind in its discovery device_id, the sensor of its lifetime energy)
SIGENERGY_EV_CHARGERS = (("TO_EVAC", "evac", "ac_ev_charge_lifetime"), ("TO_EVDC", "evdc", "dc_ev_charge_lifetime"))

# Lifetime kWh a PV source (FROM_SOLAR or FROM_THIRD_PARTY_INV) must have produced to count as
# fitted. Keeps a few stray Wh of native PV on an AC-coupled install (seen: 0.08kWh) from reading
# as DC strings.
SIGENERGY_PV_PRESENT_KWH = 1.0

# Storage cache keys for poll-interval system state persisted between restarts (see
# load_cached_data()). System/device discovery is deliberately excluded — it is always
# re-fetched fresh on startup.
SIGENERGY_CACHE_KEYS = ["energy_flow", "daily_summary", "history_totals", "onboard_status", "grid_export", "device_cutoffs", "inverter_ceilings"]
SIGENERGY_CACHE_EXPIRY_DAYS = 1
# Plant settings that only an openapi/change snapshot reports - kept for longer so a missed snapshot
# doesn't silently drop the export limit and SoC cut-offs back to their defaults. The inverter's
# reported power ceilings come in period messages, which carry only the fields that changed, so a
# fixed ceiling may not be sent again after a restart: they are kept the same way.
SIGENERGY_SETTINGS_CACHE_KEYS = ["grid_export", "device_cutoffs", "inverter_ceilings"]
SIGENERGY_SETTINGS_CACHE_EXPIRY_DAYS = 28

# MQTT period fields holding the inverter's own maximum active power, by Predbat's direction name (#5784)
SIGENERGY_INVERTER_CEILING_FIELDS = {"charge": "inverterMaxAbsorptionActivePowerW", "discharge": "inverterMaxFeedInActivePowerW"}
# A reported ceiling more than this many times the inverters' rating is taken as a bad reading and ignored
SIGENERGY_INVERTER_CEILING_MAX_RATIO = 1.5

# Settings whose apps.yaml value wins over the system's, as the previous automatic configuration bound them with
# set_arg_auto(overwrite=False). inverter_limit_charge and inverter_limit_discharge were bound that way too, but are
# reported tuning (bindings.WRITTEN_TUNING), whose user value the coordinator keeps already.
SIGENERGY_KEEP_USER_SETTINGS = ("export_limit", "battery_min_soc")
# inverter_type values (lowercased) of a slot written by hand for a Sigenergy system: the Modbus template's SIG, or SIGCLOUD
SIGENERGY_INVERTER_TYPES = ("sig", "sigcloud")

# Inverter args bound to the component's control entities - by the discovery coordinator from each record's entities
# with sigenergy_automatic on. With it off, the component sends commands only if at least one of these names one of
# them (GH#4894).
SIGENERGY_CONTROL_ARGS = (
    "charge_start_time",
    "charge_end_time",
    "charge_limit",
    "scheduled_charge_enable",
    "charge_rate",
    "discharge_start_time",
    "discharge_end_time",
    "discharge_target_soc",
    "scheduled_discharge_enable",
    "discharge_rate",
)

# Sentinel returned by _request() when the API responds with code=0 but an empty/null data field.
# Distinguishes "success with no payload" from None which always means "request failed".
_SIGENERGY_OK = object()


def _safe_float(value, default=0.0):
    """Convert value to float with a fallback default."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_int(value, default=0):
    """Convert value to int with a fallback default."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _mqtt_ack_result(code):
    """Interpret the reason code from an MQTT SUBACK or PUBACK.

    paho-mqtt reports these as ReasonCode objects (value >= 0x80 is a refusal). An MQTT 3.1.1
    PUBACK carries no code at all, so None means the broker acknowledged without saying more.

    Returns:
        (ok, text) - ok is False when the broker refused, text is a human-readable description.
    """
    if code is None:
        return True, "acknowledged (no reason code)"
    value = _safe_int(getattr(code, "value", code), default=None)
    if value is None:
        return False, "unrecognised reason code {}".format(code)
    return value < 0x80, "{} (0x{:02x})".format(code, value)


def _mqtt_properties_text(properties):
    """Render the MQTT 5 properties carried on an ack (reason string, server reference, ...) as text.

    aiomqtt discards these, but they are where a broker explains a refusal or points at another
    server.  Returns "" when there are none (always the case under MQTT 3.1.1).
    """
    if properties is None:
        return ""
    try:
        values = properties.json()
    except Exception:
        return str(properties)
    return ", ".join("{}={}".format(key, value) for key, value in values.items() if value not in (None, "", [], {}))


def _chain_paho_callback(client, name, record):
    """Have record(*args) see each call of paho callback `name` on an aiomqtt client, before aiomqtt does.

    aiomqtt installs its own paho callbacks and keeps only part of what they receive (it drops
    PUBACK reason codes and every MQTT 5 property), so the probes chain in front of it.  Install
    before connecting to see on_connect.

    Returns:
        True when the callback was chained, False when the client has no such callback.
    """
    paho_client = getattr(client, "_client", None)
    original = getattr(paho_client, name, None)
    if original is None:
        return False

    def _chained(*args):
        """Record the call, then hand it on to aiomqtt."""
        record(*args)
        original(*args)

    setattr(paho_client, name, _chained)
    return True


def topic_scan_summary(report):
    """Turn a mqtt_topic_scan() report into readable lines.

    Args:
        report: Dict returned by SigenergyAPI.mqtt_topic_scan().

    Returns:
        List of lines: connection, each filter granted or refused, each publish ack, and every
        topic seen with its message count and whether it was retained.
    """
    lines = []
    if not report.get("connected"):
        lines.append("x Could not connect to the MQTT broker: {}".format(report.get("error") or "unknown error"))
        return lines
    lines.append("+ Connected using MQTT {}{}".format(report.get("protocol"), " - CONNACK {}".format(report["connack"]) if report.get("connack") else ""))
    if report.get("ack_capture") is False:
        lines.append("x Could not hook paho's callbacks - PUBACK codes, reason strings and CONNACK properties below are missing, not absent")

    granted = [sub for sub in report.get("subscribe", []) if sub["ok"]]
    refused = [sub for sub in report.get("subscribe", []) if not sub["ok"]]
    lines.append("Subscriptions: {} granted, {} refused".format(len(granted), len(refused)))
    for sub in report.get("subscribe", []):
        lines.append("  {} {:<40} {}".format("+" if sub["ok"] else "x", sub["filter"], sub["reason"]))
    for pub in report.get("publish", []):
        lines.append("  {} publish {:<32} {}".format("+" if pub["ok"] else "x", pub["topic"], pub["reason"]))
    if report.get("error"):
        lines.append("x Connection dropped: {}".format(report["error"]))

    topics = report.get("topics", {})
    if topics:
        lines.append("Topics seen in {}s ({} message(s)):".format(report.get("listen_seconds"), sum(entry["count"] for entry in topics.values())))
        for topic, entry in sorted(topics.items(), key=lambda item: -item[1]["count"]):
            lines.append("  {:>5}  {}{}".format(entry["count"], topic, "  (retained)" if entry["retained"] else ""))
    else:
        lines.append("x No messages on any granted filter in {}s".format(report.get("listen_seconds")))
    return lines


def command_probe_verdict(report):
    """Turn a mqtt_command_probe() report into a pass/fail verdict with explanatory lines.

    Args:
        report: Dict returned by SigenergyAPI.mqtt_command_probe().

    Returns:
        (ok, lines) - ok is True only when the broker took the connection, every subscription
        and every command, and pushed at least one message back during the listen window.
    """
    lines = []
    if not report.get("connected"):
        lines.append("x Could not connect to the MQTT broker: {}".format(report.get("error") or "unknown error"))
        return False, lines

    ok = True
    protocol = report.get("protocol")
    lines.append("+ Connected to the MQTT broker using MQTT {}".format(protocol))

    for sub in report.get("subscribe", []):
        if not sub["ok"]:
            ok = False
            lines.append("x Broker refused subscription to {}: {}".format(sub["topic"], sub["reason"]))
    if ok and report.get("subscribe"):
        lines.append("+ Broker granted all {} topic subscriptions".format(len(report["subscribe"])))

    commands = [pub for pub in report.get("publish", []) if pub["topic"] == SIGENERGY_MQTT_TOPIC_COMMAND]
    for pub in report.get("publish", []):
        if not pub["ok"]:
            ok = False
            lines.append("x Broker refused publish to {}: {}".format(pub["topic"], pub["reason"]))
    if not commands:
        ok = False
        lines.append("x No command was published")
    elif all(pub["ok"] for pub in commands):
        if protocol == "V5":
            lines.append("+ Broker accepted {} command(s): {}".format(len(commands), commands[0]["reason"]))
        else:
            lines.append("~ Broker acknowledged {} command(s), but MQTT 3.1.1 cannot report a refused publish - check the battery responded".format(len(commands)))

    # 0x10 is a success code in MQTT 5, but for these topics the subscriber is Sigenergy's own backend - with
    # none attached the broker accepts the message and discards it.  Warn rather than fail: a broker that feeds
    # its backend through a rule engine rather than a subscription would also answer 0x10.
    unheard = [pub["topic"] for pub in report.get("publish", []) if pub.get("no_subscribers")]
    if unheard:
        lines.append("~ Broker reports no subscribers (0x10) for {} - nothing at Sigenergy appears to be listening, so these were probably discarded; check the battery responded".format(", ".join(sorted(set(unheard)))))

    if report.get("ack_capture") is False:
        ok = False
        lines.append("x Could not capture the broker's PUBACK reason codes (aiomqtt's paho client not reachable) - the publish results above are unverified")

    if report.get("error"):
        ok = False
        lines.append("x Connection dropped during the test: {}".format(report["error"]))

    messages = report.get("messages", [])
    if messages:
        lines.append("+ Received {} message(s) from the broker in {}s".format(len(messages), report.get("listen_seconds")))
    else:
        ok = False
        lines.append("x No messages received in {}s - the broker is not pushing data for these systems".format(report.get("listen_seconds")))
    return ok, lines


class SigenergyAPI(ComponentBase, OAuthMixin):
    """Sigenergy Cloud API component for Predbat.

    Polls the Sigenergy OpenAPI for realtime energy-flow data and battery
    state, publishes Home Assistant entities, and applies charge/discharge
    control commands on behalf of Predbat's planner.
    """

    automatic_config_done = False  # Opted in to the discovery coordinator, so run() does not ask again
    automatic_unavailable_warned = False  # Warned that there is no coordinator to configure the systems
    automatic_check_logged = frozenset()  # The checker's lines already logged, replaced (never mutated) as lines are added

    def initialize(self, app_key, app_secret=None, base_url=None, mqtt_host=None, ca_cert=None, client_cert=None, client_key=None, system_id=None, automatic=False, enable_controls=True, auth_method=None, **kwargs):
        """Initialise the Sigenergy API component.

        Args:
            app_key: Sigenergy Application Key (from Control Center → Settings).
            app_secret: Sigenergy Application Secret. Required for the default
                        "api_key" auth method, unused with "oauth".
            base_url: Override the API base URL (default: SIGENERGY_DEFAULT_BASE_URL).
            mqtt_host: Override the MQTT broker hostname (default: derived from SIGENERGY_DEFAULT_MQTT_HOST
                       by replacing the regional prefix to match *base_url*).
            ca_cert: PEM text of the CA certificate for verifying the broker's TLS certificate.
            client_cert: PEM text of the client certificate for mutual TLS authentication.
            client_key: PEM text of the client private key for mutual TLS authentication.
            system_id: Optional system ID filter.  When None all authorised
                       systems are used.  When a string or list, only matching
                       systems are used.
            automatic: When True, call set_arg() to wire Predbat config to the
                       published entity IDs on first run.
            enable_controls: When True, apply charge/discharge commands.
            auth_method: "api_key" (default) logs in with app_key + app_secret.
                         "oauth" never logs in: the access token comes from the
                         oauth-refresh service (see OAuthMixin), which can share
                         one token between many clients of the same app key.
                         The first token is fetched on first use.
        """

        if not HAS_AIOHTTP:
            raise ImportError("SigenergyAPI requires the 'aiohttp' package: pip install aiohttp")
        if not HAS_AIOMQTT:
            raise ImportError("SigenergyAPI requires the 'aiomqtt' package: pip install aiomqtt")

        self.app_key = app_key
        self.app_secret = app_secret
        self.base_url = (base_url or SIGENERGY_DEFAULT_BASE_URL).rstrip("/")
        # MQTT broker is on a dedicated host separate from the REST endpoint.
        # Derive it from the REST hostname by replacing the 'openapi-' prefix with 'mqtt-'
        # (e.g. openapi-eu.sigencloud.com → mqtt-eu.sigencloud.com) unless overridden.
        if mqtt_host:
            self.mqtt_host = mqtt_host
        else:
            rest_host = self.base_url.replace("https://", "").replace("http://", "").rstrip("/")
            self.mqtt_host = rest_host.replace("openapi-", "mqtt-", 1) if rest_host.startswith("openapi-") else SIGENERGY_DEFAULT_MQTT_HOST
        self.mqtt_port = SIGENERGY_MQTT_PORT
        self.ca_cert = ca_cert or self.get_arg("sigenergy_ca_pem", None)
        self.client_cert = client_cert or self.get_arg("sigenergy_client_pem", None)
        self.client_key = client_key or self.get_arg("sigenergy_client_key", None)
        self.automatic = automatic
        self.enable_controls = enable_controls
        # Systems already warned that no inverter control arg points at their control entities
        self._unbound_controls_warned = set()

        # Normalise system_id filter to a set (empty = all systems)
        if system_id is None:
            self.system_id_filter = set()
        elif isinstance(system_id, (list, tuple)):
            self.system_id_filter = set(system_id)
        else:
            self.system_id_filter = {str(system_id)}

        # Token state. With auth_method "oauth" OAuthMixin owns both, and token_expires_at is then
        # UNIX time (the refresh service's expiry), not monotonic.
        self.access_token = None
        self.token_expires_at = 0.0  # monotonic time (see monotonic()), not a UNIX timestamp
        self._init_oauth(auth_method, None, None, "sigenergy")
        self._oauth_rejected_token = None  # oauth: the token last refused with 401, never handed out again
        if self.auth_method != "oauth":
            self.token_expires_at = 0.0
            if not app_secret:
                self.log("Warn: SigenergyAPI: sigenergy_app_secret is not set, logins will fail (set it, or use sigenergy_auth_method: oauth)")

        # Data stores keyed by systemId
        self.systems = {}         # systemId → system info dict
        self._unconfirmed_systems = set()  # configured systems discover_systems() could not confirm either way (throttled / request failed)
        self._not_onboarded = set()  # configured systems whose device list was refused with HTTP 403 - not authorised, so onboard
        self._grid_load_unknown_warned = set()  # systems warned that the realtimeInfo fallback is publishing placeholder grid/load 0s
        self.devices = {}         # systemId → list of device dicts
        self.energy_flow = {}     # systemId → latest energyFlow dict
        self.system_status = {}   # systemId → latest systemStatus dict
        self.daily_summary = {}   # systemId → latest summary dict
        self._load_request = None
        self._load_cache_snapshot = {}
        self.history_totals = {}  # systemId → {sankey node id: lifetime kWh total}
        self.ev_chargers_logged = None  # The last line _log_ev_chargers() logged
        self.mqtt_period_raw = {}  # systemId → merged raw 'period' fields (MQTT only sends fields that changed)
        self.current_mode = {}    # systemId → energyStorageOperationMode int
        self.last_contended_by = {}  # systemId → mode name of the controller that last displaced Predbat
        self._axle_standoff_logged = {}  # systemId → True while the Axle stand-down has been announced
        self._offboard_vpp_exit_done = set()  # systemIds confirmed out of VPP ahead of an offboard
        self._offboard_done = set()           # systemIds successfully offboarded this process
        self.onboard_status = {}  # systemId → onboarding status string (published for the SaaS UI)
        self.grid_export = {}     # systemId → {"antiReflux": "on"/"off", "gridMaxBackfeedPowerW": W} from openapi/change, cached
        self.device_cutoffs = {}  # systemId → {"backup": %, "discharge": %} from openapi/change, cached - the plant's own SoC floors
        self.inverter_ceilings = {}  # systemId → {"charge": W, "discharge": W} reported in openapi/period, cached

        # Age (datetime of last update) of each SIGENERGY_CACHE_KEYS category, used to avoid an
        # unnecessary API refresh on restart when the persisted cache is still fresh
        self.data_age = {}

        # Control state keyed by systemId
        self.controls = {}        # systemId → {charge: {…}, export: {…}, reserve: …}

        # Battery command de-duplication — keyed by systemId → (command_hash, startTime)
        self._last_battery_command = {}

        # Last non-zero API response code — set by _request for callers to inspect
        self._last_api_code = 0
        self._last_http_status = None  # HTTP status of the last _request() response that was not 200/201 (None when it succeeded or never got one)

        # Rate-limit tracking
        self._last_request_time = 0.0

        # Login cooldown after the auth endpoint rejects the key (see SIGENERGY_AUTH_REJECT_BACKOFF)
        self._auth_retry_at = 0.0  # monotonic time before which no login is attempted
        self._auth_failures = 0  # consecutive rejections, indexes the backoff schedule
        self._auth_lock = asyncio.Lock()  # one login in flight at a time

        # Delay between mode-switch and battery command (seconds); set to 0 in tests
        self._command_delay = 1.0

        # Background MQTT listener task
        self._mqtt_task = None
        self.last_mqtt_update = {}  # UNIX timestamp of last MQTT message received, keyed by system_id
        self.last_mqtt_mono = {}  # monotonic time of the same message, for the freshness window (a wall-clock step must not change it)
        self.mqtt_data_lag = {}  # seconds between the last MQTT period reading (statisticsTime) and its arrival, keyed by system_id
        self._tls_context = None  # cached SSLContext built once on first use

        self.log("SigenergyAPI: Initialised, base_url={}".format(self.base_url))

    # -----------------------------------------------------------------------
    # Authentication
    # -----------------------------------------------------------------------

    async def get_access_token(self):
        """Obtain or refresh the access token.

        Uses the Sigenergy key-based authentication endpoint:
          POST /openapi/auth/login/key  {"key": base64(AppKey:AppSecret)}

        The token is cached until within SIGENERGY_TOKEN_EXPIRY_BUFFER seconds
        of expiry (default 12 h lifetime).

        Transient network errors (timeout, connection error, bad HTTP status)
        are retried up to SIGENERGY_MAX_RETRIES times.  An API-level rejection
        (code != 0, e.g. 1201 Access restriction or wrong credentials) is not
        retried in-call; instead no login is attempted again until a cooldown
        from SIGENERGY_AUTH_REJECT_BACKOFF has passed, and calls made in the
        meantime return None without touching the network.

        With auth_method "oauth" no login is made here: the token is fetched
        from the oauth-refresh service (see _get_oauth_token).

        Returns:
            Access token string on success, None on failure.
        """
        if self.auth_method == "oauth":
            return await self._get_oauth_token()
        now = self.monotonic()
        if self.access_token and now < self.token_expires_at - SIGENERGY_TOKEN_EXPIRY_BUFFER:
            return self.access_token
        if now < self._auth_retry_at:
            return None

        # Single-flight: the MQTT listener and the REST paths run as separate tasks, so without the
        # lock both could post a login when the token lapses and double-count one rejection.
        async with self._auth_lock:
            now = self.monotonic()
            if self.access_token and now < self.token_expires_at - SIGENERGY_TOKEN_EXPIRY_BUFFER:
                return self.access_token
            if now < self._auth_retry_at:
                return None
            return await self._login_with_key(now)

    def _hold_off_oauth(self):
        """Wait one cooldown before asking the refresh service again after it gave no fresh token."""
        wait = SIGENERGY_AUTH_REJECT_BACKOFF[0]
        wait += wait * SIGENERGY_AUTH_REJECT_JITTER * random.random()
        self._auth_retry_at = self.monotonic() + wait
        self.log("Warn: SigenergyAPI: The OAuth refresh service gave no fresh token - asking again in {:.0f}s".format(wait))

    def _oauth_token_usable(self):
        """The held oauth token, unless it was refused with 401 or has reached its expiry (UNIX time in oauth mode)."""
        token = self.access_token
        if token and token != self._oauth_rejected_token and self.token_expires_at and self.wall_time() < self.token_expires_at:
            return token
        return None

    def _oauth_needs_renewal(self):
        """True once the held oauth token is inside the refresh window, on the component clock."""
        return not self.token_expires_at or self.wall_time() > self.token_expires_at - TOKEN_REFRESH_THRESHOLD

    def _oauth_needs_reauth(self):
        """True once the refresh service answered needs_reauth: only a reconnect fixes that, so stop asking."""
        return self.oauth_failed and self.oauth_failed_reason == "needs_reauth"

    async def _oauth_refresh(self, force):
        """One refresh through the refresh service; True if it produced a fresh token.

        Fresh means usable (not the token that was refused, not expired) and outside the refresh
        window. Anything else - a failure, no token, the refused token handed back, or one about to
        expire - holds off further refreshes for a cooldown. A needs_reauth answer is terminal
        and stops refreshes altogether (see _oauth_needs_reauth). That cooldown is the only backoff in
        oauth mode, so the refresh service is asked at most once per cooldown however many requests,
        401s and MQTT reconnects want a token. force names the refused token to the service (its
        token_hash), so it logs in again rather than serving it back.
        """
        await self._do_refresh(reason="401" if force else None)
        if self._oauth_needs_reauth():
            return False
        if self._oauth_token_usable() and not self._oauth_needs_renewal():
            self._oauth_rejected_token = None
            return True
        self._hold_off_oauth()
        return False

    async def _get_oauth_token(self):
        """The access token in oauth mode, refreshed through the refresh service when needed.

        While a cooldown runs, a held token that is still usable is handed out and nothing is asked.
        """
        if self._oauth_needs_reauth() or self.monotonic() < self._auth_retry_at:
            return self._oauth_token_usable()
        async with self._auth_lock:
            if self._oauth_needs_reauth() or self.monotonic() < self._auth_retry_at:
                return self._oauth_token_usable()
            if self._oauth_token_usable() and not self._oauth_needs_renewal():
                return self.access_token
            # Still holding the refused token: keep asking for a replacement, not for the same one.
            await self._oauth_refresh(force=bool(self.access_token) and self.access_token == self._oauth_rejected_token)
            return self._oauth_token_usable()

    async def _oauth_after_401(self, rejected_token):
        """A request was refused with 401 in oauth mode. Returns the token to retry with, or None."""
        async with self._auth_lock:
            if self.access_token and self.access_token != rejected_token:
                # Another task already replaced the refused token while this one waited for the lock;
                # forcing again would report the new token as refused. Use it only if it is not itself
                # refused or expired since.
                return self._oauth_token_usable()
            self._oauth_rejected_token = rejected_token
            if self._oauth_needs_reauth() or self.monotonic() < self._auth_retry_at:
                return None
            if await self._oauth_refresh(force=True):
                return self.access_token
            return None

    async def _login_with_key(self, now):
        """POST the key to the login endpoint and cache the token; the retry loop for get_access_token."""
        raw_key ="{}:{}".format(self.app_key, self.app_secret)
        encoded_key = base64.b64encode(raw_key.encode()).decode()
        url = "{}/openapi/auth/login/key".format(self.base_url)
        payload = {"key": encoded_key}

        self.log("SigenergyAPI: Requesting new access token")

        for attempt in range(SIGENERGY_MAX_RETRIES):
            try:
                timeout = aiohttp.ClientTimeout(total=SIGENERGY_TIMEOUT)
                async with self.http_session(timeout=timeout) as session:
                    async with session.post(url, json=payload) as response:
                        if response.status != 200:
                            self.log("Warn: SigenergyAPI: Auth request returned HTTP {} (attempt {}/{})".format(response.status, attempt + 1, SIGENERGY_MAX_RETRIES))
                            if attempt < SIGENERGY_MAX_RETRIES - 1:
                                await self.sleep(SIGENERGY_COMMAND_RETRY_DELAY)
                                continue
                            return None
                        try:
                            data = await response.json(content_type=None)
                        except Exception as e:
                            self.log("Warn: SigenergyAPI: Failed to decode auth response: {}".format(e))
                            if attempt < SIGENERGY_MAX_RETRIES - 1:
                                await self.sleep(SIGENERGY_COMMAND_RETRY_DELAY)
                                continue
                            return None

                code = data.get("code", -1)
                if code != 0:
                    # API-level rejection — do not retry now; hold off further logins on an escalating cooldown
                    self._auth_failures += 1
                    wait = SIGENERGY_AUTH_REJECT_BACKOFF[min(self._auth_failures, len(SIGENERGY_AUTH_REJECT_BACKOFF)) - 1]
                    wait += wait * SIGENERGY_AUTH_REJECT_JITTER * random.random()
                    self._auth_retry_at = self.monotonic() + wait
                    self.log("Warn: SigenergyAPI: Auth failed, code={}, msg={} - next login attempt in {:.0f}s".format(code, data.get("msg", "unknown"), wait))
                    self.access_token = None
                    return None

                token_data = data.get("data", {})
                if isinstance(token_data, str):
                    try:
                        token_data = json.loads(token_data)
                    except Exception as e:
                        self.log("Warn: SigenergyAPI: Failed to parse token data JSON: {}".format(e))
                        return None
                self.access_token = token_data.get("accessToken")
                expires_in = _safe_int(token_data.get("expiresIn", 43200), 43200)
                self.token_expires_at = now + expires_in
                self._auth_failures = 0
                self.log("SigenergyAPI: Token obtained, expires in {} s".format(expires_in))
                return self.access_token

            except asyncio.TimeoutError:
                self.log("Warn: SigenergyAPI: Auth request timed out (attempt {}/{})".format(attempt + 1, SIGENERGY_MAX_RETRIES))
                if attempt < SIGENERGY_MAX_RETRIES - 1:
                    await self.sleep(SIGENERGY_COMMAND_RETRY_DELAY)
            except Exception as e:
                self.log("Warn: SigenergyAPI: Exception during authentication: {}".format(e))
                if attempt < SIGENERGY_MAX_RETRIES - 1:
                    await self.sleep(SIGENERGY_COMMAND_RETRY_DELAY)

        self.access_token = None
        return None

    # -----------------------------------------------------------------------
    # HTTP helpers
    # -----------------------------------------------------------------------

    async def _enforce_rate_limit(self):
        """Sleep if necessary to respect the 10 req/min API limit."""
        now = self.monotonic()
        elapsed = now - self._last_request_time
        if elapsed < SIGENERGY_MIN_REQUEST_INTERVAL:
            await self.sleep(SIGENERGY_MIN_REQUEST_INTERVAL - elapsed)
        self._last_request_time = self.monotonic()

    async def _request(self, method, path, params=None, json_data=None, retries=SIGENERGY_MAX_RETRIES, log_response=True):
        """Perform an authenticated HTTP request with retry logic.

        Args:
            method: HTTP method string ('GET', 'POST', 'PUT').
            path: API path, e.g. '/openapi/system'.
            params: URL query parameters dict.
            json_data: Request body dict (serialised to JSON).
            retries: Number of retry attempts.
            log_response: Log the successful response body.  False for responses that carry other
                people's data, such as the system list (every system on the app key).

        Returns:
            Parsed 'data' field from the response JSON, or None on failure.
        """
        token = await self.get_access_token()
        if not token:
            return None

        url = "{}{}".format(self.base_url, path)
        headers = {
            "Authorization": "Bearer {}".format(token),
            "Content-Type": "application/json",
        }

        self.log("Requesting {} {} with params={} json={}".format(method, path, self.redact(params), self.redact(json_data)))
        self._last_http_status = None

        for attempt in range(retries):
            await self._enforce_rate_limit()
            try:
                timeout = aiohttp.ClientTimeout(total=SIGENERGY_TIMEOUT)
                async with self.http_session(timeout=timeout) as session:
                    if method == "GET":
                        ctx = session.get(url, headers=headers, params=params)
                    elif method == "POST":
                        ctx = session.post(url, headers=headers, json=json_data)
                    elif method == "PUT":
                        ctx = session.put(url, headers=headers, json=json_data)
                    else:
                        self.log("Warn: SigenergyAPI: Unknown HTTP method {}".format(method))
                        return None

                    async with ctx as response:
                        if response.status == 401:
                            self.log("Warn: SigenergyAPI: 401 Unauthorised — refreshing token")
                            record_api_call("sigenergy", False, "auth_error")
                            if self.auth_method == "oauth":
                                token = await self._oauth_after_401(token)
                            else:
                                self.access_token = None
                                token = await self.get_access_token()
                            if not token:
                                return None
                            headers["Authorization"] = "Bearer {}".format(token)
                            continue

                        if response.status not in (200, 201):
                            self._last_http_status = response.status
                            self.log("Warn: SigenergyAPI: HTTP {} for {} {}".format(response.status, method, path))
                            record_api_call("sigenergy", False, "server_error")
                            if response.status == 403:
                                # Forbidden is an answer, not a fault - e.g. a system ID this app key cannot see -
                                # so retrying only spends rate-limited calls on the same refusal
                                return None
                            if attempt < retries - 1:
                                await self.sleep(SIGENERGY_COMMAND_RETRY_DELAY)
                                continue
                            return None

                        try:
                            body = await response.json(content_type=None)
                        except Exception as e:
                            self.log("Warn: SigenergyAPI: Failed to decode response from {}: {}".format(path, e))
                            return None

                        code = body.get("code", -1)
                        if log_response or code != 0:
                            self.log("SigenergyAPI: Response from {} {}: {}".format(method, path, self.redact(body)))

                        if code != 0:
                            self._last_api_code = code
                            self.log("Warn: SigenergyAPI: API error code={} msg={} for {}".format(code, body.get("msg", ""), path))
                            record_api_call("sigenergy", False, "server_error")
                            if code == SIGENERGY_CODE_ACCESS_RESTRICTION:
                                # Rate-limited — exponential backoff then retry
                                if attempt < retries - 1:
                                    wait = SIGENERGY_RATE_LIMIT_BACKOFF[min(attempt, len(SIGENERGY_RATE_LIMIT_BACKOFF) - 1)]
                                    self.log("Warn: SigenergyAPI: Rate limited (1201) — waiting {}s before retry (attempt {}/{})".format(wait, attempt + 1, retries))
                                    await self.sleep(wait)
                                    continue
                                self.log("Warn: SigenergyAPI: Rate limited (1201) — giving up after {} attempts".format(retries))
                            return None

                        data = body.get("data")
                        # Some Sigenergy endpoints double-encode the data field as a JSON string
                        if isinstance(data, str):
                            try:
                                data = json.loads(data)
                            except Exception:
                                pass  # Leave as string if it's not valid JSON
                        # Some endpoints return a list whose items are also JSON strings
                        if isinstance(data, list):
                            decoded = []
                            for item in data:
                                if isinstance(item, str):
                                    try:
                                        item = json.loads(item)
                                    except Exception:
                                        pass
                                decoded.append(item)
                            data = decoded
                        record_api_call("sigenergy")
                        return _SIGENERGY_OK if data is None else data

            except asyncio.TimeoutError:
                self.log("Warn: SigenergyAPI: Timeout on {} {} (attempt {}/{})".format(method, path, attempt + 1, retries))
                record_api_call("sigenergy", False, "connection_error")
                if attempt < retries - 1:
                    await self.sleep(SIGENERGY_COMMAND_RETRY_DELAY)
            except Exception as e:
                self.log("Warn: SigenergyAPI: Exception on {} {}: {}\n{}".format(method, path, e, traceback.format_exc()))
                record_api_call("sigenergy", False, "connection_error")
                if attempt < retries - 1:
                    await self.sleep(SIGENERGY_COMMAND_RETRY_DELAY)

        return None

    # -----------------------------------------------------------------------
    # Data fetching
    # -----------------------------------------------------------------------

    async def fetch_system_list(self):
        """Fetch the list of authorised power stations.

        Returns:
            True when matching systems were found, False when the list was read but none matched,
            None when the list could not be read at all (request failed, throttled or unparseable).
        """
        # The response lists every system on the app key - other customers' names and addresses -
        # so it is never logged, and only the matched systems below are named.
        data = await self._request("GET", "/openapi/system", log_response=False)
        if data is None:
            self.log("Warn: SigenergyAPI: Failed to fetch system list")
            return None

        # data may be a JSON string (some Sigenergy endpoints double-encode), a list, or a dict
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except Exception as e:
                self.log("Warn: SigenergyAPI: Failed to parse system list JSON string: {}".format(e))
                return None

        # data may be a list directly or wrapped in a dict
        systems = data if isinstance(data, list) else data.get("list", data.get("records", []))
        if not isinstance(systems, list):
            self.log("Warn: SigenergyAPI: Unexpected system list format: {}".format(type(systems)))
            return None

        for system in systems:
            sid = system.get("systemId")
            if not sid:
                continue
            if self.system_id_filter and sid not in self.system_id_filter:
                continue
            self.systems[sid] = system
            self.log("SigenergyAPI: Found system {} ({})".format(sid, system.get("systemName", "unnamed")))
        self.log("SigenergyAPI: System list returned {} system(s), {} matched".format(len(systems), len(self.systems)))

        if not self.systems:
            self.log("Warn: SigenergyAPI: No matching systems found (filter={})".format(self.system_id_filter or "all"))
            return False

        return True

    async def discover_systems(self):
        """Populate self.systems from each configured system's device list, without the system list.

        The system list returns every system on the app key, so it is shared by all Predbat
        instances and throttled globally to one call per five minutes - instances starting
        together hit 1201 Access restriction.  The device list is throttled per system instead,
        and its inventory is needed anyway, so a configured system_id is confirmed with it.

        Each configured system ends up in exactly one place:
          - self.systems when its device list was read;
          - self._not_onboarded when the device list was refused with HTTP 403, which is what a
            system the app key is not authorised for returns (verified 2026-10-20 for both a
            valid not-onboarded system and an invalid ID) - run() then calls onboard_systems(),
            whose result code says why (pending approval, another VPP, firmware, permission);
          - self._unconfirmed_systems for anything else (throttled, request failed, another API
            error, an empty list), so a transient error never leads to an onboarding attempt.

        The system list is used only when no system_id is configured - the only way to enumerate.

        Returns:
            True when at least one system was found, False otherwise.
        """
        self._unconfirmed_systems = set()
        self._not_onboarded = set()
        if not self.system_id_filter:
            return await self.fetch_system_list()

        for sid in sorted(self.system_id_filter):
            if sid in self.systems and sid in self.devices:
                continue  # confirmed by an earlier attempt - don't spend its five-minute allowance again
            self._last_api_code = None
            if await self.fetch_device_list(sid):
                self.systems.setdefault(sid, {})
                self.log("SigenergyAPI: Found system {} from its device list".format(sid))
            elif self._last_http_status == 403:
                self._not_onboarded.add(sid)
                self.log("SigenergyAPI: System {} is not authorised for this app key (HTTP 403)".format(sid))
            else:
                self._unconfirmed_systems.add(sid)
                self.log("Warn: SigenergyAPI: Could not confirm system {} (device list unavailable), will retry".format(sid))
        return bool(self.systems)

    async def fetch_device_list(self, system_id):
        """Fetch the device inventory for a power station.

        Args:
            system_id: Sigenergy system unique identifier.

        Returns:
            True on success, False on failure.
        """
        data = await self._request("GET", "/openapi/system/{}/devices".format(system_id))
        if data is None:
            self.log("Warn: SigenergyAPI: Failed to fetch device list for {}".format(system_id))
            return False

        if data is _SIGENERGY_OK:
            devices = []  # success with no data field
        elif isinstance(data, list):
            devices = data
        elif isinstance(data, dict):
            devices = data.get("list", data.get("records", []))
        else:
            devices = None
        if not isinstance(devices, list):
            self.log("Warn: SigenergyAPI: Unexpected device list format for {}: {}".format(system_id, type(devices)))
            return False
        if not devices:
            # Answered, but with nothing to read - not a confirmation, and the inventory already held
            # is kept.  An unauthorised system is refused with HTTP 403 instead, so discover_systems()
            # leaves this one unconfirmed and retries rather than onboarding it.
            self.log("Warn: SigenergyAPI: Device list for {} is empty".format(system_id))
            return False

        self.devices[system_id] = devices
        for device in devices:
            if isinstance(device, dict) and isinstance(device.get("attrMap"), str):
                try:
                    device["attrMap"] = json.loads(device["attrMap"])
                except Exception:
                    pass
        self.log("SigenergyAPI: System {} has {} device(s)".format(system_id, len(devices)))
        return True

    def _get_inverter_serial(self, system_id):
        """Return the serial number of the first Inverter (or AIO) device for a system.

        Args:
            system_id: Sigenergy system unique identifier.

        Returns:
            Serial number string, or None if not found.
        """
        for device in self.devices.get(system_id, []):
            dt = device.get("deviceType", "")
            if dt in (SIGENERGY_DEVICE_INVERTER, SIGENERGY_DEVICE_AIO):
                return device.get("serialNumber")
        return None

    async def fetch_inverter_realtime(self, system_id):
        """Fetch realtime data from the inverter realtimeInfo endpoint.

        Endpoint: GET /openapi/systems/{systemId}/devices/{serialNumber}/realtimeInfo

        Maps device-level fields to the same dict format as fetch_energy_flow so
        that all downstream code (publish_system_entities, apply_controls) works
        unchanged.  Also updates daily_summary with pvEnergyDaily if present.

        This is only the fallback for fetch_energy_flow: it is a device-level reading with no
        grid figure, so it cannot give grid or load power.

        Field sign conventions:
          batPower:    positive=discharging, negative=charging (same as Predbat battery_power)
          activePower: the inverter's own AC output - NOT the grid connection.  It equals
                       pcsActivePower and the inverter's phase V x I, while energyFlow polled
                       90s apart reported gridPower 0.  Reading it as grid made Predbat publish the
                       inverter output as export and derive a house load of ~0 whenever MQTT was
                       down and REST took over.
          gridPower/loadPower are therefore held at their last known values (0 if none).

        Note: The API enforces a 5-minute access restriction per device, so this
        should only be called at SIGENERGY_POLL_INTERVAL intervals (default 5 min).

        Args:
            system_id: Sigenergy system unique identifier.

        Returns:
            True on success, False on failure.
        """
        serial = self._get_inverter_serial(system_id)
        if not serial:
            self.log("Warn: SigenergyAPI: No inverter device found for system {}".format(system_id))
            return False

        data = await self._request("GET", "/openapi/systems/{}/devices/{}/realtimeInfo".format(system_id, serial))
        if data is None:
            self.log("Warn: SigenergyAPI: Failed to fetch inverter realtime info for {}".format(system_id))
            return False

        # data has systemId, serialNumber, deviceType, realTimeInfo
        rt = data.get("realTimeInfo", data)
        if isinstance(rt, str):
            try:
                rt = json.loads(rt)
            except Exception:
                pass

        bat_soc = _safe_float(rt.get("batSoc", 0))
        # batPower: realtimeInfo convention is positive=discharging, negative=charging.
        bat_power_kw = _safe_float(rt.get("batPower", 0))
        # PV power is "pVPower" on this endpoint - capital V, unlike every other pv* field beside it
        # (pvEnergyDaily, pvTotalPower) and unlike the MQTT period topic's "PV power". Reading the
        # natural-looking "pvPower" silently yielded 0 forever, which is #4663: PV showed a flat 0W
        # while the native app showed live generation, and the power-flow diagram displayed an
        # impossible balance (battery charging hard with nothing coming in).
        #
        # pvTotalPower is present too but lags - across consecutive samples it held 4.38 while the
        # string data (pV1/pV2 voltage x current) rose 4.26 -> 4.33 -> 4.67kW and pVPower tracked it
        # at 4.40 -> 4.66 -> 5.00kW. Fall back through the other spellings only if pVPower is absent.
        pv_power_kw = 0.0
        for pv_key in ("pVPower", "pvTotalPower", "pvPower"):
            if pv_key in rt:
                pv_power_kw = _safe_float(rt[pv_key])
                break
        # activePower is the inverter's AC output, not the grid meter (see docstring), and this
        # endpoint has nothing else that measures the grid - so without a grid figure the load
        # cannot be derived either.  Hold the last known values rather than invent new ones.
        previous = self.energy_flow.get(system_id, {})
        grid_power_kw = _safe_float(previous.get("gridPower", 0))
        load_power_kw = _safe_float(previous.get("loadPower", 0))
        # With no measured reading to hold (a fresh install whose energyFlow has never succeeded, or
        # only earlier fallbacks), the 0s published are placeholders - flag them so the next fallback
        # does not take them for a reading, and warn once so a held 0 can be told from a measured 0
        grid_load_unknown = "gridPower" not in previous or "loadPower" not in previous or bool(previous.get("gridLoadUnknown"))

        flow = {
            "batterySoc": bat_soc,
            "batteryPower": bat_power_kw,
            "pvPower": pv_power_kw,
            "gridPower": grid_power_kw,
            "loadPower": load_power_kw,
            "evPower": 0.0,
        }
        if grid_load_unknown:
            flow["gridLoadUnknown"] = True
            if system_id not in self._grid_load_unknown_warned:
                self._grid_load_unknown_warned.add(system_id)
                self.log("Warn: SigenergyAPI: System {} has no grid/load reading yet (energyFlow and MQTT unavailable) - publishing 0 for both until one arrives".format(system_id))
        self.energy_flow[system_id] = flow

        # Update daily summary from pvEnergyDaily if present
        pv_daily = rt.get("pvEnergyDaily")
        if pv_daily is not None:
            if system_id not in self.daily_summary:
                self.daily_summary[system_id] = {}
            self.daily_summary[system_id]["dailyPowerGeneration"] = _safe_float(pv_daily)

        if grid_load_unknown:
            self.log("SigenergyAPI: System {} realtimeInfo — SOC {:.0f}% battery {:.2f}kW pv {:.2f}kW (grid and load unknown, published as 0)".format(system_id, bat_soc, bat_power_kw, pv_power_kw))
        else:
            self.log("SigenergyAPI: System {} realtimeInfo — SOC {:.0f}% battery {:.2f}kW pv {:.2f}kW (grid {:.2f}kW and load {:.2f}kW held from last reading)".format(
                system_id, bat_soc, bat_power_kw, pv_power_kw, grid_power_kw, load_power_kw))
        return True

    async def fetch_energy_flow(self, system_id):
        """Fetch realtime energy-flow data for a system.

        The raw API returns power values in kW with these sign conventions:
          pvPower      — always positive
          gridPower    — positive = export to grid, negative = import from grid (same as Predbat)
          batteryPower — positive = charging, negative = discharging (opposite of Predbat - negated below)
          loadPower    — always positive; excludes the DC EV charger (evPower), which is added to it below

        Args:
            system_id: Sigenergy system unique identifier.

        Returns:
            True on success, False on failure.

        Example data:
        {
            "code": 0,
            "msg": "success",
            "data": {
                "pvPower": 10.1,
                "gridPower": 10.1,
                "evPower": 0,
                "loadPower": 0,
                "heatPumpPower": 0,
                "batteryPower": 0,
                "batterySoc": 100
            }
        }
        """
        data = await self._request("GET", "/openapi/systems/{}/energyFlow".format(system_id))
        if data is None:
            self.log("Warn: SigenergyAPI: Failed to fetch energy flow for {}".format(system_id))
            return False

        soc = _safe_float(data.get("batterySoc", 0))
        # batteryPower: raw API is positive=charging - negate to Predbat convention (positive=discharging)
        battery_kw = -_safe_float(data.get("batteryPower", 0))
        pv_kw = _safe_float(data.get("pvPower", 0))
        grid_kw = _safe_float(data.get("gridPower", 0))
        load_kw = _safe_float(data.get("loadPower", 0))
        ev_kw = _safe_float(data.get("evPower", 0))
        # energyFlow's pvPower (and acPower) leave out a third-party PV inverter's output, although
        # loadPower and gridPower include it: an AC-coupled site exporting 8.3kW reported pvPower 0,
        # acPower 0, load 0.74kW, battery charging 0.2kW, while MQTT "PV power" read 9.4kW. Recover
        # the missing PV from the energy balance, but only where the system has third-party PV, so
        # a hybrid's PV is never inflated by measurement noise.
        #
        # loadPower excludes the DC EV charger, which is its own branch: a site importing 9.22kW at
        # night with the battery idle reported load 0.42kW and evPower 8.8kW. The charger is added
        # to the load, as the MQTT-derived load (pv + battery - grid) and load_lifetime both hold it,
        # and car_charging_energy takes it back out. heatPumpPower is left out because no live sample
        # has shown whether loadPower covers it, and adding a term loadPower already holds would
        # over-report PV, where leaving one out can only under-report.
        load_kw += ev_kw
        if self._has_third_party_pv(system_id):
            pv_kw = max(pv_kw, load_kw - battery_kw + grid_kw)
        self.energy_flow[system_id] = {
            "batterySoc": soc,
            "batteryPower": battery_kw,
            "pvPower": pv_kw,
            "gridPower": grid_kw,
            "loadPower": load_kw,
            "evPower": ev_kw,
        }
        self.log("SigenergyAPI: System {} — SOC {:.0f}% battery {:.2f}kW pv {:.2f}kW grid {:.2f}kW".format(system_id, soc, battery_kw, pv_kw, grid_kw))
        self._grid_load_unknown_warned.discard(system_id)  # measured again - warn afresh if it is lost later
        return True

    def _has_third_party_pv(self, system_id):
        """True when the system's lifetime totals show PV from a third-party (AC-coupled) inverter."""
        return self.history_totals.get(system_id, {}).get("FROM_THIRD_PARTY_INV", 0.0) >= SIGENERGY_PV_PRESENT_KWH

    def detect_ac_coupled(self, system_id):
        """Return True (AC-coupled), False (hybrid) or None (undecided) for one system.

        Read from the lifetime totals: native PV (FROM_SOLAR) means DC strings on the Sigenergy
        inverter, so it is a hybrid even if a third-party inverter is fitted as well; only
        third-party PV with no native PV is AC-coupled. No totals, or no PV yet, is undecided.
        """
        totals = self.history_totals.get(system_id)
        if not totals:
            return None
        if totals.get("FROM_SOLAR", 0.0) >= SIGENERGY_PV_PRESENT_KWH:
            return False
        if self._has_third_party_pv(system_id):
            return True
        return None

    async def log_undecided_hybrid(self):
        """Say when the hybrid-versus-AC-coupled verdict is still undecided for some system.

        Sigenergy no longer writes switch.predbat_inverter_hybrid: each record reports hybrid as
        the inverse of detect_ac_coupled() (build_discovery()) and the discovery coordinator sets
        the switch from the records. While a system is undecided its record says nothing, which
        this logs. The errors are not symmetric - off on a real hybrid lets PV and battery charge
        plan past inverter_limit, on for an AC-coupled site merely skips the PV->battery
        conversion loss - which is why AC coupling needs third-party PV with no native PV.
        """
        undecided = [str(sid) for sid in self.systems if self.detect_ac_coupled(sid) is None]
        if undecided:
            self.log("Info: SigenergyAPI: could not yet tell hybrid from AC coupling for system(s) {}, so their records do not say whether they are hybrid".format(", ".join(undecided)))

    async def fetch_daily_summary(self, system_id):
        """Fetch daily/lifetime generation summary for a system.

        Args:
            system_id: Sigenergy system unique identifier.

        Returns:
            True on success, False on failure.
        """
        data = await self._request("GET", "/openapi/systems/{}/summary".format(system_id))
        if data is None:
            self.log("Warn: SigenergyAPI: Failed to fetch summary for {}".format(system_id))
            return False

        self.daily_summary[system_id] = data
        return True

    def _local_midnight(self, day):
        """Get a local day boundary in real seconds with either pytz or zoneinfo."""
        midnight = datetime.combine(day, datetime.min.time())
        if hasattr(self.local_tz, "localize"):
            return self.local_tz.localize(midnight).timestamp()
        return midnight.replace(tzinfo=self.local_tz).timestamp()

    def _load_day(self, data, day):
        """Return five-minute house power, oldest first, or a reason safe to log."""
        if data is None:
            return None, "no history response"
        chart = data.get("chartData") if isinstance(data, dict) else None
        if not isinstance(chart, dict):
            return None, "missing or invalid chartData"
        if chart.get("unit") != "kW":
            return None, "expected kW chart"
        series = chart.get("dataSeries")
        if not isinstance(series, list):
            return None, "missing or invalid dataSeries"
        loads = [item.get("points") for item in series if isinstance(item, dict) and item.get("id") == "TO_LOAD"]
        if len(loads) != 1:
            return None, "expected one TO_LOAD series, found {}".format(len(loads))
        # The API labels points in local time without an offset. Never guess which
        # occurrence of a repeated hour it means, or fill a missing hour with zeros.
        if self._local_midnight(day + timedelta(days=1)) - self._local_midnight(day) != 86400:
            return None, "local clock change"
        if not isinstance(loads[0], list):
            return None, "missing or invalid TO_LOAD points"
        if len(loads[0]) != 288:
            return None, "expected 288 points, found {}".format(len(loads[0]))
        by_time = {}
        for point in loads[0]:
            if not isinstance(point, dict) or not isinstance(point.get("time"), str):
                return None, "missing or invalid sample time"
            value = point.get("value")
            if type(value) not in (int, float) or not math.isfinite(value):
                return None, "invalid power sample"
            # The directed flow into the house can be negative. Separate charger
            # flows are deliberately excluded as there is no historic car trace.
            by_time[point["time"]] = abs(value)
        prefix = day.strftime("%Y%m%d ")
        values = [by_time.get(prefix + "{:02d}:{:02d}".format(i // 12, i % 12 * 5)) for i in range(288)]
        if None in values:
            return None, "missing or duplicate five-minute interval"
        if not any(values):
            return None, "all power samples zero"
        return values, None

    def _load_source(self, sid):
        """Only use the authorised single system that supplies the lifetime meter."""
        return len(self.systems) == 1 and sid in self.systems and "TO_LOAD" in self.history_totals.get(sid, {}) and self.get_state_wrapper("switch.{}_sigenergy_{}_offboard".format(self.prefix, self._system_slug(sid)), default="off") != "on"

    def cancel_load_history(self):
        """Withdraw a planner request when the meter or history setting changes."""
        self._load_request = None

    def extend_load_history(self, entity_id, data, now, oldest, age, window, measured):
        """Queue missing days for the component and fold cached energy into this plan only."""
        sid = next(iter(self.systems), None)
        if sid is None or entity_id != "sensor.{}_sigenergy_{}_load_lifetime".format(self.prefix, self._system_slug(sid)) or not self._load_source(sid):
            return age
        start = oldest.astimezone(self.local_tz).date()
        boundary = int((now.timestamp() - self._local_midnight(start)) // 60)
        if oldest > now or boundary < 0 or boundary >= min(window, SIGENERGY_LOAD_DAYS) * 1440:
            return age

        # Respect any earlier meter history already recovered from load_energy_h0.
        # Only the flat padding before measured usage can take a full day.
        if measured.get(boundary) != measured.get(window * 1440 - 1):
            return age

        # The planning thread never calls the API or reads storage. The component
        # publishes snapshots by replacement, so a plan always sees complete days.
        count = min(SIGENERGY_LOAD_DAYS, window - boundary // 1440)
        dates = tuple(start - timedelta(days=i) for i in range(1, count + 1))
        self._load_request = (sid, dates)
        cache = self._load_cache_snapshot
        if cache.get("key") != [sid, str(self.local_tz)]:
            return age
        days = []
        for day in dates:
            profile = cache["days"].get(day.isoformat())
            if profile is None:
                break
            days.append(profile)
        if not days:
            return age
        end = min(window * 1440, boundary + len(days) * 1440)
        # Work forward in time, accumulating each five-minute average as kWh.
        # Add the same offset to every newer sample to preserve all live deltas.
        energy = 0.0
        for minute in range(end - 1, -1, -1):
            if minute >= boundary:
                day_index, offset = divmod(minute - boundary, 1440)
                energy += days[day_index][287 - offset // 5] / 60
            data[minute] = data.get(minute, 0) + energy
        return max(age, end // 1440)

    async def _restore_load_days(self, key):
        """Check system, zone, samples and retry state before reusing a saved snapshot."""
        cache = await self.storage.load("sigenergy", "load_days") if self.storage else None
        if isinstance(cache, dict) and cache.get("key") == key:
            days = cache.get("days")
            valid = isinstance(days, dict) and len(days) <= SIGENERGY_LOAD_DAYS and all(isinstance(day, list) and len(day) == 288 and all(type(kw) in (float, int) and math.isfinite(kw) and kw >= 0 for kw in day) for day in days.values())
            if valid and type(cache.get("failures")) is int and 0 <= cache["failures"] <= 3 and type(cache.get("retry")) in (float, int) and math.isfinite(cache["retry"]):
                return cache
        return {"key": key, "days": {}, "failures": 0, "retry": 0}

    async def _fetch_load_day(self, now):
        """Fetch at most one missing day per poll interval, newest first."""
        request = self._load_request
        if not request:
            return
        sid, dates = request
        if not self._load_source(sid) or not 1 <= (now.date() - dates[0]).days <= SIGENERGY_LOAD_DAYS:
            self._load_request = None
            return
        key = [sid, str(self.local_tz)]
        cache = self._load_cache_snapshot
        if cache.get("key") != key:
            cache = await self._restore_load_days(key)
            self._load_cache_snapshot = cache
            if cache["days"]:
                self.request_replan("Restored Sigenergy load history")

        missing = next((day for day in dates if day.isoformat() not in cache["days"]), None)
        if not missing or self._load_request != (sid, dates):
            return
        # Give yesterday's chart time to settle. A clock change cannot be
        # represented by 288 equally spaced samples with local labels.
        if now.hour == 0 and missing == now.date() - timedelta(days=1):
            return
        date = missing.isoformat()
        if self._local_midnight(missing + timedelta(days=1)) - self._local_midnight(missing) != 86400:
            if cache.get("clock_change") != date:
                self.log("SigenergyAPI: Stopped load history at {} (local clock change)".format(date))
                self._load_cache_snapshot = dict(cache, clock_change=date)
            return
        failures = cache["failures"] if cache.get("gap") == date else 0
        if failures >= 3 or now.timestamp() < cache["retry"]:
            return
        self._last_api_code = None
        self._last_http_status = None
        params = {"systemId": sid, "date": date, "level": "Day"}
        result = await self._request("GET", "/openapi/systems/{}/v1/history".format(sid), params=params, retries=1, log_response=False)
        profile, reason = self._load_day(result, missing)
        temporary = self._last_api_code in (None, SIGENERGY_CODE_ACCESS_RESTRICTION, SIGENERGY_CODE_INTERFACE_CURRENT_LIMITED, SIGENERGY_CODE_INTERNAL_ERROR)
        if result is None and temporary and self._last_http_status not in (400, 403, 404):
            # Transport, token and rate limit failures say nothing about the day.
            # Defer the retry instead of making the live poll wait for another GET.
            cache = dict(cache, retry=now.timestamp() + 3600)
        elif profile is None:
            # Stop at the first persistent gap. An invented day of zero usage
            # would depress the forecast and make the older data misleading.
            failures += 1
            cache = dict(cache, gap=date, failures=failures, retry=now.timestamp() + (3600 if failures == 1 else 21600))
            self.log("SigenergyAPI: No complete load history for {} (attempt {}/3): {}".format(date, failures, reason))
        else:
            days = {day.isoformat(): cache["days"][day.isoformat()] for day in dates if day.isoformat() in cache["days"]}
            days[date] = profile
            cache = dict(cache, days=days, failures=0, retry=0)
            if len(days) in (1, 7, len(dates)):
                self.request_replan("Received {} days of Sigenergy load history".format(len(days)))
        self._load_cache_snapshot = cache
        if self.storage:
            await self.storage.save("sigenergy", "load_days", cache, format="json", expiry=now + timedelta(days=SIGENERGY_LOAD_DAYS + 1))

    async def fetch_history_totals(self, system_id):
        """Fetch lifetime cumulative energy totals for a system.

        The Sigenergy Cloud API has no native "today" load/import/export sensor,
        so this polls the history endpoint at level=Lifetime for the ever-growing
        Sankey node totals (TO_LOAD, FROM_GRID, TO_GRID, FROM_SOLAR,
        FROM_THIRD_PARTY_INV, TO_BATTERY, FROM_BATTERY, TO_EVDC, FROM_EVDC,
        TO_EVAC).
        Predbat derives "today" energy from these by diffing against midnight —
        the same pattern already used for lifetime energy counters on other
        inverter brands.

        The 'date' query parameter has no effect on the returned totals at
        level=Lifetime (confirmed by requesting yesterday/today/tomorrow and
        getting identical values back) — the API always returns its current
        live cumulative total. That server-side total has been observed to
        dip by some kWh for roughly the first 30 minutes after local midnight
        each night before correcting itself — presumably a day-rollover job on
        Sigenergy's side recalculating the total. Since these are one-directional
        cumulative energy counters that can only legitimately increase, any
        dip is clamped to the last known value rather than published, so the
        transient glitch never reaches HA's history for these sensors.

        Args:
            system_id: Sigenergy system unique identifier.

        Returns:
            True on success, False on failure.
        """
        data = await self._request(
            "GET",
            "/openapi/systems/{}/v1/history".format(system_id),
            params={"systemId": system_id, "date": datetime.now(self.local_tz).strftime("%Y-%m-%d"), "level": "Lifetime"},
        )
        if data is None or not isinstance(data, dict):
            self.log("Warn: SigenergyAPI: Failed to fetch history totals for {}".format(system_id))
            return False

        nodes = data.get("sankeyData", {}).get("nodes", [])
        new_totals = {node.get("id"): _safe_float(node.get("value", 0)) for node in nodes if node.get("id")}
        previous_totals = self.history_totals.get(system_id, {})
        # Start from previous_totals so a node ID transiently missing from this response (rather
        # than genuinely dipping) keeps its last known value instead of vanishing and defaulting
        # to 0 when published (publish_system_entities() reads missing nodes as 0).
        merged_totals = dict(previous_totals)
        for node_id, value in new_totals.items():
            merged_totals[node_id] = max(value, previous_totals.get(node_id, value))
        self.history_totals[system_id] = merged_totals
        return True

    async def fetch_current_mode(self, system_id):
        """Fetch the current energy storage operating mode.

        Args:
            system_id: Sigenergy system unique identifier.

        Returns:
            True on success, False on failure.
        """
        data = await self._request("GET", "/openapi/instruction/{}/settings".format(system_id))
        if data is None:
            return False

        mode_int = _safe_int(data.get("energyStorageOperationMode", SIGENERGY_MODE_MSC))
        self.current_mode[system_id] = mode_int
        self.log("SigenergyAPI: System {} current operating mode: {}".format(system_id, mode_int))
        return True

    # -----------------------------------------------------------------------
    # Control commands
    # -----------------------------------------------------------------------

    @writes
    async def set_operating_mode(self, system_id, mode_int):
        """Set the energy storage operating mode via MQTT (V1 endpoint).

        Publishes to openapi/instruction/mode with the mode name string from
        SIGENERGY_MODE_API_NAMES rather than the integer used by the REST endpoint.
        MQTT only: PUT /openapi/instruction/settings was also sent for a while (#5692) but
        did not change a system that ignored the MQTT switch, and every REST call counts
        against the app key's rate limit, which all systems share.

        Args:
            system_id: Sigenergy system unique identifier.
            mode_int: Operating mode integer (SIGENERGY_MODE_MSC/FFG/VPP).

        Returns:
            True on success, False on failure.
        """
        mode_name = SIGENERGY_MODE_API_NAMES.get(mode_int)
        if mode_name is None:
            self.log("Warn: SigenergyAPI: Unknown operating mode int {} for system {}".format(mode_int, system_id))
            return False
        token = await self.get_access_token()
        if not token:
            self.log("Warn: SigenergyAPI: No access token for MQTT mode switch")
            return False
        payload = {
            "accessToken": token,
            "systemId": system_id,
            "mode": mode_name,
        }
        ok = await self._publish_mqtt(SIGENERGY_MQTT_TOPIC_MODE, payload)
        if not ok:
            self.log("Warn: SigenergyAPI: Failed to set operating mode {} ({}) for system {}".format(mode_name, mode_int, system_id))
            return False
        self.log("SigenergyAPI: Operating mode set to {} ({}) for system {}".format(mode_name, mode_int, system_id))
        return True

    @writes
    async def onboard_systems(self, system_ids):
        """Onboard one or more systems into the Sigenergy platform.

        Calls POST /openapi/board/onboard with a batch of system IDs.
        Inspects per-system result codes and logs the outcome.

        Args:
            system_ids: A single system ID string or a list of system ID strings.

        Returns:
            True on success, None if pending user approval (code 1116), False on failure.
        """
        if isinstance(system_ids, str):
            system_ids = [system_ids]
        self.log("SigenergyAPI: Onboarding systems: {}".format(system_ids))
        # _request only sets _last_api_code on an API error, so clear it or a code left by an earlier
        # call would be read as this request's outcome (e.g. after an HTTP failure that sets none)
        self._last_api_code = None
        result = await self._request("POST", "/openapi/board/onboard", json_data=system_ids)

        # Extract the outcome code: prefer codeList[0] from the first per-system result dict,
        # fall back to the API-level error code set by _request.
        code = self._last_api_code
        if isinstance(result, list) and result:
            item = result[0]
            if isinstance(item, dict) and not item.get("result", True):
                item_codes = item.get("codeList", [])
                if item_codes:
                    code = item_codes[0]

        if code == SIGENERGY_CODE_SYSTEM_PENDING_REVIEW:
            for sid in system_ids:
                self.onboard_status[str(sid)] = "pending_approval"
            self.log("Warn: SigenergyAPI: Onboard for {} pending user approval in the Sigenergy app — approve to enable controls".format(system_ids))
            return None
        if code in (SIGENERGY_CODE_IN_OTHER_VPP, SIGENERGY_CODE_IN_OTHER_VPP_EVERGEN):
            for sid in system_ids:
                self.onboard_status[str(sid)] = "in_other_vpp"
            self.log("Warn: SigenergyAPI: Onboard failed — system {} is registered to another VPP (code={})".format(system_ids, code))
            return False
        if code == SIGENERGY_CODE_SOFTWARE_NO_VPP:
            for sid in system_ids:
                self.onboard_status[str(sid)] = "firmware_no_vpp"
            self.log("Warn: SigenergyAPI: Onboard failed — system {} firmware does not support VPP (code={})".format(system_ids, code))
            return False
        if code in (SIGENERGY_CODE_STATION_NOT_FOUND, SIGENERGY_CODE_STATION_INFO_NOT_FOUND, SIGENERGY_CODE_STATION_INFO_NOT_FOUND_TOP):
            for sid in system_ids:
                self.onboard_status[str(sid)] = "invalid_system_id"
            self.log("Warn: SigenergyAPI: System ID {} not recognised by Sigenergy, check the ID and region (code={})".format(system_ids, code))
            return False
        if code in (SIGENERGY_CODE_NO_PERMISSION_STATION, SIGENERGY_CODE_STATION_NOT_PERMITTED):
            for sid in system_ids:
                self.onboard_status[str(sid)] = "no_permission"
            self.log("Warn: SigenergyAPI: Onboard failed — no permission for system {} (code={})".format(system_ids, code))
            return False
        if result is None:
            self.log("Warn: SigenergyAPI: Onboard request failed for systems {} (code={})".format(system_ids, code))
            return False

        self.log("SigenergyAPI: Onboard accepted for {}: {}".format(system_ids, result))
        return True

    @writes
    async def offboard_systems(self, system_ids):
        """Offboard (remove) one or more systems from the Sigenergy platform.

        Calls POST /openapi/board/offboard with a batch of system IDs.

        Args:
            system_ids: A single system ID string or a list of system ID strings.

        Returns:
            List of per-system result dicts on success (may be empty), or None on failure.
        """
        if isinstance(system_ids, str):
            system_ids = [system_ids]
        payload = system_ids
        self.log("SigenergyAPI: Offboarding systems: {}".format(system_ids))
        result = await self._request("POST", "/openapi/board/offboard", json_data=payload)
        if result is None:
            self.log("Warn: SigenergyAPI: Offboard request failed for systems {}".format(system_ids))
            return None
        self.log("SigenergyAPI: Offboard completed for {}: {}".format(system_ids, result))
        return result

    def _build_tls_context(self):
        """Build an SSL context for the MQTT connection.

        Uses ca_cert if provided (PEM text, for custom/self-signed CA), otherwise the
        system default trust store.  Loads client_cert + client_key PEM text when both
        are provided (mutual TLS), writing them to temporary files once and caching the
        resulting SSLContext for all subsequent calls.

        Returns:
            ssl.SSLContext ready for use with aiomqtt.
        """
        if self._tls_context is not None:
            return self._tls_context

        if self.ca_cert:
            tls_context = ssl.create_default_context()
            tls_context.load_verify_locations(cadata=self.ca_cert)
            # Relax strict RFC 5280 key-usage enforcement; Sigenergy's CA cert
            # may not include the keyUsage/basicConstraints extensions that
            # Python 3.14+ enforces by default.
            tls_context.verify_flags = ssl.VERIFY_DEFAULT
        else:
            tls_context = ssl.create_default_context()
        if self.client_cert and self.client_key:
            with tempfile.NamedTemporaryFile(mode="w", suffix=".pem", delete=False) as f_cert:
                f_cert.write(self.client_cert)
                cert_path = f_cert.name
            with tempfile.NamedTemporaryFile(mode="w", suffix=".pem", delete=False) as f_key:
                f_key.write(self.client_key)
                key_path = f_key.name
            try:
                tls_context.load_cert_chain(certfile=cert_path, keyfile=key_path)
            finally:
                os.unlink(cert_path)
                os.unlink(key_path)
        self._tls_context = tls_context
        return tls_context

    @staticmethod
    def redact(payload):
        """Return payload with credential-bearing keys masked, for safe logging.

        Recursive over dicts and common sequences. DeyeAPI/SunsynkAPI recurse over dicts + lists;
        Sigenergy MQTT command payloads nest per-system commands one level down inside a list,
        so a top-level-only rewrite would still leak anything a future payload carries there.
        Tuples are included because json.dumps() serialises tuples as JSON arrays.
        Sets/frozen sets are handled for log safety, even though json.dumps() does not
        serialise them by default.
        """
        if isinstance(payload, dict):
            return {key: ("<redacted>" if key in SIGENERGY_LOG_REDACT_KEYS else SigenergyAPI.redact(value)) for key, value in payload.items()}
        if isinstance(payload, (list, tuple, set, frozenset)):
            return [SigenergyAPI.redact(value) for value in payload]
        return payload

    @writes
    async def _publish_mqtt(self, topic, payload_dict):
        """Publish a JSON payload to the Sigenergy MQTT broker.

        Connects to the broker (same hostname as the REST base URL) using TLS
        on port 8883.  Authenticates with app_key as username and the current
        access_token as password.  A fresh connection is made for each publish
        (Sigenergy commands are infrequent so persistent connection overhead is
        unnecessary).

        Args:
            topic: MQTT topic string.
            payload_dict: Dict that will be serialised to JSON and published.

        Returns:
            True on success, False on failure.
        """
        try:
            tls_context = self._build_tls_context()
            async with self.mqtt_client(
                hostname=self.mqtt_host,
                port=self.mqtt_port,
                username=self.app_key,
                password=self.access_token,
                tls_context=tls_context,
                keepalive=30,
            ) as client:
                await client.publish(topic, payload=json.dumps(payload_dict), qos=1)
            self.log("SigenergyAPI: MQTT published to {} - {}".format(topic, self.redact(payload_dict)))
            return True
        except Exception as e:
            self.log("Warn: SigenergyAPI: MQTT publish to {} failed: {}".format(topic, e))
            return False

    @writes
    async def send_battery_command(
        self,
        system_id,
        active_mode,
        duration_minutes,
        charging_power_kw=None,
        pv_power_kw=None,
        max_sell_power_kw=None,
        max_purchase_power_kw=None,
        charge_priority_type=None,
        discharge_priority_type=None,
    ):
        """Send a battery command via MQTT to the Sigenergy broker.

        Publishes to the MQTT topic ``openapi/instruction/command``.  A fresh
        access token is obtained if needed before building the payload.

        Args:
            system_id: Sigenergy system unique identifier.
            active_mode: One of the SIGENERGY_ACTIVE_MODE_* string constants.
            duration_minutes: Command duration in minutes (max ~720).
            charging_power_kw: Max energy storage charging/discharging power (kW).
            pv_power_kw: Max photovoltaic charging power (kW).
            max_sell_power_kw: Max export power to the grid (kW).
            max_purchase_power_kw: Max purchase power from the grid (kW).
            charge_priority_type: Charging priority enum string ('PV' or 'GRID').
            discharge_priority_type: Discharging priority enum string ('PV' or 'BATTERY').

        Returns:
            True on success, False on failure.

        Payload fields:
            Name                    Type    Required    Description
            accessToken             String  Yes         Authorization token obtained from Chapter 2
            systemId                String  Yes         Unique code of the power station
            activeMode              String  Yes         System active mode
            startTime               Long    Yes         Command start time, in seconds
            duration                Integer Yes         Command duration, in minutes
            chargingPower           Double  No          Max energy storage charging/discharging power (KW)
            pvPower                 Double  No          Max photovoltaic charging power (KW)
            maxSellPower            Double  No          Max export power to the grid (KW)
            maxPurchasePower        Double  No          Max purchase power from the grid (KW)
            chargePriorityType      Enum    No          Charging priority (PV/GRID)
            dischargePriorityType   Enum    No          Discharging priority (PV/BATTERY)

        """
        # De-duplication: skip if identical command sent within the last 5 minutes
        command_hash = hash((active_mode, charging_power_kw, pv_power_kw, max_sell_power_kw, max_purchase_power_kw, charge_priority_type, discharge_priority_type))
        # The window is measured on the monotonic clock so a wall-clock step cannot stretch or shorten it
        last_hash, last_sent = self._last_battery_command.get(system_id, (None, 0))
        now_mono = self.monotonic()
        now_ts = int(self.wall_time())  # wall time, because it goes in the command as its start time
        if last_hash == command_hash and (now_mono - last_sent) < 300:
            self.log("SigenergyAPI: Skipping duplicate battery command {} for system {} ({:.1f} min ago)".format(active_mode, system_id, (now_mono - last_sent) / 60))
            return True

        token = await self.get_access_token()
        if not token:
            self.log("Warn: SigenergyAPI: No access token for MQTT battery command")
            return False

        command = self._build_battery_command(
            system_id,
            active_mode,
            duration_minutes,
            now_ts,
            charging_power_kw=charging_power_kw,
            pv_power_kw=pv_power_kw,
            max_sell_power_kw=max_sell_power_kw,
            max_purchase_power_kw=max_purchase_power_kw,
            charge_priority_type=charge_priority_type,
            discharge_priority_type=discharge_priority_type,
        )
        payload = {"accessToken": token, "commands": [command]}

        self.log("SigenergyAPI: Sending MQTT battery command {} ({} min, {:.2f}kW) to system {}".format(
            active_mode, duration_minutes, charging_power_kw or 0.0, system_id))

        ok = await self._publish_mqtt(SIGENERGY_MQTT_TOPIC_COMMAND, payload)
        if ok:
            self._last_battery_command[system_id] = (command_hash, now_mono)
        return ok

    @staticmethod
    def _build_battery_command(
        system_id,
        active_mode,
        duration_minutes,
        start_ts,
        charging_power_kw=None,
        pv_power_kw=None,
        max_sell_power_kw=None,
        max_purchase_power_kw=None,
        charge_priority_type=None,
        discharge_priority_type=None,
    ):
        """Build one per-system entry for the ``commands`` list of a battery command payload.

        The optional fields belong inside the command object, next to systemId - at the top
        level of the payload they are ignored.  Fields left as None are omitted.

        Returns:
            Dict for one system's command.
        """
        command = {"systemId": system_id, "activeMode": active_mode, "startTime": start_ts, "duration": int(duration_minutes)}
        if charging_power_kw is not None:
            command["chargingPower"] = round(charging_power_kw, 2)
        if pv_power_kw is not None:
            command["pvPower"] = round(pv_power_kw, 2)
        if max_sell_power_kw is not None:
            command["maxSellPower"] = round(max_sell_power_kw, 2)
        if max_purchase_power_kw is not None:
            command["maxPurchasePower"] = round(max_purchase_power_kw, 2)
        if charge_priority_type is not None:
            command["chargePriorityType"] = charge_priority_type
        if discharge_priority_type is not None:
            command["dischargePriorityType"] = discharge_priority_type
        return command

    @writes
    async def mqtt_command_probe(self, system_ids, active_mode=SIGENERGY_ACTIVE_MODE_SELF, duration_minutes=5, charging_power_kw=None, listen_seconds=60, try_v5=True):
        """Check end to end that the MQTT broker still accepts battery commands and pushes data.

        ``_publish_mqtt`` reports success as soon as the publish call returns, which proves very
        little: aiomqtt discards the PUBACK reason code, and under MQTT 3.1.1 a broker cannot
        signal a refused publish at all.  The live listener likewise ignores SUBACK results, so a
        broker that refuses our subscriptions looks the same as one with nothing to say.

        This probe opens one connection (MQTT 5 first, so a refusal comes back as a reason code,
        falling back to 3.1.1 if the broker rejects it), subscribes to each system's
        change/period/alarm topics, publishes the data-push subscription requests and one battery
        command per system, then listens for ``listen_seconds`` - recording every SUBACK/PUBACK
        reason code and every message received.

        Args:
            system_ids: List of Sigenergy system IDs to command.
            active_mode: SIGENERGY_ACTIVE_MODE_* to send (default selfConsumption, the least intrusive).
            duration_minutes: Command duration in minutes.
            charging_power_kw: Optional chargingPower for the command (kW).
            listen_seconds: How long to wait for messages after publishing.
            try_v5: Try MQTT 5 before falling back to 3.1.1.

        Returns:
            Report dict: connected, protocol, error, subscribe/publish lists of
            {topic, ok, reason}, messages list of {topic, payload}, listen_seconds.
        """
        report = {"connected": False, "protocol": None, "error": None, "ack_capture": True, "subscribe": [], "publish": [], "messages": [], "listen_seconds": listen_seconds}
        token = await self.get_access_token()
        if not token:
            report["error"] = "no access token - REST authentication failed"
            return report

        def _safe(topic):
            """Mask the app_key, which is embedded in the per-system topics."""
            return topic.replace(self.app_key, "<redacted>") if self.app_key else topic

        protocols = [aiomqtt.ProtocolVersion.V5, aiomqtt.ProtocolVersion.V311] if try_v5 else [aiomqtt.ProtocolVersion.V311]
        for protocol in protocols:
            report["protocol"] = protocol.name
            try:
                async with self.mqtt_client(
                    hostname=self.mqtt_host,
                    port=self.mqtt_port,
                    username=self.app_key,
                    password=token,
                    tls_context=self._build_tls_context(),
                    keepalive=30,
                    protocol=protocol,
                ) as client:
                    report["connected"] = True
                    report["error"] = None
                    self.log("SigenergyAPI: Probe connected to {}:{} using MQTT {}".format(self.mqtt_host, self.mqtt_port, protocol.name))

                    # aiomqtt drops the PUBACK reason code, so chain paho's on_publish to keep it.
                    # Publishes are awaited one at a time, so the code recorded during an await is that publish's.
                    puback_codes = []
                    if not _chain_paho_callback(client, "on_publish", lambda *args: puback_codes.append(args[3])):
                        # Without the hook every publish reads as "acknowledged" - the blind spot this probe exists to close
                        report["ack_capture"] = False
                        self.log("Warn: SigenergyAPI: Probe could not hook paho's on_publish (aiomqtt internals changed?) - PUBACK reason codes will not be captured")

                    async def _publish(topic, payload):
                        """Publish at QoS 1 and record how the broker acknowledged it."""
                        puback_codes.clear()
                        await client.publish(topic, payload=json.dumps(payload), qos=1)
                        code = puback_codes[-1] if puback_codes else None
                        ok, reason = _mqtt_ack_result(code)
                        no_subscribers = code is not None and _safe_int(getattr(code, "value", code), default=None) == MQTT_RC_NO_MATCHING_SUBSCRIBERS
                        report["publish"].append({"topic": topic, "ok": ok, "reason": reason, "no_subscribers": no_subscribers})
                        self.log("SigenergyAPI: Probe publish to {} {} - {}".format(topic, "accepted" if ok else "REFUSED", reason))

                    for sid in system_ids:
                        for pattern in (SIGENERGY_MQTT_TOPIC_CHANGE, SIGENERGY_MQTT_TOPIC_PERIOD, SIGENERGY_MQTT_TOPIC_ALARM):
                            topic = pattern.format(app_key=self.app_key, system_id=sid)
                            codes = await client.subscribe(topic)
                            ok, reason = _mqtt_ack_result(codes[0] if codes else None)
                            report["subscribe"].append({"topic": _safe(topic), "ok": ok, "reason": reason})
                            self.log("SigenergyAPI: Probe subscribe to {} {} - {}".format(_safe(topic), "granted" if ok else "REFUSED", reason))

                    for sub_topic in ("openapi/subscription/period", "openapi/subscription/change", "openapi/subscription/alarm"):
                        await _publish(sub_topic, {"accessToken": token, "systemIdList": list(system_ids)})

                    now_ts = int(self.wall_time())
                    for sid in system_ids:
                        command = self._build_battery_command(sid, active_mode, duration_minutes, now_ts, charging_power_kw=charging_power_kw)
                        self.log("SigenergyAPI: Probe sending command {}".format(command))
                        await _publish(SIGENERGY_MQTT_TOPIC_COMMAND, {"accessToken": token, "commands": [command]})

                    self.log("SigenergyAPI: Probe listening for {}s ...".format(listen_seconds))

                    async def _collect():
                        """Record every message the broker pushes until the listen window closes."""
                        async for message in client.messages:
                            raw = message.payload if isinstance(message.payload, (bytes, bytearray)) else str(message.payload).encode()
                            text = raw.decode("utf-8", errors="replace")
                            report["messages"].append({"topic": _safe(str(message.topic)), "payload": text})
                            self.log("SigenergyAPI: Probe received on {}: {}".format(_safe(str(message.topic)), text[:300]))

                    try:
                        await asyncio.wait_for(_collect(), timeout=listen_seconds)
                    except asyncio.TimeoutError:
                        pass
                return report
            except aiomqtt.MqttError as e:
                report["error"] = str(e)
                self.log("Warn: SigenergyAPI: Probe MQTT {} error: {}".format(protocol.name, e))
                if report["connected"]:
                    # Connected then dropped - falling back to another protocol would hide what happened
                    return report
        return report

    def _scan_filters(self, system_ids, extra_filters=None):
        """Topic filters for mqtt_topic_scan(), narrowest first.

        Order matters: some brokers drop the connection on a refused subscription, so the filters
        most likely to be granted - the caller's own, then those naming a system or the app key -
        come before the broad wildcards ("openapi/#", "#", "$SYS/#") that permissions often refuse.
        """
        filters = list(extra_filters or [])
        for sid in system_ids:
            filters += ["openapi/+/+/{}".format(sid), "openapi/{}/#".format(sid), "+/{}/#".format(sid)]
        filters += ["openapi/+/{}/#".format(self.app_key), "+/{}/#".format(self.app_key), "openapi/#", "#", "$SYS/#"]
        seen = set()
        return [f for f in filters if not (f in seen or seen.add(f))]

    async def mqtt_topic_scan(self, system_ids, extra_filters=None, listen_seconds=60, try_v5=True, max_messages=500):
        """Look for the topics the broker will actually deliver, in case Sigenergy has moved them.

        MQTT has no way to list topics, so this subscribes to a ladder of wildcard filters (see
        _scan_filters) and reports the SUBACK code for each - under MQTT 5 a refusal says where
        the permission boundary is - then asks for data as the listener does and records every
        message that arrives, by topic, with its retained flag (retained messages arrive at once,
        so they reveal topic names even when nothing is publishing).  The MQTT 5 properties aiomqtt
        throws away are kept: the CONNACK's (e.g. a server reference) and each ack's reason string.

        Nothing is published except the usual data-push subscription requests.

        Args:
            system_ids: Sigenergy system IDs to build per-system filters for.
            extra_filters: Further topic filters to try first.
            listen_seconds: How long to listen after subscribing.
            try_v5: Try MQTT 5 before falling back to 3.1.1.
            max_messages: Cap on stored message payloads (topic counts are always complete).

        Returns:
            Report dict: connected, protocol, error, connack (properties text), subscribe list of
            {filter, ok, reason}, publish list of {topic, ok, reason}, topics {topic: {count,
            retained}}, messages list of {topic, retained, payload}, listen_seconds.
        """
        report = {"connected": False, "protocol": None, "error": None, "ack_capture": True, "connack": "", "subscribe": [], "publish": [], "topics": {}, "messages": [], "listen_seconds": listen_seconds}
        token = await self.get_access_token()
        if not token:
            report["error"] = "no access token - REST authentication failed"
            return report

        def _safe(topic):
            """Mask the app_key, which appears in topics and filters."""
            return topic.replace(self.app_key, "<redacted>") if self.app_key else topic

        def _with_properties(reason, properties):
            """Append any MQTT 5 properties to an ack's reason text."""
            text = _mqtt_properties_text(properties)
            return "{} [{}]".format(reason, text) if text else reason

        filters = self._scan_filters(system_ids, extra_filters)
        protocols = [aiomqtt.ProtocolVersion.V5, aiomqtt.ProtocolVersion.V311] if try_v5 else [aiomqtt.ProtocolVersion.V311]
        for protocol in protocols:
            report["protocol"] = protocol.name
            pending = None
            try:
                client = self.mqtt_client(
                    hostname=self.mqtt_host,
                    port=self.mqtt_port,
                    username=self.app_key,
                    password=token,
                    tls_context=self._build_tls_context(),
                    keepalive=30,
                    protocol=protocol,
                )
                connect_acks, suback_properties, publish_acks = [], [], []
                hooked = [
                    _chain_paho_callback(client, "on_connect", lambda *args: connect_acks.append(args[4] if len(args) > 4 else None)),
                    _chain_paho_callback(client, "on_subscribe", lambda *args: suback_properties.append(args[4] if len(args) > 4 else None)),
                    _chain_paho_callback(client, "on_publish", lambda *args: publish_acks.append((args[3], args[4] if len(args) > 4 else None))),
                ]
                if not all(hooked):
                    report["ack_capture"] = False
                    self.log("Warn: SigenergyAPI: Scan could not hook paho's callbacks (aiomqtt internals changed?) - PUBACK codes and MQTT 5 properties will not be captured")
                async with client:
                    report["connected"] = True
                    report["error"] = None
                    report["connack"] = _mqtt_properties_text(connect_acks[-1] if connect_acks else None)
                    self.log("SigenergyAPI: Scan connected to {}:{} using MQTT {}{}".format(self.mqtt_host, self.mqtt_port, protocol.name, " - CONNACK {}".format(report["connack"]) if report["connack"] else ""))

                    for topic_filter in filters:
                        pending = "subscribing to {}".format(_safe(topic_filter))
                        suback_properties.clear()
                        codes = await client.subscribe(topic_filter)
                        ok, reason = _mqtt_ack_result(codes[0] if codes else None)
                        reason = _with_properties(reason, suback_properties[-1] if suback_properties else None)
                        report["subscribe"].append({"filter": _safe(topic_filter), "ok": ok, "reason": reason})
                        self.log("SigenergyAPI: Scan subscribe {} {} - {}".format(_safe(topic_filter), "granted" if ok else "REFUSED", reason))

                    for sub_topic in ("openapi/subscription/period", "openapi/subscription/change", "openapi/subscription/alarm"):
                        pending = "publishing to {}".format(sub_topic)
                        publish_acks.clear()
                        await client.publish(sub_topic, payload=json.dumps({"accessToken": token, "systemIdList": list(system_ids)}), qos=1)
                        code, properties = publish_acks[-1] if publish_acks else (None, None)
                        ok, reason = _mqtt_ack_result(code)
                        reason = _with_properties(reason, properties)
                        report["publish"].append({"topic": sub_topic, "ok": ok, "reason": reason})
                        self.log("SigenergyAPI: Scan publish to {} {} - {}".format(sub_topic, "accepted" if ok else "REFUSED", reason))

                    pending = "listening"
                    self.log("SigenergyAPI: Scan listening for {}s ...".format(listen_seconds))

                    async def _collect():
                        """Record every message the broker delivers until the listen window closes."""
                        async for message in client.messages:
                            topic = _safe(str(message.topic))
                            retained = bool(getattr(message, "retain", False))
                            entry = report["topics"].setdefault(topic, {"count": 0, "retained": False})
                            entry["count"] += 1
                            entry["retained"] = entry["retained"] or retained
                            raw = message.payload if isinstance(message.payload, (bytes, bytearray)) else str(message.payload).encode()
                            text = raw.decode("utf-8", errors="replace")
                            if len(report["messages"]) < max_messages:
                                report["messages"].append({"topic": topic, "retained": retained, "payload": text[:1000]})
                            self.log("SigenergyAPI: Scan received on {}{}: {}".format(topic, " (retained)" if retained else "", text[:300]))

                    try:
                        await asyncio.wait_for(_collect(), timeout=listen_seconds)
                    except asyncio.TimeoutError:
                        pass
                return report
            except aiomqtt.MqttError as e:
                report["error"] = "{}{}".format(e, " (while {})".format(pending) if pending else "")
                self.log("Warn: SigenergyAPI: Scan MQTT {} error: {}".format(protocol.name, report["error"]))
                if report["connected"]:
                    # Connected then dropped - most likely on the filter being subscribed - so report rather than retry
                    return report
        return report

    # -----------------------------------------------------------------------
    # HA entity publishing
    # -----------------------------------------------------------------------

    def _system_slug(self, system_id):
        """Return a short, safe slug for use in entity IDs.

        Uses the last 12 characters of the system ID (or the full string if
        shorter) to keep entity names manageable.
        """
        return str(system_id)[-12:].lower().replace("-", "_")

    def _get_battery_capacity_kwh(self, system_id):
        """Return the rated battery capacity in kWh for a system.

        Prefers batteryCapacity (kWh) from the system list or an MQTT change message.
        Falls back to summing ratedEnergy from individual Battery devices - the only source
        when systems are discovered from their device list and MQTT is quiet.

        ratedEnergy is documented and observed in kWh (9.04 per module; five modules matched the
        system list's 45.2).  An earlier response gave it in Ah (314 = 9.04kWh at the 28.8V
        pack voltage), so a value above SIGENERGY_RATED_ENERGY_AH_THRESHOLD - impossible for
        one module in kWh - is still converted from Ah.
        """
        system_info = self.systems.get(system_id, {})
        capacity = _safe_float(system_info.get("batteryCapacity", 0))
        if capacity > 0:
            return capacity

        # Fallback: sum device-level ratedEnergy (kWh, or Ah from older responses)
        for device in self.devices.get(system_id, []):
            if device.get("deviceType") == SIGENERGY_DEVICE_BATTERY:
                attr = device.get("attrMap", {})
                rated = _safe_float(attr.get("ratedEnergy", 0))
                if rated > SIGENERGY_RATED_ENERGY_AH_THRESHOLD:
                    rated = rated * SIGENERGY_BATTERY_NOMINAL_VOLTAGE_V / 1000.0
                capacity += rated
        return capacity

    def _system_status(self, system_id):
        """Return the system status: the system list's own when known, else the inverter device's.

        Systems discovered from their device list have no system-level status, so the Inverter
        (or AIO) device's status - same enum, e.g. "Normal" - stands in for it.
        """
        status = self.systems.get(system_id, {}).get("status")
        if status:
            return status
        for device in self.devices.get(system_id, []):
            if device.get("deviceType") in (SIGENERGY_DEVICE_INVERTER, SIGENERGY_DEVICE_AIO) and device.get("status"):
                return device["status"]
        return "Unknown"

    def _get_battery_max_power_kw(self, system_id, direction=None):
        """Return the combined rated battery power in kW for a system, capped at the inverter's maximum.

        Each direction is capped at the inverter's maximum in that direction (_get_inverter_max_power_kw).

        direction "charge" sums the modules' ratedChargePower and "discharge" their ratedDischargePower,
        which can be higher (a Sigenergy 8 kWh module is rated 4.2 kW charge, 4.8 kW discharge). A module
        reporting no discharge rating falls back to its charge rating. With no direction, the larger of the
        two is returned - the battery_rate_max that bounds both.
        """
        if direction is None:
            return max(self._get_battery_max_power_kw(system_id, "charge"), self._get_battery_max_power_kw(system_id, "discharge"))
        power = 0.0
        inverter_power = self._get_inverter_max_power_kw(system_id, direction)
        for device in self.devices.get(system_id, []):
            if device.get("deviceType") == SIGENERGY_DEVICE_BATTERY:
                attr = device.get("attrMap", {})
                charge_kw = _safe_float(attr.get("ratedChargePower", 0))
                if direction == "discharge":
                    power += _safe_float(attr.get("ratedDischargePower", 0)) or charge_kw
                else:
                    power += charge_kw

        # Fallback: inverter rated power
        # Also cap battery power at inverter power
        if power > 0:
            return min(power, inverter_power) if inverter_power > 0 else power
        else:
            return inverter_power

    def _get_inverter_max_power_kw(self, system_id, direction=None):
        """Return the inverter's maximum active power in kW for a system.

        The base is the device list's nameplate, the inverters' summed ratedActivePower. The plant's MQTT
        period message also reports its own ceilings, inverterMaxFeedInActivePowerW (exporting, so the
        "discharge" direction) and inverterMaxAbsorptionActivePowerW (importing, "charge"), which can be
        higher: an EC 6.0 SP is rated 6.0 kW but reports, and delivers, 6.6 kW (#5784). They are kept in
        self.inverter_ceilings, which is cached across restarts (see _store_inverter_ceilings). The higher of
        the nameplate and the reported ceiling is used, so a reported figure only ever raises the limit, and a
        figure more than SIGENERGY_INVERTER_CEILING_MAX_RATIO times the rating is taken as a bad reading.
        A system with no rating to compare against (no Inverter device in its list) ignores the reports.

        With no direction this is inverter_limit, which takes the feed-in ceiling. The plan applies
        inverter_limit to the inverter's AC output (PV plus battery), so the absorption figure, if higher,
        would let it plan exports the plant cannot make. The cost falls on charging: the plan also clips
        grid charging at inverter_limit (Prediction.run_prediction), so on a plant whose absorption ceiling
        is above its feed-in ceiling the plan charges at the feed-in figure, even though the charge rate
        published for inverter_limit_charge and the charge rate control's range use the absorption figure.
        """
        power = 0.0
        for device in self.devices.get(system_id, []):
            if device.get("deviceType") == SIGENERGY_DEVICE_INVERTER:
                attr = device.get("attrMap", {})
                power += _safe_float(attr.get("ratedActivePower", 0))
        ceilings = self.inverter_ceilings.get(system_id)
        if not isinstance(ceilings, dict):
            return power
        reported_kw = _safe_float(ceilings.get("charge" if direction == "charge" else "discharge", 0)) / 1000.0
        if power <= 0 or not math.isfinite(reported_kw) or reported_kw > power * SIGENERGY_INVERTER_CEILING_MAX_RATIO:
            return power
        return max(power, reported_kw)

    def _get_export_limit_w(self, system_id):
        """Return the grid export limit in W, or 99999 (no limit) when the system is not limiting export.

        Both fields only arrive in an ``openapi/change`` MQTT message (see _handle_mqtt_change):
          antiReflux "off" → 99999, whatever gridMaxBackfeedPowerW says
          antiReflux "on"  → gridMaxBackfeedPowerW, including 0 (zero export)
          antiReflux never reported → gridMaxBackfeedPowerW when above 0, otherwise 99999
        """
        grid_export = self.grid_export.get(system_id, {})
        anti_reflux = grid_export.get("antiReflux", None)
        backfeed_w = grid_export.get("gridMaxBackfeedPowerW", None)
        if anti_reflux == "off" or backfeed_w is None:
            return 99999
        if anti_reflux == "on" or backfeed_w > 0:
            return round(backfeed_w)
        return 99999

    # -----------------------------------------------------------------------
    # MQTT message handlers
    # -----------------------------------------------------------------------

    def _handle_mqtt_period(self, system_id, value_dict):
        """Handle a Sigenergy ``openapi/period`` MQTT message.

        The broker only includes fields that changed since the previous message,
        so ``value_dict`` is merged onto ``self.mqtt_period_raw[system_id]`` (the
        last known value of every raw field) rather than used on its own —
        otherwise any field that hasn't changed recently would read back as 0.
        Recomputes and overwrites ``self.energy_flow[system_id]`` from that merged
        state, except for fields this system has never reported at all, which keep
        whatever the REST poll last put there (see #4663). The ``period`` message is
        broadcast every ~5 s by the broker and carries inverter and storage
        power/SOC values.

        Field sign convention matches Predbat's own battery_power/grid_power convention:
          batteryPower — positive = discharging, negative = charging
          gridPower    — positive = export, negative = import
          pvPower      — always positive
          loadPower    — derived as ``pvPower + batteryPower - gridPower``
        Example message:
        {
            "PV power": "0.0",
            "gridPhaseCReactivePowerVar": "0.0",
            "inverterReactivePowerVar": "9.0",
            "inverterActivePowerW": "2681.0",
            "inverterPhaseBReactivePowerVar": "0.0",
            "inverterMaxAbsorptionActivePowerW": "12000.0",
            "onOffGridStatus": "0.0",
            "inverterPhaseAActivePowerW": "1345.0",
            "inverterPhaseBActivePowerW": "0.0",
            "gridActivePowerW": "3.0",
            "inverterMaxFeedInActivePowerW": "12000.0",
            "inverterPhaseAReactivePowerVar": "22.0",
            "inverterMaxFeedInReactivePowerVar": "7200.0",
            "storageChargeCapacityWh": "9520.0",
            "storageDischargeCapacityWh": "37410.0",
            "gridPhaseBReactivePowerVar": "0.0",
            "gridPhaseAActivePowerW": "3.0",
            "storageChargeDischargePowerW": "-2927.0",
            "operationalMode": "6.0",
            "storageSOC%": "79.7",
            "systemStatus": "1.0",
            "gridReactivePowerVar": "-238.0",
            "inverterMaxAbsorptionReactivePowerVar": "7200.0",
            "gridPhaseAReactivePowerVar": "-257.0",
            "batteryMaxDischargePowerW": "36051.0",
            "batteryMaxChargePowerW": "22032.0"
        }
        Args:
            system_id: Sigenergy system identifier extracted from the MQTT topic.
            value_dict: ``value`` sub-dict from the parsed MQTT payload (string→string).

        Returns:
            True when the message changed the inverter's stored power ceilings (see _store_inverter_ceilings),
            so the caller knows the rate controls' range has moved and must be republished.
        """
        # The broker only sends fields that changed, so merge onto the last known
        # raw values rather than treating an absent field as 0.
        raw = self.mqtt_period_raw.setdefault(system_id, {})
        raw.update(value_dict)

        ceilings_changed = self._store_inverter_ceilings(system_id)

        # A field the broker has *never* sent is still absent from the merged state, and defaulting
        # it to 0 here would overwrite a good value the REST poll already put in energy_flow with a
        # fabricated zero. Seen live in #4663: period messages carrying only "PV power" reset SoC to
        # 0%, which made Predbat replan against an empty battery mid-export. Keep the last known
        # value for anything this system has not actually reported yet.
        previous_flow = self.energy_flow.get(system_id, {})
        previous_status = self.system_status.get(system_id, {})

        def _field(raw_key, previous, flow_key, scale=1.0, negate=False):
            """Scaled value of raw_key, or the value already held for flow_key if never reported."""
            if raw_key not in raw:
                return previous.get(flow_key, 0.0)
            value = _safe_float(raw[raw_key]) * scale
            return -value if negate else value

        # Note: storageChargeDischargePowerW is negative when discharging, convert to Predbat
        bat_power_kw = _field("storageChargeDischargePowerW", previous_flow, "batteryPower", scale=1 / 1000.0, negate=True)
        pv_power_kw = _field("PV power", previous_flow, "pvPower", scale=1 / 1000.0)
        # Convert grid power, from positive=import to positive=export (same as Predbat)
        grid_power_kw = _field("gridActivePowerW", previous_flow, "gridPower", scale=1 / 1000.0, negate=True)
        # Energy balance in Predbat convention (bat: +discharge/-charge, grid: +export/-import):
        # load = pv + battery_discharge - grid_export
        load_power_kw = pv_power_kw + bat_power_kw - grid_power_kw

        flow = {
            "batterySoc": _field("storageSOC%", previous_flow, "batterySoc"),
            "batteryPower": bat_power_kw,
            "pvPower": pv_power_kw,
            "gridPower": grid_power_kw,
            "loadPower": max(0.0, load_power_kw),
            "evPower": 0.0,
            "inverterPower": _field("inverterActivePowerW", previous_flow, "inverterPower", scale=1 / 1000.0),
        }
        flow_status = {
            "chargeCapacity": _field("storageChargeCapacityWh", previous_status, "chargeCapacity", scale=1 / 1000.0),
            "dischargeCapacity": _field("storageDischargeCapacityWh", previous_status, "dischargeCapacity", scale=1 / 1000.0),
            "ratedChargePower": _field("batteryMaxChargePowerW", previous_status, "ratedChargePower", scale=1 / 1000.0),
            "ratedDischargePower": _field("batteryMaxDischargePowerW", previous_status, "ratedDischargePower", scale=1 / 1000.0),
            "operationalMode": _field("operationalMode", previous_status, "operationalMode"),
            "systemStatus": _field("systemStatus", previous_status, "systemStatus"),
        }
        self.energy_flow[system_id] = flow
        self.system_status[system_id] = flow_status
        if "operationalMode" in raw:
            self.current_mode[system_id] = int(_safe_float(raw["operationalMode"]))
        self.log(
            "SigenergyAPI: MQTT period {}: SOC {:.0f}% bat {:.2f}kW pv {:.2f}kW grid {:.2f}kW load {:.2f}kW".format(
                system_id, flow["batterySoc"], bat_power_kw, pv_power_kw, grid_power_kw, flow["loadPower"]
            )
        )
        return ceilings_changed

    def _store_inverter_ceilings(self, system_id):
        """Copy the inverter's reported power ceilings from the merged period state into self.inverter_ceilings.

        They are kept apart from the raw fields so they can be cached: a fixed ceiling is not necessarily sent
        again after a restart. They are read from the merged state, and are taken from a period message too
        stale for its live readings to be used, because a ceiling is a fixed plant figure rather than a reading.
        Only a usable (finite, positive) figure is kept; the plausibility check against the rating is left to
        _get_inverter_max_power_kw, which also has to apply it to a figure restored from the cache.

        Returns:
            True when a stored figure was added or changed.
        """
        raw = self.mqtt_period_raw.get(system_id, {})
        changed = False
        for name, field in SIGENERGY_INVERTER_CEILING_FIELDS.items():
            ceiling_w = _safe_float(raw.get(field, None), None)
            if ceiling_w is not None and math.isfinite(ceiling_w) and ceiling_w > 0:
                stored = self.inverter_ceilings.setdefault(system_id, {})
                if stored.get(name) != ceiling_w:
                    stored[name] = ceiling_w
                    changed = True
        return changed

    def _handle_mqtt_change(self, system_id, value_dict):
        """Handle a Sigenergy ``openapi/change`` MQTT message.

        Updates ``self.controls[system_id]`` with the SOC limit values,
        capacity/power fields in ``self.systems[system_id]`` and the export
        limiting fields in ``self.grid_export[system_id]``.

        The ``change`` topic fires whenever the inverter's configuration
        changes (e.g. via the Sigenergy app or a remote API command), which can
        be days apart - hence grid_export is cached across restarts.

        The SoC cut-offs are the plant's own settings, read-only to Predbat, kept in
        ``self.device_cutoffs[system_id]`` (cached, as with grid_export):
          backupCutOffSOC%    → battery_min_soc (the hard floor, via the battery_reserve_min sensor)
          dischargeCutOffSOC% → reserve (the floor for discharging to the grid)
          chargeCutOffSOC%    → charge target_soc
          antiReflux + gridMaxBackfeedPowerW → export limit (see _get_export_limit_w)

        Example message, from a plant with a 3.68 kW G98 export cap on a 12 kW inverter:
        {
            "antiReflux": "on",
            "batteryRatedChargePowerW": "13200.0",
            "batteryRatedCapabilityWh": "27120.0",
            "backupCutOffSOC%": "16.0",
            "inverterMaxAbsorptionPowerW": "12000.0",
            "peakShavingStatus": "off",
            "stormWatchStatus": "off",
            "batteryRatedDischargePowerW": "14400.0",
            "inverterMaxActivePowerW": "12000.0",
            "dischargeCutOffSOC%": "0.0",
            "chargeCutOffSOC%": "100.0",
            "peakShavingCutOffSOC%": "0.0",
            "gridMaxBackfeedPowerW": "3680.0",
            "inverterMaxApprentPowerVar": "12000.0"
        }

        Args:
            system_id: Sigenergy system identifier.
            value_dict: ``value`` sub-dict from the parsed MQTT payload.
        """
        # Update controls
        if system_id not in self.controls:
            self.controls[system_id] = {}

        # Merged field by field - a message may carry only the cut-off that changed
        backup_cutoff = _safe_float(value_dict.get("backupCutOffSOC%", None), None)
        if backup_cutoff is not None:
            self.device_cutoffs.setdefault(system_id, {})["backup"] = backup_cutoff

        discharge_cutoff = _safe_float(value_dict.get("dischargeCutOffSOC%", None), None)
        if discharge_cutoff is not None:
            self.device_cutoffs.setdefault(system_id, {})["discharge"] = discharge_cutoff
            self.controls[system_id]["reserve"] = discharge_cutoff

        charge_target = _safe_float(value_dict.get("chargeCutOffSOC%", None), None)
        if charge_target is not None:
            if "charge" not in self.controls[system_id]:
                self.controls[system_id]["charge"] = {}
            self.controls[system_id]["charge"]["target_soc"] = charge_target

        # Update system capacity / power limits
        if system_id not in self.systems:
            self.systems[system_id] = {}

        capacity_wh = _safe_float(value_dict.get("batteryRatedCapabilityWh", None))
        if capacity_wh:
            self.systems[system_id]["batteryCapacity"] = capacity_wh / 1000.0

        for mqtt_field, sys_key in (
            ("batteryRatedChargePowerW", "ratedChargePower"),
            ("batteryRatedDischargePowerW", "ratedDischargePower"),
            ("inverterMaxActivePowerW", "ratedActivePower"),
        ):
            val = _safe_float(value_dict.get(mqtt_field, None))
            if val:
                self.systems[system_id][sys_key] = val / 1000.0

        # Export limiting - merged field by field, since a message may carry only what changed. Unlike the
        # rated powers above a 0 W backfeed is kept, as with antiReflux on it means zero export.
        anti_reflux = value_dict.get("antiReflux", None)
        if isinstance(anti_reflux, str) and anti_reflux.strip():
            self.grid_export.setdefault(system_id, {})["antiReflux"] = anti_reflux.strip().lower()
        backfeed_w = _safe_float(value_dict.get("gridMaxBackfeedPowerW", None), None)
        if backfeed_w is not None and backfeed_w >= 0:
            self.grid_export.setdefault(system_id, {})["gridMaxBackfeedPowerW"] = backfeed_w

        self.log(
            "SigenergyAPI: MQTT change {}: backup_cutoff={}% discharge_cutoff={}% charge_target={}%".format(
                system_id, backup_cutoff, discharge_cutoff, charge_target
            )
        )

    def _handle_mqtt_alarm(self, system_id, payload_list):
        """Handle a Sigenergy ``openapi/alarm`` MQTT message.

        Args:
            system_id: Sigenergy system identifier.
            payload_list: Parsed payload list from the MQTT message.
        """
        self.log("Warn: SigenergyAPI: MQTT alarm for system {}: {}".format(system_id, payload_list))

    async def _restore_change_subscription(self, client, payload, cancelled_at):
        """Best-effort bounded recovery of this connection's cancelled change push before disconnecting."""
        async def restore():
            """Keep the broker's resubscribe pause, then restore with the original connection and payload."""
            remaining = max(0, cancelled_at + SIGENERGY_MQTT_RESUBSCRIBE_DELAY - self.monotonic())
            if remaining:
                await self.sleep(remaining)
            await client.publish("openapi/subscription/change", payload=payload, qos=1)

        try:
            await asyncio.wait_for(restore(), timeout=SIGENERGY_MQTT_RESUBSCRIBE_DELAY + SIGENERGY_MQTT_RESTORE_TIMEOUT)
        except asyncio.CancelledError:
            self.log("Warn: SigenergyAPI: Change subscription restoration cancelled")
            raise
        except Exception as error:
            # Exception text can contain credentials or payloads; only its class is diagnostic.
            self.log("Warn: SigenergyAPI: Change subscription restoration failed ({})".format(type(error).__name__))

    async def _request_mqtt_subscriptions(self, client, payload):
        """Reset subscriptions without leaving the shared change push cancelled if setup is interrupted."""
        change_pending = True
        cancelled_at = None
        try:
            # The request may have reached the broker even when publishing raises or is cancelled.
            await client.publish(SIGENERGY_MQTT_TOPIC_UNSUBSCRIBE_CHANGE, payload=payload, qos=1)
            cancelled_at = self.monotonic()
            await self.sleep(SIGENERGY_MQTT_RESUBSCRIBE_DELAY)
            for topic in ("openapi/subscription/period", "openapi/subscription/change", "openapi/subscription/alarm"):
                await client.publish(topic, payload=payload, qos=1)
                if topic == "openapi/subscription/change":
                    change_pending = False
        finally:
            if change_pending:
                await self._restore_change_subscription(client, payload, self.monotonic() if cancelled_at is None else cancelled_at)

    async def _mqtt_listener_loop(self):
        """Persistent MQTT listener coroutine.

        Runs for the lifetime of the component (until ``self.api_stop`` is set).
        On each (re)connect cycle:
          1. Refreshes the access token.
          2. Opens a TLS MQTT connection to the Sigenergy broker.
          3. Subscribes to change/period/alarm topics for each managed system.
          4. Publishes Sigenergy application-level subscription requests.
          5. Dispatches incoming messages to the appropriate handler.
          6. Publishes updated HA entities when data changes.
          7. Reconnects automatically on any error or clean broker disconnect.

        This coroutine is started as an ``asyncio.Task`` from ``run()`` after
        first successful authentication, and cancelled in ``final()``.
        """
        if not HAS_AIOMQTT:
            self.log("Error: SigenergyAPI: aiomqtt is not installed — MQTT listener cannot start")
            return

        reconnect_delay = 5
        attempt = 0
        system_id_list = list(self.systems.keys()) if self.systems else []

        while not self.api_stop:
            attempt += 1
            self.log("SigenergyAPI: MQTT listener connecting (attempt #{}) ...".format(attempt))
            try:
                token = await self.get_access_token()
                if not token:
                    # Wait out any login cooldown rather than re-asking every few seconds for a token that cannot come yet
                    wait = max(reconnect_delay, self._auth_retry_at - self.monotonic())
                    self.log("Warn: SigenergyAPI: MQTT token refresh failed; retrying in {:.0f}s".format(wait))
                    await self.sleep(wait)
                    continue

                # Refresh system list for subscription if not yet known
                if not system_id_list:
                    system_id_list = list(self.systems.keys())

                # Subscribe only to the systems we manage - the broker topic includes the
                # system_id, so a "#" wildcard here would also deliver messages for other
                # systems on the same app_key that we are not managing (e.g. excluded by
                # system_id_filter).
                topics = []
                for sid in system_id_list:
                    topics.append(SIGENERGY_MQTT_TOPIC_CHANGE.format(app_key=self.app_key, system_id=sid))
                    topics.append(SIGENERGY_MQTT_TOPIC_PERIOD.format(app_key=self.app_key, system_id=sid))
                    topics.append(SIGENERGY_MQTT_TOPIC_ALARM.format(app_key=self.app_key, system_id=sid))

                tls_context = self._build_tls_context()
                async with self.mqtt_client(
                    hostname=self.mqtt_host,
                    port=SIGENERGY_MQTT_PORT,
                    username=self.app_key,
                    password=token,
                    tls_context=tls_context,
                    keepalive=60,
                ) as client:
                    self.log("SigenergyAPI: MQTT connected to {}:{}".format(self.mqtt_host, SIGENERGY_MQTT_PORT))
                    for topic in topics:
                        await client.subscribe(topic)

                    sub_payload = json.dumps({"accessToken": token, "systemIdList": system_id_list})
                    # Sigenergy only sends the full openapi/change snapshot (export limit, SoC cut-offs) when it registers
                    # a new change subscription - re-subscribing after a restart gets nothing. Cancelling it first makes
                    # every connect a new registration, so the snapshot comes straight back. The two go on different
                    # topics, so their order isn't guaranteed - sent back to back, the cancel can land second and leave
                    # the system with no change subscription at all (seen on 2 of 29 live plants), hence the pause.
                    await self._request_mqtt_subscriptions(client, sub_payload)
                    self.log("SigenergyAPI: MQTT subscriptions published for {} system(s)".format(len(system_id_list)))

                    async for message in client.messages:
                        if self.api_stop:
                            break

                        # Parse topic: openapi/{type}/{app_key}/{system_id}
                        topic_str = str(message.topic)
                        parts = topic_str.split("/")
                        # The topic embeds app_key (the MQTT broker username), so mask it before
                        # any log line prints the topic — same leak class as the publish payload.
                        safe_topic = topic_str.replace(self.app_key, "<redacted>") if self.app_key else topic_str
                        # Expected: ['openapi', type, app_key, system_id]
                        if len(parts) < 4:
                            continue
                        msg_type = parts[1]   # change / period / alarm
                        msg_sid = parts[3]    # system ID

                        # Decode payload
                        raw = message.payload if isinstance(message.payload, (bytes, bytearray)) else str(message.payload).encode()
                        try:
                            payload = json.loads(raw.decode("utf-8", errors="replace"))
                        except (json.JSONDecodeError, ValueError):
                            self.log("Warn: SigenergyAPI: MQTT non-JSON payload on {}: {}".format(safe_topic, raw[:120]))
                            continue

                        # Each message is a list of device-level entries; process each
                        entries = payload if isinstance(payload, list) else [payload]
                        for entry in entries:
                            entry_sid = entry.get("systemId", msg_sid)
                            if entry_sid not in self.systems:
                                # Defensive belt-and-suspenders: subscriptions are scoped to
                                # self.systems, but ignore anything outside that list in case
                                # a stray message arrives (e.g. system list changed mid-connection).
                                continue
                            self.last_mqtt_update[entry_sid] = self.wall_time()
                            self.last_mqtt_mono[entry_sid] = self.monotonic()
                            value_dict = entry.get("value", {})
                            self.log("SigenergyAPI: MQTT message on {} for system {}: type={} value={}".format(safe_topic, entry_sid, msg_type, value_dict))
                            if msg_type == "period":
                                # statisticsTime is when the reading was taken. The broker can fall far behind
                                # (2h on 2026-10-25) while still delivering on time, so arrival alone says nothing
                                # A message without it cannot be judged, so it is taken as current, as before
                                statistics_time = _safe_float(entry.get("statisticsTime", 0))
                                lag = self.last_mqtt_update[entry_sid] - statistics_time if statistics_time > 0 else 0
                                self.mqtt_data_lag[entry_sid] = lag
                                if lag > SIGENERGY_MQTT_STALE_SECONDS:
                                    # Keep the fields for later delta messages, but leave energy_flow to the REST poll
                                    self.mqtt_period_raw.setdefault(entry_sid, {}).update(value_dict)
                                    self.log(
                                        "Warn: SigenergyAPI: MQTT period data for {} is {:.0f} minutes old (reading taken {}), ignoring it and using REST energyFlow instead".format(
                                            entry_sid, lag / 60, datetime.fromtimestamp(statistics_time, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
                                        )
                                    )
                                    # The power ceiling is a fixed figure, not a reading, so a stale message's still counts
                                    if self._store_inverter_ceilings(entry_sid) and self.api_started:
                                        await self.publish_controls(entry_sid)
                                    continue
                                ceilings_changed = self._handle_mqtt_period(entry_sid, value_dict)
                                if self.api_started:
                                    # The rate controls' max follows the ceiling, and publish_controls() is not on the poll cadence
                                    if ceilings_changed:
                                        await self.publish_controls(entry_sid)
                                    await self.publish_system_entities(entry_sid)
                            elif msg_type == "change":
                                self._handle_mqtt_change(entry_sid, value_dict)
                                if self.api_started:
                                    await self.publish_controls(entry_sid)
                                    await self.publish_system_entities(entry_sid)
                            elif msg_type == "alarm":
                                self._handle_mqtt_alarm(entry_sid, entries)

                # Broker closed connection cleanly
                self.log("Warn: SigenergyAPI: MQTT connection closed by broker — reconnecting in {}s".format(reconnect_delay))
                await self.sleep(reconnect_delay)

            except aiomqtt.MqttError as e:
                self.log("Warn: SigenergyAPI: MQTT error: {} — reconnecting in {}s".format(e, reconnect_delay))
                await self.sleep(reconnect_delay)
            except asyncio.CancelledError:
                self.log("SigenergyAPI: MQTT listener cancelled")
                return
            except Exception as e:
                self.log("Warn: SigenergyAPI: MQTT unexpected error ({}): {} — reconnecting in {}s".format(type(e).__name__, e, reconnect_delay))
                await self.sleep(reconnect_delay)

        self.log("SigenergyAPI: MQTT listener stopped")

    async def publish_system_entities(self, system_id):
        """Publish Home Assistant entities for a system.

        Publishes realtime energy-flow data (battery SOC/power, PV power,
        grid power, load power) and daily generation summary.

        Args:
            system_id: Sigenergy system unique identifier.
        """
        slug = self._system_slug(system_id)
        system_info = self.systems.get(system_id, {})
        system_name = system_info.get("systemName", system_id)
        flow = self.energy_flow.get(system_id, {})
        flow_status = self.system_status.get(system_id, {})
        summary = self.daily_summary.get(system_id, {})

        battery_soc_pct = _safe_float(flow.get("batterySoc", 0))
        battery_power_kw = _safe_float(flow.get("batteryPower", 0))
        pv_power_kw = _safe_float(flow.get("pvPower", 0))
        grid_power_kw = _safe_float(flow.get("gridPower", 0))
        load_power_kw = _safe_float(flow.get("loadPower", 0))
        ev_power_kw = _safe_float(flow.get("evPower", 0))

        daily_yield_kwh = _safe_float(summary.get("dailyPowerGeneration", 0))
        monthly_yield_kwh = _safe_float(summary.get("monthlyPowerGeneration", 0))
        annual_yield_kwh = _safe_float(summary.get("annualPowerGeneration", 0))
        lifetime_yield_kwh = _safe_float(summary.get("lifetimePowerGeneration", 0))

        capacity_kwh = self._get_battery_capacity_kwh(system_id)
        battery_soc_kwh = round(battery_soc_pct * capacity_kwh / 100.0, 3)
        battery_max_kw = self._get_battery_max_power_kw(system_id)
        battery_charge_max_kw = self._get_battery_max_power_kw(system_id, "charge")
        battery_discharge_max_kw = self._get_battery_max_power_kw(system_id, "discharge")
        inverter_max_kw = self._get_inverter_max_power_kw(system_id)

        # --- Battery SOC (kWh) ---
        self.dashboard_item(
            "sensor.{}_sigenergy_{}_battery_soc".format(self.prefix, slug),
            state=battery_soc_kwh,
            attributes={
                "friendly_name": "Sigenergy {} Battery SOC".format(system_name),
                "unit_of_measurement": "kWh",
                "device_class": "energy",
                "state_class": "measurement",
                "soc_percent": battery_soc_pct,
                "soc_max": capacity_kwh,
            },
            app="sigenergy",
        )

        # --- Battery SOC percentage ---
        self.dashboard_item(
            "sensor.{}_sigenergy_{}_battery_soc_percent".format(self.prefix, slug),
            state=battery_soc_pct,
            attributes={
                "friendly_name": "Sigenergy {} Battery SOC %".format(system_name),
                "unit_of_measurement": "%",
                "device_class": "battery",
                "state_class": "measurement",
            },
            app="sigenergy",
        )

        # --- Battery power (W, positive=charging) ---
        self.dashboard_item(
            "sensor.{}_sigenergy_{}_battery_power".format(self.prefix, slug),
            state=round(battery_power_kw * 1000),
            attributes={
                "friendly_name": "Sigenergy {} Battery Power".format(system_name),
                "unit_of_measurement": "W",
                "device_class": "power",
                "state_class": "measurement",
            },
            app="sigenergy",
        )

        # --- PV power (W) ---
        self.dashboard_item(
            "sensor.{}_sigenergy_{}_pv_power".format(self.prefix, slug),
            state=round(pv_power_kw * 1000),
            attributes={
                "friendly_name": "Sigenergy {} PV Power".format(system_name),
                "unit_of_measurement": "W",
                "device_class": "power",
                "state_class": "measurement",
            },
            app="sigenergy",
        )

        # --- Grid power (W, positive=import from grid) ---
        self.dashboard_item(
            "sensor.{}_sigenergy_{}_grid_power".format(self.prefix, slug),
            state=round(grid_power_kw * 1000),
            attributes={
                "friendly_name": "Sigenergy {} Grid Power".format(system_name),
                "unit_of_measurement": "W",
                "device_class": "power",
                "state_class": "measurement",
            },
            app="sigenergy",
        )

        # --- Load power (W) ---
        self.dashboard_item(
            "sensor.{}_sigenergy_{}_load_power".format(self.prefix, slug),
            state=round(load_power_kw * 1000),
            attributes={
                "friendly_name": "Sigenergy {} Load Power".format(system_name),
                "unit_of_measurement": "W",
                "device_class": "power",
                "state_class": "measurement",
            },
            app="sigenergy",
        )

        # --- EV charger power (W) ---
        self.dashboard_item(
            "sensor.{}_sigenergy_{}_ev_power".format(self.prefix, slug),
            state=round(ev_power_kw * 1000),
            attributes={
                "friendly_name": "Sigenergy {} EV Power".format(system_name),
                "unit_of_measurement": "W",
                "device_class": "power",
                "state_class": "measurement",
            },
            app="sigenergy",
        )

        # --- Daily PV yield (kWh) ---
        self.dashboard_item(
            "sensor.{}_sigenergy_{}_pv_today".format(self.prefix, slug),
            state=round(daily_yield_kwh, 3),
            attributes={
                "friendly_name": "Sigenergy {} PV Today".format(system_name),
                "unit_of_measurement": "kWh",
                "device_class": "energy",
                "state_class": "total_increasing",
            },
            app="sigenergy",
        )

        # --- Lifetime energy totals (kWh, from /v1/history level=Lifetime) ---
        history = self.history_totals.get(system_id, {})
        for node_id, node_slug, friendly in SIGENERGY_HISTORY_NODES:
            if node_id == "TO_LOAD":
                # House load plus the EV chargers, see SIGENERGY_LOAD_NODES
                value = sum(_safe_float(history.get(load_node, 0)) for load_node in SIGENERGY_LOAD_NODES)
            else:
                value = _safe_float(history.get(node_id, 0))
            self.dashboard_item(
                "sensor.{}_sigenergy_{}_{}".format(self.prefix, slug, node_slug),
                state=round(value, 3),
                attributes={
                    "friendly_name": "Sigenergy {} {}".format(system_name, friendly),
                    "unit_of_measurement": "kWh",
                    "device_class": "energy",
                    "state_class": "total_increasing",
                },
                app="sigenergy",
            )

        # --- Battery capacity (kWh) ---
        self.dashboard_item(
            "sensor.{}_sigenergy_{}_battery_capacity".format(self.prefix, slug),
            state=round(capacity_kwh, 3),
            attributes={
                "friendly_name": "Sigenergy {} Battery Capacity".format(system_name),
                "unit_of_measurement": "kWh",
                "device_class": "energy",
            },
            app="sigenergy",
        )

        # --- Battery max charge/discharge power (W) ---
        self.dashboard_item(
            "sensor.{}_sigenergy_{}_battery_rate_max".format(self.prefix, slug),
            state=round(battery_max_kw * 1000),
            attributes={
                "friendly_name": "Sigenergy {} Battery Max Power".format(system_name),
                "unit_of_measurement": "W",
                "device_class": "power",
            },
            app="sigenergy",
        )
        self.dashboard_item(
            "sensor.{}_sigenergy_{}_battery_charge_rate_max".format(self.prefix, slug),
            state=round(battery_charge_max_kw * 1000),
            attributes={
                "friendly_name": "Sigenergy {} Battery Max Charge Power".format(system_name),
                "unit_of_measurement": "W",
                "device_class": "power",
            },
            app="sigenergy",
        )
        self.dashboard_item(
            "sensor.{}_sigenergy_{}_battery_discharge_rate_max".format(self.prefix, slug),
            state=round(battery_discharge_max_kw * 1000),
            attributes={
                "friendly_name": "Sigenergy {} Battery Max Discharge Power".format(system_name),
                "unit_of_measurement": "W",
                "device_class": "power",
            },
            app="sigenergy",
        )

        # --- Inverter limit (W) ---
        self.dashboard_item(
            "sensor.{}_sigenergy_{}_inverter_limit".format(self.prefix, slug),
            state=round(inverter_max_kw * 1000),
            attributes={
                "friendly_name": "Sigenergy {} Inverter Limit".format(system_name),
                "unit_of_measurement": "W",
                "device_class": "power",
            },
            app="sigenergy",
        )

        # --- Export limit (W) ---
        self.dashboard_item(
            "sensor.{}_sigenergy_{}_export_limit".format(self.prefix, slug),
            state=self._get_export_limit_w(system_id),
            attributes={
                "friendly_name": "Sigenergy {} Export Limit".format(system_name),
                "unit_of_measurement": "W",
                "device_class": "power",
            },
            app="sigenergy",
        )

        # --- Battery reserve min (%) ---
        # Only published once the plant has reported its backup cut-off: until then the entity is absent and
        # battery_min_soc falls back to Predbat's own default rather than a guess
        if "backup" in self.device_cutoffs.get(system_id, {}):
            self.dashboard_item(
                "sensor.{}_sigenergy_{}_battery_reserve_min".format(self.prefix, slug),
                state=round(self.device_cutoffs[system_id]["backup"]),
                attributes={
                    "friendly_name": "Sigenergy {} Battery Reserve Min".format(system_name),
                    "unit_of_measurement": "%",
                },
                app="sigenergy",
            )

        # --- Operational mode (string) ---
        # flow_status (from MQTT) is preferred as it's the freshest, but fall back to the
        # REST-sourced current_mode (fetch_current_mode) so this doesn't read "Unknown" before
        # MQTT has delivered its first message — e.g. during startup or while MQTT is unavailable.
        if "operationalMode" in flow_status:
            op_mode_int = int(_safe_float(flow_status["operationalMode"], -1))
        else:
            op_mode_int = self.current_mode.get(system_id, -1)
        op_mode_str = SIGENERGY_MODE_NAMES.get(op_mode_int, "Unknown ({})".format(op_mode_int) if op_mode_int >= 0 else "Unknown")
        sys_status_int = int(_safe_float(flow_status.get("systemStatus", -1), -1))
        sys_status_str = SIGENERGY_SYSTEM_STATUS_NAMES.get(sys_status_int, "Unknown ({})".format(sys_status_int) if sys_status_int >= 0 else "Unknown")
        self.dashboard_item(
            "sensor.{}_sigenergy_{}_operational_mode".format(self.prefix, slug),
            state=op_mode_str,
            attributes={
                "friendly_name": "Sigenergy {} Operational Mode".format(system_name),
                "mode_id": op_mode_int if op_mode_int >= 0 else None,
                "system_status": sys_status_str,
                "system_status_id": sys_status_int if sys_status_int >= 0 else None,
                "charge_capacity_kwh": flow_status.get("chargeCapacity", 0),
                "discharge_capacity_kwh": flow_status.get("dischargeCapacity", 0),
                "rated_charge_power_kw": flow_status.get("ratedChargePower", 0),
                "rated_discharge_power_kw": flow_status.get("ratedDischargePower", 0),
            },
            app="sigenergy",
        )

        # --- Last MQTT update time ---
        last_mqtt_ts = self.last_mqtt_update.get(system_id, 0)
        if last_mqtt_ts > 0:
            from datetime import timezone
            last_update_str = datetime.fromtimestamp(last_mqtt_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
        else:
            last_update_str = "unknown"
        self.dashboard_item(
            "sensor.{}_sigenergy_{}_time".format(self.prefix, slug),
            state=last_update_str,
            attributes={
                "friendly_name": "Sigenergy {} Last Update".format(system_name),
                "icon": "mdi:clock",
                "state_class": "timestamp",
            },
            app="sigenergy",
        )

        # --- System status ---
        system_status = self._system_status(system_id)
        self.dashboard_item(
            "sensor.{}_sigenergy_{}_status".format(self.prefix, slug),
            state=system_status,
            attributes={
                "friendly_name": "Sigenergy {} Status".format(system_name),
                "system_id": system_id,
                "system_name": system_name,
                "pv_capacity": system_info.get("pvCapacity"),
                "battery_capacity_kwh": capacity_kwh,
                "daily_yield_kwh": daily_yield_kwh,
                "monthly_yield_kwh": monthly_yield_kwh,
                "annual_yield_kwh": annual_yield_kwh,
                "lifetime_yield_kwh": lifetime_yield_kwh,
            },
            app="sigenergy",
        )

    # -----------------------------------------------------------------------
    # Automatic configuration
    # -----------------------------------------------------------------------

    def _discovery_entities(self, system_id):
        """Every setting the record binds for one system, as discovery entity descriptors - what the previous automatic configuration bound.

        Entity ids use _system_slug() and the same format strings _legacy_bindings() uses, so the two
        cannot drift; tests/test_sigenergy.py checks they agree both ways. reserve is read-only: SIGCLOUD
        has no reserve control, and the component overwrites the entity from the discharge cut-off.
        inverter_time carries the ISO format the sensor really publishes. pv_today is this system's own
        native PV lifetime; its third-party PV lifetime is counted in the same summed list through the record's
        extra_entities (_discovery_extra_entities()).
        """
        stem = "{}_sigenergy_{}".format(self.prefix, self._system_slug(system_id))

        def sensor(leaf, unit=None, **fields):
            """A read-only binding to one of the system's published sensors."""
            descriptor = {"entity_id": "sensor.{}_{}".format(stem, leaf), "access": "r", **fields}
            if unit:
                descriptor["unit"] = unit
            return descriptor

        def control(domain, leaf, access="rw", **fields):
            """A binding to one of the control entities Predbat writes."""
            return {"entity_id": "{}.{}_{}".format(domain, stem, leaf), "access": access, "domain": domain, **fields}

        return {
            "soc_kw": sensor("battery_soc", "kWh"),
            "soc_max": sensor("battery_capacity", "kWh"),
            "battery_power": sensor("battery_power", "W"),
            "battery_rate_max": sensor("battery_rate_max", "W"),
            "inverter_limit_charge": sensor("battery_charge_rate_max", "W"),
            "inverter_limit_discharge": sensor("battery_discharge_rate_max", "W"),
            "inverter_limit": sensor("inverter_limit", "W"),
            "export_limit": sensor("export_limit", "W"),
            "battery_min_soc": sensor("battery_reserve_min", "%"),
            "pv_power": sensor("pv_power", "W"),
            "grid_power": sensor("grid_power", "W"),
            "load_power": sensor("load_power", "W"),
            "pv_today": sensor("pv_lifetime", "kWh"),
            "load_today": sensor("load_lifetime", "kWh"),
            "import_today": sensor("grid_import_lifetime", "kWh"),
            "export_today": sensor("grid_export_lifetime", "kWh"),
            "inverter_time": sensor("time", format=SIGENERGY_DISCOVERY_CLOCK_FORMAT),
            "charge_start_time": control("select", "charge_start_time", format="HH:MM:SS"),
            "charge_end_time": control("select", "charge_end_time", format="HH:MM:SS"),
            "charge_limit": control("number", "charge_target_soc", unit="%"),
            "scheduled_charge_enable": control("switch", "charge_enable"),
            "charge_rate": control("number", "charge_rate", unit="W"),
            "discharge_start_time": control("select", "export_start_time", format="HH:MM:SS"),
            "discharge_end_time": control("select", "export_end_time", format="HH:MM:SS"),
            "discharge_target_soc": control("number", "export_target_soc", unit="%"),
            "scheduled_discharge_enable": control("switch", "export_enable"),
            "discharge_rate": control("number", "export_rate", unit="W"),
            "reserve": control("number", "reserve", access="r", unit="%"),
        }

    def _discovery_extra_entities(self, system_id):
        """The record's extra_entities for one system: its third-party PV lifetime, counted in pv_today beside its own.

        A Sigenergy system can have a co-located third-party inverter feeding the same battery, and the previous automatic
        configuration summed both lifetimes into pv_today for every system, whether or not one is fitted (the sensor then
        reads 0). A record binds one entity per setting, so entities holds the native lifetime and this one goes here; the
        coordinator adds it to the summed list wherever the system has a slot.
        """
        stem = "{}_sigenergy_{}".format(self.prefix, self._system_slug(system_id))
        return {"pv_today": [{"entity_id": "sensor.{}_third_party_pv_lifetime".format(stem), "access": "r", "unit": "kWh"}]}

    def _discovery_ratings(self, system_id):
        """The figures the system reports, under Predbat's setting names (spec D14).

        soc_max is the system's own batteryCapacity, never the module sum that may be converted from Ah.
        battery_rate_max is left out: _get_battery_max_power_kw() caps it at the inverter's maximum, so it
        is derived. export_limit is given only when the plant has reported one (not the 99999 sentinel).
        """
        ratings = {}
        inverter_kw = self._get_inverter_max_power_kw(system_id)
        if inverter_kw > 0:
            ratings["inverter_limit"] = round(inverter_kw * 1000, 1)
        capacity = _safe_float(self.systems.get(system_id, {}).get("batteryCapacity", 0))
        if capacity > 0:
            ratings["soc_max"] = capacity
        export_limit = self._get_export_limit_w(system_id)
        if export_limit != 99999:
            ratings["export_limit"] = export_limit
        backup = self.device_cutoffs.get(system_id, {}).get("backup")
        if backup is not None:
            ratings["battery_min_soc"] = _safe_float(backup)
        return ratings

    def build_discovery(self):
        """
        Describe the Sigenergy systems for the discovery catalogue.

        One record per system, in automatic_config()'s order, keyed by the system's first inverter (or
        AIO) serial with every inverter's serial in serials when there is more than one. The system id is
        not secret, so it is reported in hardware_ids beside the serial and stays readable, as do the
        entity ids built from it. The system's entity slug (_system_slug(), the last 12 characters of the id,
        lowercased, as every predbat_sigenergy_<system>_* entity carries it) is its account id, so a slot
        configured by hand with those entities is taken over (match_account_ids in automatic_config()).
        A system detect_ac_coupled() has found to be AC coupled - third-party PV,
        no native PV - is battery only; otherwise it is a hybrid with solar and battery.

        hybrid is the inverse of detect_ac_coupled(): False when AC coupled, True when the lifetime totals
        show native PV, left out while undecided (no totals, or no PV yet). The totals are read before the
        report is filed each cycle, so it is set from the first report once they exist. The discovery
        coordinator sets inverter_hybrid from it; Sigenergy no longer writes that switch itself.

        Each EV charger with recorded energy (_ev_chargers()) is a chargers record of its own, with its lifetime energy.
        It serves no car, as Sigenergy does not say whether one is plugged in.

        Never reported: the system name and the API credentials.

        Returns None when no system has been discovered.
        """
        if not self.systems:
            return None
        inverters = []
        for system_id in self.systems:
            serials = [str(device["serialNumber"]) for device in self.devices.get(system_id, []) if device.get("deviceType") in (SIGENERGY_DEVICE_INVERTER, SIGENERGY_DEVICE_AIO) and device.get("serialNumber")]
            hardware_ids = {"system_id": str(system_id)}
            if serials:
                hardware_ids = {"serial": serials[0], "system_id": str(system_id)}
            ac_coupled = self.detect_ac_coupled(system_id)
            inverters.append(
                inverter_record(
                    "sigenergy:{}".format(serials[0]) if serials else "sigenergy:system:{}".format(system_id),
                    connection="cloud",
                    inverter_type="SIGCLOUD",
                    composition="direct",
                    serials=serials if len(serials) > 1 else None,
                    functions=["battery"] if ac_coupled is True else ["solar", "battery"],
                    capabilities=dict(SIGENERGY_CAPABILITIES),
                    flags=["third_party_gen"],
                    extra_entities=self._discovery_extra_entities(system_id),
                    hardware_ids=hardware_ids,
                    account_ids={"system": self._system_slug(system_id)},
                    info={"vendor": "Sigenergy"},
                    ratings=self._discovery_ratings(system_id),
                    entities=self._discovery_entities(system_id),
                    hybrid=None if ac_coupled is None else not ac_coupled,
                )
            )
        chargers = [charger_record(device_id, connection="cloud", entities={"car_charging_energy": {"entity_id": entity_id, "access": "r", "domain": "sensor", "unit": "kWh"}}) for device_id, entity_id in self._ev_chargers()]
        return {"automatic": self.automatic, "automatic_chargers": False, "inverters": inverters, "chargers": chargers}

    async def automatic_config(self):
        """Hand the Sigenergy systems to the discovery coordinator, which configures them from build_discovery()'s records.

        Sigenergy writes no inverter binding itself: it opts in keeping the user's apps.yaml export_limit and
        battery_min_soc (SIGENERGY_KEEP_USER_SETTINGS), as the previous configuration bound them with overwrite=False, and
        the coordinator binds what each record names - the third-party PV lifetime through its extra_entities. Inverter
        slots configured by hand in apps.yaml keep their place, except one whose entities name a system's slug as a whole word
        (match_account_ids: the record's account id is that slug), which is the old automatic configuration saved into apps.yaml
        and is taken over rather than counted twice.

        Once opted in it opts in the EV chargers too and logs any system still undecided between
        hybrid and AC coupled.

        Returns True once opted in, so run() stops asking; False with automatic off or no system yet (run() has already
        returned False then), or when there is no coordinator (logged once). Never raises.
        """
        if not self.automatic or not self.systems:
            return False
        if not self.allow_automatic_config(keep_user_settings=SIGENERGY_KEEP_USER_SETTINGS, match_account_ids=True):
            if not self.automatic_unavailable_warned:
                self.automatic_unavailable_warned = True
                self.log("Warn: SigenergyAPI: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured")
                self.log("Warn: SigenergyAPI: automatic configuration needs the discovery coordinator, which is not available - no charger is configured")
            return False
        self.log("SigenergyAPI: discovery configures {} system(s) from this component's report".format(len(self.systems)))
        # The coordinator configures args when it has this component's report; file it now rather than at the next cycle
        self.refresh_discovery()
        # The user's own car_charging_energy is kept while no other integration's charger replaces it. Kept by the value it
        # resolved to, as templates/sigenergy_cloud.yaml sets a pattern for other makes of charger: one that matches nothing
        # would otherwise leave the Sigen charger's energy, which load_today includes, in the load history
        self.allow_automatic_charger_config(keep_resolved_user_settings=("car_charging_energy",))
        await self.log_undecided_hybrid()
        return True

    def _legacy_bindings(self):
        """The previous automatic configuration as {setting: value}: what automatic_config() bound, one entry per system in self.systems order.

        Pure: it writes nothing. {} with no system. pv_today is every system's native PV lifetime followed by every
        system's third-party one, as before. SIGENERGY_KEEP_USER_SETTINGS, inverter_limit_charge and
        inverter_limit_discharge were bound with overwrite=False, the rest with set_arg. car_charging_energy is not here:
        it comes from the charger records (_ev_chargers()).
        """
        system_ids = list(self.systems.keys())
        if not system_ids:
            return {}
        slugs = [self._system_slug(sid) for sid in system_ids]
        bindings = {"num_inverters": len(system_ids), "inverter_type": ["SIGCLOUD" for _ in system_ids]}
        sensors = {
            "soc_kw": "battery_soc",
            "soc_max": "battery_capacity",
            "battery_power": "battery_power",
            "battery_rate_max": "battery_rate_max",
            # The modules are rated separately to charge and discharge, and discharge can be the higher, so battery_rate_max
            # is the larger and each direction's rating goes to inverter_limit_charge/_discharge
            "inverter_limit_charge": "battery_charge_rate_max",
            "inverter_limit_discharge": "battery_discharge_rate_max",
            "inverter_limit": "inverter_limit",
            # The sensor reads 99999 until the plant has reported its limit
            "export_limit": "export_limit",
            # The plan's floor is the plant's backup cut-off, its hard low limit, rather than Predbat's 4% default
            "battery_min_soc": "battery_reserve_min",
            "pv_power": "pv_power",
            "grid_power": "grid_power",
            "load_power": "load_power",
        }
        for setting, leaf in sensors.items():
            bindings[setting] = ["sensor.{}_sigenergy_{}_{}".format(self.prefix, slug, leaf) for slug in slugs]
        # pv_today accepts a flat list of entities that get summed: the native PV lifetime and the third-party inverter's
        bindings["pv_today"] = ["sensor.{}_sigenergy_{}_pv_lifetime".format(self.prefix, s) for s in slugs] + ["sensor.{}_sigenergy_{}_third_party_pv_lifetime".format(self.prefix, s) for s in slugs]
        for setting, leaf in (("load_today", "load_lifetime"), ("import_today", "grid_import_lifetime"), ("export_today", "grid_export_lifetime"), ("inverter_time", "time")):
            bindings[setting] = ["sensor.{}_sigenergy_{}_{}".format(self.prefix, slug, leaf) for slug in slugs]
        controls = {
            "charge_start_time": "select.{}_sigenergy_{}_charge_start_time",
            "charge_end_time": "select.{}_sigenergy_{}_charge_end_time",
            "charge_limit": "number.{}_sigenergy_{}_charge_target_soc",
            "scheduled_charge_enable": "switch.{}_sigenergy_{}_charge_enable",
            "charge_rate": "number.{}_sigenergy_{}_charge_rate",
            "discharge_start_time": "select.{}_sigenergy_{}_export_start_time",
            "discharge_end_time": "select.{}_sigenergy_{}_export_end_time",
            "discharge_target_soc": "number.{}_sigenergy_{}_export_target_soc",
            "scheduled_discharge_enable": "switch.{}_sigenergy_{}_export_enable",
            "discharge_rate": "number.{}_sigenergy_{}_export_rate",
            "reserve": "number.{}_sigenergy_{}_reserve",
        }
        for setting, pattern in controls.items():
            bindings[setting] = [pattern.format(self.prefix, slug) for slug in slugs]
        return bindings

    def check_automatic_config(self, slots):
        """Compare _legacy_bindings() with live args for the slots discovery gave the systems; log and return one line per difference.

        Called by the coordinator after a configure pass that wrote one of this component's slots. Legacy entry i is the
        i-th system, found in discovery_slot_map() by its record's device_id (slots, the coordinator's per-record list, is
        accepted for the interface and not needed). A system with no slot that is not on standby is one Warn line.
        Per-system settings are compared at that slot; num_inverters not at all, as hand-configured slots now keep their
        place. A summed setting is compared by content, so pv_today's native and third-party lifetimes may come in any
        order. Where apps.yaml gives a slot a value for a setting whose user value wins (SIGENERGY_KEEP_USER_SETTINGS and
        the reported tuning) it is one Info line, not compared. A slot configured by hand as a Sigenergy inverter is a Warn
        (_check_manual_sigenergy_slots()). With no Warn it logs once that the two match.

        Threading contract, as Solis's: synchronous, no I/O, takes no lock of its own, never calls refresh_discovery()
        or allow_automatic_config(), changes no configuration and no health, and never raises - a failure is one Info
        line and gives []. Each distinct line is logged once per process.
        """
        try:
            return self._check_automatic_config()
        except Exception as e:
            self._log_check_once("Info: SigenergyAPI: could not compare the discovery configuration with the previous automatic configuration: {}".format(e))
            return []

    def _log_check_once(self, line):
        """Log one check_automatic_config() line the first time it is seen in this process."""
        if line not in self.automatic_check_logged:
            self.automatic_check_logged = self.automatic_check_logged | {line}
            self.log(line)

    def _warn_check(self, warnings, line):
        """Keep and log (once) one check_automatic_config() Warn line."""
        warnings.append(line)
        self._log_check_once(line)

    def _check_manual_sigenergy_slots(self, warnings, discovered, args):
        """Warn about each slot configured by hand as a Sigenergy inverter beside the systems discovery configures.

        Discovery takes over a hand-written slot whose entities name a serial of the record or the system's slug as a whole
        word (bindings._matches(): the slug is the record's account id), so one naming Sigenergy Cloud's own
        predbat_sigenergy_<system>_* entities is taken over and not warned about here. A slot still here names neither: the
        Modbus template (templates/sigenergy_sigenstor.yaml, inverter_type SIG) names its own integration's entities. Such a
        slot may be the same system, counted twice and driven twice until it is removed from apps.yaml. Keep this warning
        when the rest of the checker is retired.
        """
        types = args.get("inverter_type")
        for slot, inverter_type in enumerate(types if isinstance(types, (list, tuple)) else [types]):
            if slot not in discovered and isinstance(inverter_type, str) and inverter_type.strip().lower() in SIGENERGY_INVERTER_TYPES:
                self._warn_check(
                    warnings,
                    "Warn: SigenergyAPI: inverter slot {} is configured by hand as {} beside the Sigenergy system(s) discovery configures - if it is the same system, remove that slot from apps.yaml, or it is counted and driven twice".format(
                        slot, inverter_type
                    ),
                )

    def _user_value(self, setting, slot):
        """The apps.yaml value the coordinator keeps for setting at slot, or None.

        A single value is the user's for every slot for a kept setting, but system 0's only for reported tuning
        (bindings.WRITTEN_TUNING), as the coordinator decides it.
        """
        value = self.apps_yaml_value(setting)
        if value is not None and not isinstance(value, (list, tuple)):
            return value if setting not in WRITTEN_TUNING or slot == 0 else None
        return slot_value(value, slot)

    def _check_automatic_config(self):
        """The body of check_automatic_config(), which catches anything it raises."""
        legacy = self._legacy_bindings()
        report = self.build_discovery() if legacy else None
        if not report or not report.get("inverters"):
            return []
        slot_of = self.discovery_slot_map()
        standby = {entry.get("device_id") for entry in self.discovery_standby()}
        args = self.base.args
        warnings = []
        slots = {}
        for index, record in enumerate(report["inverters"]):
            device_id = record["device_id"]
            if device_id in slot_of:
                slots[index] = slot_of[device_id]
            elif device_id not in standby:
                self._warn_check(warnings, "Warn: SigenergyAPI: discovery gave system {} no slot, the previous automatic configuration would configure it".format(device_id))
        if slots:
            self._check_manual_sigenergy_slots(warnings, set(slot_of.values()), args)

        user_wins = set(SIGENERGY_KEEP_USER_SETTINGS) | set(WRITTEN_TUNING)
        for setting, value in legacy.items():
            if setting == "num_inverters":
                continue
            live = args.get(setting)
            if setting in SUMMED_SETTINGS:
                live_list = list(live) if isinstance(live, (list, tuple)) else ([] if live is None else [live])
                counted = [entry for entry in value if isinstance(entry, str)]
                missing = [entry for entry in counted if entry not in live_list]
                if missing:
                    self._warn_check(warnings, "Warn: SigenergyAPI: discovery set {} to {}, the previous automatic configuration would also count {}".format(setting, live_list, missing))
                for entry in sorted({entry for entry in counted if live_list.count(entry) > 1}):
                    self._warn_check(warnings, "Warn: SigenergyAPI: discovery lists {} {} times in {} - counted twice".format(entry, live_list.count(entry), setting))
                continue
            single = self.apps_yaml_value(setting)
            for index, slot in sorted(slots.items()):
                expected = slot_value(value, index)
                actual = slot_value(live, slot)
                if setting in ("inverter_limit_charge", "inverter_limit_discharge") and single is not None and not isinstance(single, (list, tuple)):
                    # Reported tuning bound with overwrite=False: the previous configuration kept a single apps.yaml value whole,
                    # for every system, where the coordinator gives it to system 0 only (a kept setting's single value is every slot's)
                    expected = single
                if setting in user_wins:
                    user = self._user_value(setting, slot)
                    if user is not None:
                        self._log_check_once("Info: SigenergyAPI: {}[{}] keeps your apps.yaml value {}, as the previous automatic configuration did".format(setting, slot, user))
                        continue
                if actual != expected:
                    self._warn_check(warnings, "Warn: SigenergyAPI: discovery set {}[{}] to {}, the previous automatic configuration would set {}".format(setting, slot, actual, expected))

        if not warnings:
            self._log_check_once("SigenergyAPI: discovery configuration matches the previous automatic configuration")
        return warnings

    def _ev_chargers(self):
        """(device_id, lifetime energy sensor) of each EV charger that has recorded energy, a system's AC charger before its DC one.

        load_lifetime holds both chargers (SIGENERGY_LOAD_NODES), so each is subtracted once. Only a total above 0 counts:
        whether the API omits a charger node on a system with no such charger or returns it at 0 is not established, and a
        permanently-zero sensor would read as a charger that is never used, which stops the car_charging_threshold heuristic
        covering any charger Predbat cannot read. A fitted charger that has never charged has nothing to subtract yet; it is
        reported once its first charge reaches the totals, and its recorder history then covers that charge too. The totals
        only grow, so a charger once handed to the coordinator stays while its system does: a restart with no totals yet must
        not take it away.
        """
        chargers = []
        for sid in self.systems:
            slug = self._system_slug(sid)
            totals = self.history_totals.get(sid, {})
            for node_id, kind, leaf in SIGENERGY_EV_CHARGERS:
                device_id = "sigenergy:{}:{}".format(kind, slug)
                if _safe_float(totals.get(node_id, 0)) > 0 or self.discovery_charger_car(device_id) is not None:
                    chargers.append((device_id, "sensor.{}_sigenergy_{}_{}".format(self.prefix, slug, leaf)))
        return chargers

    def _log_ev_chargers(self):
        """Log whether car_charging_energy lists the EV chargers, when that changes. run() calls this each cycle, after the report is filed.

        Not before the first car plan is out: during start up the next charger integration to join can still replace a
        value the user wrote. Nor while the coordinator's car pass is failing, which it says itself: the list is not yet what it will be.
        """
        if not self.automatic_config_done or self.base.car_plan_published is None or self.discovery_car_pass_failed():
            return
        entities = [entity_id for _, entity_id in self._ev_chargers()]
        live = self.get_arg("car_charging_energy", None, indirect=False)
        listed = live if isinstance(live, list) else [live]
        missing = [entity_id for entity_id in entities if entity_id not in listed]
        line = None
        if not entities:
            if not any(listed):
                line = "SigenergyAPI: no EV charger energy in the lifetime history yet, so car_charging_energy is left unset"
        elif not missing:
            line = "SigenergyAPI: {} EV charger(s) found, car_charging_energy mapped to their lifetime energy. It only affects the plan once car_charging_hold is enabled.".format(len(entities))
        elif self.apps_yaml_value("car_charging_energy") is not None:
            line = "SigenergyAPI: {} EV charger(s) found, but car_charging_energy is set in apps.yaml so it is kept. load_today includes these chargers, so add {} to your car_charging_energy list or their charging stays in the load history.".format(
                len(entities), ", ".join(missing)
            )
        # Otherwise something else has written over the list since
        if line and line != self.ev_chargers_logged:
            self.ev_chargers_logged = line
            self.log(line)

    # -----------------------------------------------------------------------
    # Controls
    # -----------------------------------------------------------------------

    def _control_info(self, system_id, direction, field):
        """Return metadata for a single control entity.

        Args:
            system_id: System ID string.
            direction: 'charge', 'export', or None (for global fields like reserve).
            field: Field name string.

        Returns:
            Tuple (item_name, ha_name, friendly_name, field_type, field_units,
                   default, min_value, max_value).
        """
        slug = self._system_slug(system_id)
        system_name = self.systems.get(system_id, {}).get("systemName", system_id)
        field_type = "select"
        field_units = None
        default = None
        min_value = None
        max_value = None

        if direction is None:
            item_name = "sigenergy_{}_{}".format(slug, field)
            friendly_name = "Sigenergy {} {}".format(system_name, field.replace("_", " ").capitalize())
        else:
            item_name = "sigenergy_{}_{}_{}".format(slug, direction, field)
            friendly_name = "Sigenergy {} {} {}".format(system_name, direction.capitalize(), field.replace("_", " ").capitalize())

        if "_time" in field:
            default = "00:00:00"
            field_type = "select"
            field_units = "time"
        elif field == "enable":
            default = False
            field_type = "switch"
        elif field == "target_soc":
            field_type = "number"
            field_units = "%"
            min_value = 0
            max_value = 100
            default = 100 if direction == "charge" else 0
        elif field == "rate":
            battery_max_w = round(self._get_battery_max_power_kw(system_id, "discharge" if direction == "export" else "charge") * 1000)
            min_value = 0
            max_value = battery_max_w if battery_max_w > 0 else 10000
            default = max_value
            field_type = "number"
            field_units = "W"
        elif field == "reserve":
            min_value = 0
            max_value = 100
            default = 10
            field_type = "number"
            field_units = "%"
        elif field == "offboard":
            default = False
            field_type = "switch"

        ha_name = "{}.{}_{}".format(field_type, self.prefix, item_name)
        return item_name, ha_name, friendly_name, field_type, field_units, default, min_value, max_value

    async def fetch_controls(self, system_id):
        """Read current control state from Home Assistant entities.

        Args:
            system_id: System ID string.
        """
        if system_id not in self.controls:
            self.controls[system_id] = {}

        for direction in ("charge", "export"):
            if direction not in self.controls[system_id]:
                self.controls[system_id][direction] = {}
            for field in ("start_time", "end_time", "enable", "target_soc", "rate"):
                item_name, ha_name, friendly_name, field_type, field_units, default, min_value, max_value = self._control_info(system_id, direction, field)
                state = self.get_state_wrapper(ha_name, default=default)
                if field_type == "number":
                    state = _safe_int(state, default=default if default is not None else 0)
                    if min_value is not None:
                        state = max(min_value, state)
                    if max_value is not None:
                        state = min(max_value, state)
                elif field_type == "switch":
                    if isinstance(state, str):
                        state = state.lower() == "on"
                self.controls[system_id][direction][field] = state

        # Global fields
        for field in ("reserve", "offboard"):
            item_name, ha_name, friendly_name, field_type, field_units, default, min_value, max_value = self._control_info(system_id, None, field)
            state = self.get_state_wrapper(ha_name, default=default)
            if field_type == "number":
                state = _safe_int(state, default=default if default is not None else 0)
                if min_value is not None:
                    state = max(min_value, state)
                if max_value is not None:
                    state = min(max_value, state)
            elif field_type == "switch":
                if isinstance(state, str):
                    state = state.lower() == "on"
            if field == "reserve" and "discharge" in self.device_cutoffs.get(system_id, {}):
                # The reserve is read-only (SIGCLOUD has no reserve control), so the plant's discharge cut-off wins
                # over the entity - on startup the change snapshot arrives before this runs, and the entity would
                # otherwise put it back to the 10% default
                state = _safe_int(self.device_cutoffs[system_id]["discharge"], default=default)
            self.controls[system_id][field] = state

    def _controls_bound(self, system_id):
        """Whether Predbat's inverter control args point at this system's control entities.

        The plan only reaches the component through its own control entities: Predbat writes a
        window to switch.predbat_sigenergy_<slug>_export_enable and friends, and the component
        turns what it receives into a command. With automatic on the discovery coordinator binds
        them from each record, so they are bound by construction. With automatic off they are bound only if apps.yaml
        names them; when it doesn't, the plan's writes land elsewhere, the controls sit at their
        defaults, and apply_controls() would send self-consumption every minute, overriding
        whatever else is driving the plant (GH#4894).

        Args:
            system_id: System ID string.

        Returns:
            True if at least one control arg names one of this system's control entities.
        """
        if self.automatic:
            return True
        own_entities = set()
        for direction in ("charge", "export"):
            for field in ("start_time", "end_time", "enable", "target_soc", "rate"):
                own_entities.add(self._control_info(system_id, direction, field)[1])
        # The reserve is left out: it is read-only on Sigenergy, and inverter.py replaces a SIGCLOUD reserve arg
        # with its own dummy (has_reserve_soc False), so naming it neither carries the plan nor survives startup
        for arg in SIGENERGY_CONTROL_ARGS:
            value = self.get_arg(arg, None, indirect=False)
            values = value if isinstance(value, list) else [value]
            if any(isinstance(item, str) and item in own_entities for item in values):
                return True
        return False

    async def publish_controls(self, system_id=None):
        """Publish control entity states to the HA dashboard.

        Args:
            system_id: Specific system ID to publish, or None for all systems.
        """
        target_systems = [system_id] if system_id else list(self.controls.keys())

        for sid in target_systems:
            if sid not in self.controls:
                continue

            for direction in ("charge", "export"):
                for field in ("start_time", "end_time", "enable", "target_soc", "rate"):
                    item_name, ha_name, friendly_name, field_type, field_units, default, min_value, max_value = self._control_info(sid, direction, field)
                    value = self.controls[sid].get(direction, {}).get(field, default)
                    attributes = {"friendly_name": friendly_name}
                    if field_units:
                        attributes["unit_of_measurement"] = field_units
                    if min_value is not None:
                        attributes["min"] = min_value
                    if max_value is not None:
                        attributes["max"] = max_value
                        attributes["step"] = 1
                    if "_time" in field:
                        attributes["options"] = SIGENERGY_OPTIONS_TIME
                    if field_type == "switch":
                        value = "on" if value else "off"
                    self.dashboard_item(ha_name, state=value, attributes=attributes, app="sigenergy")

            for field in ("reserve", "offboard"):
                item_name, ha_name, friendly_name, field_type, field_units, default, min_value, max_value = self._control_info(sid, None, field)
                value = self.controls[sid].get(field, default)
                attributes = {"friendly_name": friendly_name}
                if field_type == "switch":
                    value = "on" if value else "off"
                else:
                    if field_units:
                        attributes["unit_of_measurement"] = field_units
                    if min_value is not None:
                        attributes["min"] = min_value
                        attributes["max"] = max_value
                        attributes["step"] = 1
                self.dashboard_item(ha_name, state=value, attributes=attributes, app="sigenergy")

    def _apply_service_to_toggle(self, current, service):
        """Map a switch service call to a boolean."""
        if service == "turn_on":
            return True
        if service == "turn_off":
            return False
        if service == "toggle":
            return not current
        return current

    @writes
    async def _update_control(self, entity_id, value, direction, field, system_id):
        """Apply a single control update and re-publish."""
        if system_id not in self.controls:
            self.log("Warn: SigenergyAPI: No controls for system {}".format(system_id))
            return

        item_name, ha_name, friendly_name, field_type, field_units, default, min_value, max_value = self._control_info(system_id, direction, field)

        if field == "enable":
            current = self.controls[system_id].get(direction, {}).get(field, False)
            value = self._apply_service_to_toggle(current, value)
        elif field == "offboard":
            current = self.controls[system_id].get(field, False)
            value = self._apply_service_to_toggle(current, value)
        elif "_time" in field:
            if value not in SIGENERGY_OPTIONS_TIME:
                self.log("Warn: SigenergyAPI: Invalid time value {} for {}".format(value, entity_id))
                return
        elif field in ("target_soc", "rate"):
            value = _safe_int(value, default=default if default is not None else 0)
            if min_value is not None:
                value = max(min_value, value)
            if max_value is not None:
                value = min(max_value, value)

        if direction:
            if direction not in self.controls[system_id]:
                self.controls[system_id][direction] = {}
            self.controls[system_id][direction][field] = value
        else:
            self.controls[system_id][field] = value

        self.log("SigenergyAPI: Control update system={} direction={} field={} value={}".format(system_id, direction, field, value))
        await self.publish_controls(system_id)

        if field == "offboard":
            if value is True:
                self.log("SigenergyAPI: Offboard toggle turned on for {}".format(system_id))
                if not await self._offboard_system_if_needed(system_id):
                    self.log("SigenergyAPI: Offboard of {} incomplete — the periodic check will retry".format(system_id))
            else:
                # Re-onboarding — let a future offboard run both steps again.
                self._offboard_vpp_exit_done.discard(system_id)
                self._offboard_done.discard(system_id)
                self.onboard_status[str(system_id)] = "not_onboarded"
                await self._save_cache("onboard_status", self.onboard_status)
                self._publish_onboard_status()

    def _parse_entity_system(self, entity_id):
        """Extract (system_id, direction, field) from a control entity ID.

        Entity ID format:
          {domain}.{prefix}_sigenergy_{slug}_{direction}_{field}
          {domain}.{prefix}_sigenergy_{slug}_{field}   (for global controls)
        """
        # Remove domain prefix
        name = entity_id.split(".", 1)[-1]
        # Remove predbat prefix
        if name.startswith(self.prefix + "_"):
            name = name[len(self.prefix) + 1:]
        # Must start with 'sigenergy_'
        if not name.startswith("sigenergy_"):
            return None, None, None
        name = name[len("sigenergy_"):]

        # Match slug to known systems
        for sid in self.controls:
            slug = self._system_slug(sid)
            if name.startswith(slug + "_"):
                rest = name[len(slug) + 1:]
                # Try direction-field split
                for direction in ("charge", "export"):
                    if rest.startswith(direction + "_"):
                        field = rest[len(direction) + 1:]
                        return sid, direction, field
                # Global field
                return sid, None, rest

        return None, None, None

    @writes
    async def select_event(self, entity_id, value):
        """Handle a HA select change event."""
        system_id, direction, field = self._parse_entity_system(entity_id)
        if system_id:
            await self._update_control(entity_id, value, direction, field, system_id)

    @writes
    async def number_event(self, entity_id, value):
        """Handle a HA number change event."""
        system_id, direction, field = self._parse_entity_system(entity_id)
        if system_id:
            await self._update_control(entity_id, value, direction, field, system_id)

    @writes
    async def switch_event(self, entity_id, service):
        """Handle a HA switch service call event."""
        system_id, direction, field = self._parse_entity_system(entity_id)
        if system_id:
            await self._update_control(entity_id, service, direction, field, system_id)

    # -----------------------------------------------------------------------
    # Control application
    # -----------------------------------------------------------------------

    @staticmethod
    def _hold_command():
        """The battery command that holds the SoC flat: neither charging nor discharging.

        A charge command at 0kW. In charge mode the plant does not discharge the battery, and
        the 0kW limit stops it charging, so the house is supplied from solar and the grid.

        Self-consumption with chargingPower 0 does not do this, although the API describes
        chargingPower as "max energy storage charging/discharging power". Measured on a live
        plant at night, with house load 0.5-2.7kW and no solar, the battery supplied the whole
        house load with grid import at about 0 throughout. The planned freeze charge then
        drained the battery a little, Predbat charged it back to the target, and the two
        alternated every 5-15 minutes. The same plant held flat under this charge command,
        importing the house load. A charge command with maxPurchasePower 0 does not hold
        either: with no solar, the plant met the house load from the battery to keep the
        import at zero.

        Whether surplus solar still charges the battery under this command has not been measured
        yet; the 0kW limit probably blocks it, so surplus is exported for the length of a hold.

        Returns:
            (active_mode, charging_power_kw, charge_priority_type).
        """
        return SIGENERGY_ACTIVE_MODE_CHARGE, 0, "PV"

    @writes
    async def apply_controls(self, system_id):
        """Compute and apply the charge/discharge/eco command for a system.

        Inspects the current control state (charge/export window, target SOC,
        power rate) and the latest battery SOC to decide which command to send.
        Uses a hash to skip redundant API calls within 15 minutes.

        Args:
            system_id: System ID string.

        Returns:
            True on success, False on failure.
        """
        if system_id not in self.controls:
            self.log("Warn: SigenergyAPI: No controls for system {}".format(system_id))
            return False

        flow = self.energy_flow.get(system_id, {})
        battery_soc_pct = _safe_float(flow.get("batterySoc", 50))

        now = datetime.now(self.local_tz)

        charge_enable = self.controls[system_id].get("charge", {}).get("enable", False)
        charge_start_str = self.controls[system_id].get("charge", {}).get("start_time", "00:00:00")
        charge_end_str = self.controls[system_id].get("charge", {}).get("end_time", "00:00:00")
        charge_target_soc = _safe_int(self.controls[system_id].get("charge", {}).get("target_soc", 100), 100)
        charge_max_w = round(self._get_battery_max_power_kw(system_id, "charge") * 1000)
        export_max_w = round(self._get_battery_max_power_kw(system_id, "discharge") * 1000)
        charge_rate_w = _safe_int(self.controls[system_id].get("charge", {}).get("rate", charge_max_w), charge_max_w)
        export_enable = self.controls[system_id].get("export", {}).get("enable", False)
        export_start_str = self.controls[system_id].get("export", {}).get("start_time", "00:00:00")
        export_end_str = self.controls[system_id].get("export", {}).get("end_time", "00:00:00")
        export_target_soc = _safe_int(self.controls[system_id].get("export", {}).get("target_soc", 0), 0)
        export_rate_w = _safe_int(self.controls[system_id].get("export", {}).get("rate", export_max_w), export_max_w)
        reserve_soc = _safe_int(self.controls[system_id].get("reserve", 10), 10)
        charge_power_kw = None
        charge_priority_type=None
        discharge_priority_type=None

        def parse_window(start_str, end_str):
            """Return (start_dt, end_dt) adjusted for midnight-spanning windows."""
            start_dt = now.replace(hour=int(start_str.split(":")[0]), minute=int(start_str.split(":")[1]), second=0, microsecond=0)
            end_dt = now.replace(hour=int(end_str.split(":")[0]), minute=int(end_str.split(":")[1]), second=0, microsecond=0)
            if end_dt <= start_dt:
                if now <= end_dt:
                    start_dt -= timedelta(days=1)
                else:
                    end_dt += timedelta(days=1)
            return start_dt, end_dt

        charge_window = False
        export_window = False
        charge_start_dt = charge_end_dt = None
        export_start_dt = export_end_dt = None

        if charge_enable:
            charge_start_dt, charge_end_dt = parse_window(charge_start_str, charge_end_str)
            if charge_start_dt <= now <= charge_end_dt:
                charge_window = True

        if export_enable:
            export_start_dt, export_end_dt = parse_window(export_start_str, export_end_str)
            if export_start_dt <= now <= export_end_dt:
                export_window = True

        # Determine desired mode (export takes priority)
        # Durations round up: the device times the window's end from startTime (now), so rounding
        # down would stop it short by the seconds the run lands past the minute. Our next run past
        # the end reverts the mode, which bounds any overrun of the rounded-up command.
        if export_window and export_start_dt and export_end_dt:
            duration_min = max(1, math.ceil((export_end_dt - now).total_seconds() / 60))
            # The plant stops discharging at its backup cut-off as well as the discharge cut-off (the reserve)
            backup_soc = _safe_int(self.device_cutoffs.get(system_id, {}).get("backup", 0), 0)
            effective_target = max(export_target_soc, reserve_soc, backup_soc)
            if effective_target >= battery_soc_pct:
                # Already at or below target — freeze (idle)
                new_mode = "freeze_export"
                active_mode = SIGENERGY_ACTIVE_MODE_SELF_GRID
            else:
                new_mode = "export"
                active_mode = SIGENERGY_ACTIVE_MODE_DISCHARGE
                discharge_priority_type = "PV"
                charge_power_kw = export_rate_w / 1000.0
        elif charge_window and charge_start_dt and charge_end_dt:
            duration_min = max(1, math.ceil((charge_end_dt - now).total_seconds() / 60))
            effective_target = max(charge_target_soc, reserve_soc)
            if effective_target <= reserve_soc or abs(effective_target - battery_soc_pct) < 1:
                # Freeze charge — stay at current SOC. See _hold_command() for why this is a
                # charge command at 0kW rather than self-consumption at 0kW.
                new_mode = "freeze_charge"
                active_mode, charge_power_kw, charge_priority_type = self._hold_command()
            elif effective_target < battery_soc_pct:
                # Target below current — go to eco
                new_mode = "eco"
                active_mode = SIGENERGY_ACTIVE_MODE_SELF
            else:
                new_mode = "charge"
                active_mode = SIGENERGY_ACTIVE_MODE_CHARGE
                charge_power_kw = charge_rate_w / 1000.0
                charge_priority_type = "PV"
        elif charge_rate_w == 0:
            # No window is active, so the only thing left that can distinguish demand from a
            # freeze export is the rates Predbat has written. Predbat expresses Freeze Export as
            # "demand mode, but with charging disabled": execute.py turns the forced-export window
            # off (adjust_force_export(False)) and calls adjust_charge_rate(0), because SIGCLOUD
            # declares has_timed_pause False and charge_discharge_with_rate False, so that zero is
            # the only lever it has left. The freeze_export branch above is therefore never
            # reached from a planned freeze - export_enable is already False by the time we run -
            # and the command came out identical to plain demand, which routes the surplus PV a
            # freeze exists to export into the battery instead (GH#4761).
            #
            # This is the same inference fox.py, deye.py and sunsynk.py make from the same
            # entities, for the same reason - see fox.py's freeze_export_requested(). Unlike those,
            # a zero charge rate is read as a freeze here without also requiring a non-zero export
            # rate. Their guard exists because their rate entities are published at 0, so all-zero
            # is an absence of a plan rather than a plan; the Sigenergy rate controls default to
            # the battery maximum instead (_control_info), so a zero only ever arrives by Predbat
            # deliberately writing one.
            duration_min = 720
            if export_rate_w > 0:
                # Charging disabled, discharging still allowed - a plain freeze export.
                # Self-Consumption Grid is the right mode for it: surplus PV serves the load, then
                # sells to the grid rather than charging the battery, while the battery still
                # discharges to serve the house when solar is short. charge_power_kw is left None:
                # a freeze export has no power limit to express.
                new_mode = "freeze_export"
                active_mode = SIGENERGY_ACTIVE_MODE_SELF_GRID
            else:
                # Both rates zero: a freeze export with a discharge hold on top. execute.py writes
                # the export rate to 0 for a car-charging or iBoost hold (no timed pause on
                # SIGCLOUD, so the rate is again the only lever), and the freeze export leaves the
                # charge rate at 0 alongside it. Rare in practice - a car held off the battery is
                # being charged from solar or grid - but reachable, and Self-Consumption Grid
                # would be wrong for it because that mode lets the battery discharge to serve the
                # house, which is exactly what the hold forbids.
                #
                # The hold command expresses both halves at once: no charging from the PV surplus
                # and no discharging to the hold, the same command freeze_charge uses.
                new_mode = "freeze_export_hold"
                active_mode, charge_power_kw, charge_priority_type = self._hold_command()
        elif export_rate_w == 0:
            # A discharge hold on its own: "Hold for car" or an iBoost hold in demand. execute.py
            # writes the export rate to 0 for these (no timed pause on SIGCLOUD) and leaves the
            # charge rate at maximum, so plain self-consumption would ignore the hold and let the
            # battery discharge into the car. Send the hold command, the same as freeze_charge, so
            # the battery holds its SoC. That also stops surplus PV charging the battery for the
            # length of the hold, which costs far less than draining the battery into a car.
            duration_min = 720
            new_mode = "discharge_hold"
            active_mode, charge_power_kw, charge_priority_type = self._hold_command()
        else:
            duration_min = 720
            new_mode = "eco"
            active_mode = SIGENERGY_ACTIVE_MODE_SELF

        duration_min = min(duration_min, 720)
        if new_mode in ("freeze_charge", "freeze_export_hold", "discharge_hold"):
            # The hold command keeps the battery idle and the house on the grid. If Predbat stops
            # resending it (pod down, controls switched off, MQTT lost) the plant must fall back to
            # its own self-consumption soon, not stay idle for the rest of the window or 12 hours.
            duration_min = min(duration_min, SIGENERGY_HOLD_DURATION_MIN)

        self.log("SigenergyAPI: Applying mode={} charge_power_kw={}kW duration={}min charge_priority_type={} discharge_priority_type={} to system {}".format(new_mode, "{:.2f}".format(charge_power_kw) if charge_power_kw is not None else "None", duration_min, charge_priority_type, discharge_priority_type, system_id))

        # Send battery command via MQTT — de-duplication handled inside send_battery_command
        return await self.send_battery_command(system_id, active_mode, duration_min, charging_power_kw=charge_power_kw, charge_priority_type=charge_priority_type, discharge_priority_type=discharge_priority_type)

    # -----------------------------------------------------------------------
    # VPP registration management
    # -----------------------------------------------------------------------

    def _axle_has_control(self):
        """Return True while an Axle VPP event owns the inverter under the axle_control option.

        Predbat's ``axle_control`` option means "let Axle drive the battery during its
        events". Fetch.fetch_config_options() expresses that as ``set_read_only_axle``, but
        that flag is only refreshed on the 5-minute prediction loop and is still False from
        reset() when this component makes its first run — which is exactly the case that
        matters, a restart in the middle of a live event. So evaluate the same condition
        live here instead of reading the cached flag: the component runs every minute, so
        an event start or end is picked up promptly and correctly across a restart.

        Fails safe: with no ``axle_control`` and no Axle session entity this returns False,
        leaving Predbat as the owner exactly as before.

        Returns:
            True if an Axle event currently owns the inverter, False otherwise.
        """
        if not self.get_arg("axle_control", False):
            return False
        return fetch_axle_active(self)

    @writes
    async def _exit_vpp_for_offboard(self, system_id):
        """Leave VPP mode so the owner's app regains control of an offboarded system.

        Sigenergy's offboard endpoint is not documented to drop the system out of VPP,
        so we do it explicitly rather than relying on it as a side-effect. Getting this
        wrong strands the owner in the worst possible state: still in VPP, so their
        mySigen app cannot control the battery, but with Predbat no longer driving it
        either.

        Only an owner-controlled mode observed in current_mode is latched. A successful MQTT publish only
        confirms that the command was accepted by the broker; it does not confirm that
        the inverter has changed mode. Offboarding must wait for MQTT/REST telemetry to
        report MSC or another owner-controlled mode, otherwise the REST offboard can race
        the mode command and revoke our authorisation while the owner's app is still blocked.

        Args:
            system_id: Sigenergy system unique identifier.

        Returns:
            True if telemetry confirms the owner's app has control, False while the
            switch is unknown, failed, or still waiting for confirmation.
        """
        current_mode = self.current_mode.get(system_id)
        if current_mode == SIGENERGY_MODE_VPP or current_mode in SIGENERGY_THIRD_PARTY_MODES:
            # Live telemetry always wins over a stale latch: the system may have been
            # moved back under platform control while an earlier offboard attempt was
            # failing. NBI also blocks the owner's app, so an explicit offboard takes
            # priority over the Axle stand-down and exits that mode too.
            self._offboard_vpp_exit_done.discard(system_id)
            self.log("SigenergyAPI: Offboarding system {} — switching {} to MSC so the owner's app regains control".format(system_id, SIGENERGY_MODE_NAMES.get(current_mode, "platform control")))
            if not await self.set_operating_mode(system_id, SIGENERGY_MODE_MSC):
                self.log("Warn: SigenergyAPI: Could not return {} to owner control — deferring offboard rather than locking the owner out".format(system_id))
            else:
                self.log("SigenergyAPI: Owner control requested for {} — waiting for operating-mode confirmation before offboarding".format(system_id))
            return False
        if current_mode not in (SIGENERGY_MODE_MSC, SIGENERGY_MODE_FFG):
            self.log("Warn: SigenergyAPI: Operating mode unknown for {} — deferring offboard until owner control can be confirmed".format(system_id))
            return False
        if system_id not in self._offboard_vpp_exit_done:
            self._offboard_vpp_exit_done.add(system_id)
        return True

    @writes
    async def _offboard_system_if_needed(self, system_id):
        """Take a system out of VPP and then off the platform, in that order.

        Ordering matters: once offboarded we may no longer be authorised to set the
        operating mode, so the VPP exit has to land first. Both steps are latched only
        on success, so a transient failure of either is retried by the next poll
        instead of being silently abandoned half-done.

        Args:
            system_id: Sigenergy system unique identifier.

        Returns:
            True once the system has been offboarded, False while steps remain.
        """
        if system_id in self._offboard_done:
            return True
        if not await self._exit_vpp_for_offboard(system_id):
            return False
        self.log("SigenergyAPI: Offboarding system {}".format(system_id))
        result = await self.offboard_systems(system_id)
        result_items = result if isinstance(result, list) else [result]
        item_failed = any(isinstance(item, dict) and item.get("result") is False for item in result_items)
        if result is None or item_failed:
            self.log("Warn: SigenergyAPI: Offboard failed for {} — will retry on the next poll".format(system_id))
            return False
        self._offboard_done.add(system_id)
        self.onboard_status[str(system_id)] = "offboarded"
        await self._save_cache("onboard_status", self.onboard_status)
        self._publish_onboard_status()
        return True

    @writes
    async def _manage_vpp_registration(self, system_id, is_readonly, is_offboard=False):
        """Align the operating mode with the read-only and offboard switch settings.

        Assumes the system is already visible in self.systems (i.e. onboarded).
        Onboarding of missing systems is handled separately by the missing_ids
        block in run().

        Cases (offboard takes priority over readonly):
          offboard=True  + VPP/NBI active → switch to MSC so the user's app regains control
          offboard=True  + owner mode     → offboard the system
          readonly=True  + VPP active   → switch to MSC so the user's app regains control
          readonly=True  + VPP inactive → nothing to do
          readonly=False + VPP active   → nothing to do (ready for controls)
          readonly=False + VPP inactive → switch to VPP mode to enable controls

        An explicit offboard takes priority over an active Axle event so it can return the
        system from NBI to the owner's app before removing authorisation. For every other
        case an active Axle event under the ``axle_control`` option makes Predbat stand down
        and leave the operating mode untouched.

        Otherwise Predbat is the owner. A Sigenergy accepts one controller at a time and
        VPP mode and NBI are mutually exclusive, so finding the system in NBI means
        reclaiming it — which overrides whatever the other controller had scheduled.
        Predbat ingests Axle sessions as its own export windows (see load_axle_slot), so
        the event still runs; it runs under Predbat's plan rather than Axle's dispatch.

        Args:
            system_id: Sigenergy system unique identifier.
            is_readonly: Current state of the Predbat read-only switch.
            is_offboard: Current state of the per-system offboard toggle switch.

        Returns:
            True if the system is in VPP mode and controls can proceed, False otherwise.
        """
        in_vpp = self.current_mode.get(system_id) == SIGENERGY_MODE_VPP

        if is_offboard:
            # Retries here until both steps land, so a failed mode switch or a failed
            # offboard is picked up on the next poll rather than left half-done.
            await self._offboard_system_if_needed(system_id)
            return False

        # Axle owns the inverter for the duration of its event. Leave the mode exactly as
        # it is: if Axle has already moved the system to NBI it stays there, and if the
        # event has started but Axle has not switched yet, do not pull it to MSC either —
        # that would hand control to the owner's app rather than to Axle.
        if self._axle_has_control():
            if not self._axle_standoff_logged.get(system_id):
                self.log("SigenergyAPI: Axle VPP event active — leaving system {} in {} and standing down until the event ends".format(system_id, SIGENERGY_MODE_NAMES.get(self.current_mode.get(system_id, -1), "Unknown")))
                self._axle_standoff_logged[system_id] = True
            return False
        if self._axle_standoff_logged.pop(system_id, False):
            self.log("SigenergyAPI: Axle VPP event ended — resuming control of system {}".format(system_id))

        if is_readonly and in_vpp:
            self.log("SigenergyAPI: Read-only mode active — switching system {} from VPP to MSC".format(system_id))
            await self.set_operating_mode(system_id, SIGENERGY_MODE_MSC)
            return False

        if not is_readonly and not in_vpp:
            current = self.current_mode.get(system_id, -1)
            if current in SIGENERGY_THIRD_PARTY_MODES:
                # Another controller — typically an Axle dispatch running without
                # axle_control set — has taken the inverter. Predbat is the owner here, so
                # reclaim, and say so plainly since this displaces the other schedule.
                self.last_contended_by[system_id] = SIGENERGY_MODE_NAMES.get(current, "Unknown")
                self.log(
                    "Warn: SigenergyAPI: System {} was taken by another controller ({}) — reclaiming VPP mode, which overrides that controller's schedule".format(
                        system_id, SIGENERGY_MODE_NAMES.get(current, "Unknown ({})".format(current))
                    )
                )
            else:
                self.log("SigenergyAPI: System {} is not in VPP mode ({}) — switching to VPP to enable controls".format(system_id, SIGENERGY_MODE_NAMES.get(current, "Unknown")))
            await self.set_operating_mode(system_id, SIGENERGY_MODE_VPP)
            return False  # current_mode will be updated by MQTT/REST on the next cycle

        return in_vpp

    def _publish_onboard_status(self):
        """Publish onboarding-status sensors for all expected system IDs.

        Iterates system_id_filter (or visible systems as a fallback) so that a
        system still pending approval gets a sensor state even before it appears
        in the authorised-system list.
        """
        for sid in (self.system_id_filter or set(self.systems.keys())):
            slug = self._system_slug(sid)
            self.dashboard_item(
                "sensor.{}_sigenergy_{}_onboard_status".format(self.prefix, slug),
                state=self.onboard_status.get(str(sid), "not_onboarded"),
                attributes={
                    "friendly_name": "Sigenergy {} Onboarding Status".format(sid),
                    "system_id": sid,
                    "in_vpp": self.current_mode.get(sid) == SIGENERGY_MODE_VPP,
                    # Records the last controller to displace Predbat's VPP registration.
                    # Deliberately never cleared: contention often lasts less than one
                    # publish cycle, so a marker that is reset on recovery would almost
                    # never be seen. Support needs "has this happened", not "is it
                    # happening right now" — which in_vpp already answers.
                    "last_contended_by": self.last_contended_by.get(sid),
                    "axle_has_control": self._axle_has_control(),
                },
                app="sigenergy",
            )

    # -----------------------------------------------------------------------
    # Storage cache
    # -----------------------------------------------------------------------

    def _data_age_minutes(self, key):
        """Return the age in minutes of the in-memory data for a cache key, or None if unknown."""
        timestamp = self.data_age.get(key, None)
        if timestamp is None:
            return None
        return (datetime.now(self.local_tz) - timestamp).total_seconds() / 60.0

    def _needs_refresh(self, key, max_age_minutes):
        """Return True if the data for a cache key is missing or older than max_age_minutes."""
        age = self._data_age_minutes(key)
        return age is None or age >= max_age_minutes

    async def _save_cache(self, key, data):
        """Save poll-interval system state to storage so it survives a Predbat restart.

        Mirrors the pattern used by FoxAPI._save_cache().

        Args:
            key: Cache key, one of SIGENERGY_CACHE_KEYS.
            data: JSON-serialisable data to persist.
        """
        now = datetime.now(self.local_tz)
        self.data_age[key] = now
        if self.storage:
            # Expire after a day so stale data doesn't linger in the cache forever; plant settings are kept longer
            days = SIGENERGY_SETTINGS_CACHE_EXPIRY_DAYS if key in SIGENERGY_SETTINGS_CACHE_KEYS else SIGENERGY_CACHE_EXPIRY_DAYS
            await self.storage.save("sigenergy", key, data, format="json", expiry=now + timedelta(days=days))

    async def _load_cache(self, key):
        """Load previously persisted poll-interval system state for a cache key.

        Also records the data's age (from storage) so _needs_refresh() can tell, right after a
        restart, whether the restored value is still fresh enough to skip an immediate re-fetch.

        Args:
            key: Cache key, one of SIGENERGY_CACHE_KEYS.

        Returns:
            The cached data, or None if storage is unavailable or nothing is cached.
        """
        if not self.storage:
            return None
        data = await self.storage.load("sigenergy", key)
        if data is None:
            return None
        age = await self.storage.age("sigenergy", key)
        if age is None:
            return None
        self.data_age[key] = datetime.now(self.local_tz) - timedelta(minutes=age)
        return data

    async def load_cached_data(self):
        """Restore poll-interval system state from storage on startup.

        System/device discovery (self.systems, self.devices) is always re-fetched fresh on
        startup and is not restored here. What matters most is history_totals — restoring it
        preserves the monotonic-clamp baseline in fetch_history_totals() across a restart, so a
        reboot during the API's own nightly dip window can't let a lower reading through. The
        rest (energy_flow, daily_summary, onboard_status) is restored too so entities publish
        sensible values immediately rather than "unknown"/0 while the first poll is in flight.
        grid_export is restored because nothing but an openapi/change message reports it - without
        it the export limit would read 99999 until the next one arrives.
        device_cutoffs is restored for the same reason - without it battery_min_soc would fall back to
        the 4% default after every restart and push set_reserve_min back up, and the reserve would
        read the 10% default.
        inverter_ceilings is restored because period messages carry only the fields that changed, so a
        fixed power ceiling may not arrive again - without it inverter_limit would fall back to the rating.
        """
        if not self.storage:
            return

        energy_flow = await self._load_cache("energy_flow")
        if energy_flow is not None:
            self.energy_flow = energy_flow

        daily_summary = await self._load_cache("daily_summary")
        if daily_summary is not None:
            self.daily_summary = daily_summary

        history_totals = await self._load_cache("history_totals")
        if history_totals is not None:
            self.history_totals = history_totals

        onboard_status = await self._load_cache("onboard_status")
        if onboard_status is not None:
            self.onboard_status = onboard_status

        grid_export = await self._load_cache("grid_export")
        if grid_export is not None:
            self.grid_export = grid_export

        device_cutoffs = await self._load_cache("device_cutoffs")
        if device_cutoffs is not None:
            self.device_cutoffs = device_cutoffs

        inverter_ceilings = await self._load_cache("inverter_ceilings")
        if inverter_ceilings is not None:
            self.inverter_ceilings = inverter_ceilings


        self.log("SigenergyAPI: Restored cached poll-interval state from storage")

    # -----------------------------------------------------------------------
    # Main run loop
    # -----------------------------------------------------------------------

    async def run(self, seconds, first):
        """Main component loop called every 60 seconds by ComponentBase.

        First call: discover systems and devices, publish controls, run
        automatic_config if enabled.
        Every call: refresh realtime data, publish entities, apply controls.

        Args:
            seconds: Elapsed seconds since component start.
            first: True on the first call.

        Returns:
            True on success, False on failure (triggers retry/backoff).
        """
        if first:
            self.log("SigenergyAPI: First run — discovering systems")
            # Restore poll-interval state (history_totals, energy_flow, daily_summary,
            # onboard_status) before any fetch below runs, so fetch_history_totals()'s
            # monotonic clamp has its last-known baseline from before the restart.
            await self.load_cached_data()
            if not self.system_id_filter:
                self.log("Warn: SigenergyAPI: No system_id configured — will use all authorised systems")
            token = await self.get_access_token()
            if not token:
                self.log("Warn: SigenergyAPI: Authentication failed — cannot proceed")
                return False
            await self.discover_systems()

            # Correct the status of each system its device list refused with HTTP 403 (not authorised)
            # before any early return below, so an "active" restored from the cache from before an
            # offboard cannot outlive the 403 and hide the approval prompt in the UI.
            missing_ids = set()
            for sid in self._not_onboarded:
                slug = self._system_slug(sid)
                # The switch is the source of truth: it is a control entity, so its state
                # is restored on startup like every other one. Onboarding a system the
                # owner deliberately left would cost them a fresh approval email.
                is_offboard_at_start = self.get_state_wrapper("switch.{}_sigenergy_{}_offboard".format(self.prefix, slug), default="off") == "on"
                if is_offboard_at_start:
                    self.onboard_status.setdefault(str(sid), "not_onboarded")
                    self.log("SigenergyAPI: System {} offboard toggle is on — skipping onboard attempt".format(sid))
                    continue
                self.onboard_status[str(sid)] = "not_onboarded"
                missing_ids.add(sid)

            # Each early return below persists the status as well as publishing it: a startup-backoff
            # retry reloads the cache, which would otherwise restore the value corrected here.
            if self._unconfirmed_systems:
                # A throttled or failed lookup says nothing about authorisation, so this must not
                # fall through to onboarding; returning False retries discovery on the startup backoff.
                await self._save_cache("onboard_status", self.onboard_status)
                self._publish_onboard_status()
                self.log("Warn: SigenergyAPI: Could not confirm system(s) {} yet, will retry discovery".format(sorted(self._unconfirmed_systems)))
                return False

            # Onboard each system that is not authorised and was not deliberately offboarded
            for sid in sorted(missing_ids):
                self.log("SigenergyAPI: System {} not authorised — attempting onboard".format(sid))
                result = await self.onboard_systems([sid])
                if result is not True:
                    # Publish status before exiting — run() won't reach the normal publish block.
                    await self._save_cache("onboard_status", self.onboard_status)
                    self._publish_onboard_status()
                    return False
                # Confirm it from its device list, as discovery would; if that is not readable yet
                # (the 403 may count against its five-minute allowance), retry discovery on the backoff
                if not await self.fetch_device_list(sid):
                    # An accepted onboard raises a fresh approval request to the owner, and the
                    # device list stays refused until they approve it
                    self.onboard_status[str(sid)] = "pending_approval"
                    await self._save_cache("onboard_status", self.onboard_status)
                    self._publish_onboard_status()
                    self.log("SigenergyAPI: System {} onboarded, device list not readable yet — will retry discovery".format(sid))
                    return False
                self.systems.setdefault(sid, {})


            if not self.systems:
                # An intentionally offboarded system is absent from the authorised list.
                # Publish the restored completion state before returning for retry so a
                # restart does not replace a truthful "offboarded" sensor with silence.
                self._publish_onboard_status()
                self.log("Warn: SigenergyAPI: No systems available after discovery, will retry")
                return False

            # Bootstrap current_mode via REST so VPP management can run immediately.
            # After this, MQTT period messages keep current_mode up to date each cycle.
            for sid in list(self.systems.keys()):
                await self.fetch_current_mode(sid)

        # Start (or restart) the background MQTT listener task after systems are known
        if self.systems and (self._mqtt_task is None or self._mqtt_task.done()):
            if self._mqtt_task is not None and self._mqtt_task.done():
                exc = self._mqtt_task.exception() if not self._mqtt_task.cancelled() else None
                if exc:
                    self.log("Warn: SigenergyAPI: MQTT listener task exited with error: {} — restarting".format(exc))
                else:
                    self.log("SigenergyAPI: MQTT listener task ended — restarting")
            self._mqtt_task = asyncio.ensure_future(self._mqtt_listener_loop())

        # Refresh device inventory periodically
        if first or seconds % SIGENERGY_DEVICE_POLL_INTERVAL == 0:
            for sid in list(self.systems.keys()):
                if first and sid in self.devices:
                    # discover_systems() has just fetched it, and the device list may only be
                    # read once every five minutes per system
                    continue
                await self.fetch_device_list(sid)

        # VPP registration management — runs at startup and every minute.
        #
        # This used to run on the 5 minute poll interval, so when another controller took
        # the system it could hold it for up to 5 minutes before Predbat noticed. The
        # minute cadence also means an Axle event start or end is picked up promptly, which
        # matters now that the stand-down is evaluated here rather than read from a flag
        # the prediction loop refreshes. set_operating_mode is an MQTT publish and only
        # fires when the mode is actually wrong, so this costs nothing against the REST
        # rate limit.
        #
        # Skips any system whose operating mode is not yet known (REST bootstrap
        # may have failed; MQTT will populate current_mode once it arrives).
        if first or seconds % SIGENERGY_VPP_RECLAIM_INTERVAL == 0:
            is_readonly_vpp = self.get_state_wrapper("switch.{}_set_read_only".format(self.prefix), default="off") == "on"
            for sid in list(self.systems.keys()):
                if sid not in self.current_mode:
                    self.log("SigenergyAPI: Skipping VPP registration check for {} — operating mode not yet known".format(sid))
                    continue
                slug = self._system_slug(sid)
                is_offboard = self.get_state_wrapper("switch.{}_sigenergy_{}_offboard".format(self.prefix, slug), default="off") == "on"
                await self._manage_vpp_registration(sid, is_readonly_vpp, is_offboard)
                # Derive the user-facing onboarding status for the visible system.
                # A system sitting in a third-party mode is fully onboarded — another
                # controller has simply taken it. Reporting "pending_approval" there makes
                # the SaaS UI show an amber "waiting for your approval in the Sigenergy
                # app" banner for the length of every Axle event, telling the user to go
                # and approve something that needs no approval.
                if is_offboard and sid in self._offboard_done:
                    self.onboard_status[str(sid)] = "offboarded"
                elif is_offboard:
                    # The system is still authorised while the VPP exit or offboard call
                    # is pending. It is not waiting for onboarding approval.
                    self.onboard_status[str(sid)] = "active"
                elif self.current_mode.get(sid) == SIGENERGY_MODE_VPP:
                    self.onboard_status[str(sid)] = "active"
                elif self.current_mode.get(sid) in SIGENERGY_THIRD_PARTY_MODES:
                    self.onboard_status[str(sid)] = "active"
                else:
                    self.onboard_status[str(sid)] = "pending_approval"

            # Publish on the same cadence as the check above, so a contention episode
            # shorter than a poll interval still reaches the sensor.
            self._publish_onboard_status()

        # Persist the derived status on the slower poll cadence — the check above runs
        # every minute and the cache does not need rewriting that often.
        if first or seconds % SIGENERGY_POLL_INTERVAL == 0:
            await self._save_cache("onboard_status", self.onboard_status)
            # Rewritten every poll, not just when a change message arrives, so the cache expiry runs from
            # the last poll rather than the last snapshot
            if self.grid_export:
                await self._save_cache("grid_export", self.grid_export)
            if self.device_cutoffs:
                await self._save_cache("device_cutoffs", self.device_cutoffs)
            if self.inverter_ceilings:
                await self._save_cache("inverter_ceilings", self.inverter_ceilings)

        # Fetch controls from HA on first run only
        if first:
            for sid in list(self.systems.keys()):
                await self.fetch_controls(sid)
            await self.publish_controls()

        # Realtime data refresh — skip live power/SOC fetch when MQTT is providing fresh data
        if first or seconds % SIGENERGY_POLL_INTERVAL == 0:
            energy_updated = False
            summary_updated = False
            history_updated = False
            # On a normal poll tick these are always True (the block itself only runs every
            # SIGENERGY_POLL_INTERVAL), so this only matters right after a restart: it stops
            # load_cached_data()'s restored energy_flow/daily_summary/history_totals being
            # re-fetched immediately when the persisted cache is still fresh.
            refresh_energy = self._needs_refresh("energy_flow", SIGENERGY_POLL_INTERVAL / 60.0)
            refresh_summary = self._needs_refresh("daily_summary", SIGENERGY_POLL_INTERVAL / 60.0)
            refresh_history = self._needs_refresh("history_totals", SIGENERGY_POLL_INTERVAL / 60.0)
            for sid in list(self.systems.keys()):
                # Age is measured on the monotonic clock so a wall-clock step cannot keep stale MQTT looking fresh
                last_update = self.last_mqtt_mono.get(sid)
                mqtt_age = self.monotonic() - last_update if last_update is not None else 0
                # Arriving recently is not enough - the reading it carried must be recent too
                mqtt_fresh = last_update is not None and mqtt_age < SIGENERGY_MQTT_FRESH_SECONDS and self.mqtt_data_lag.get(sid, 0) <= SIGENERGY_MQTT_STALE_SECONDS
                if mqtt_fresh:
                    # MQTT is genuinely keeping energy_flow live — worth persisting/re-timestamping.
                    self.log("SigenergyAPI: Skipping REST energy poll for {} (MQTT data {:.0f}s old)".format(sid, mqtt_age))
                    energy_updated = True
                elif refresh_energy:
                    # energyFlow is system-level and reports grid and load directly; realtimeInfo is
                    # only a fallback because it has no grid figure (see fetch_inverter_realtime)
                    if await self.fetch_energy_flow(sid) or await self.fetch_inverter_realtime(sid):
                        energy_updated = True
                else:
                    # Neither MQTT nor a fresh REST fetch — leave data_age untouched so it keeps
                    # ageing towards refresh_energy instead of being falsely renewed.
                    self.log("SigenergyAPI: Skipping REST energy poll for {} (MQTT stale but cached data still fresh)".format(sid))
                # Daily summary and lifetime history totals are not provided by MQTT, but are only
                # refreshed when the cached copy has actually gone stale (see refresh_* above)
                if refresh_summary and await self.fetch_daily_summary(sid):
                    summary_updated = True
                if refresh_history and await self.fetch_history_totals(sid):
                    history_updated = True
            # Each cache is only saved (and its freshness timestamp bumped) when the data was
            # actually confirmed fresh this tick — an unconditional save would falsely renew
            # data_age and defeat the refresh_* gates above.
            if energy_updated:
                await self._save_cache("energy_flow", self.energy_flow)
            if summary_updated:
                await self._save_cache("daily_summary", self.daily_summary)
            if history_updated:
                await self._save_cache("history_totals", self.history_totals)

        # Publish entities
        if first or seconds % SIGENERGY_POLL_INTERVAL == 0:
            for sid in list(self.systems.keys()):
                await self.publish_system_entities(sid)

        # Automatic configuration: asked every cycle until this component has opted in to the discovery coordinator
        if self.automatic and not self.automatic_config_done:
            self.automatic_config_done = bool(await self.automatic_config())

        # Filed every cycle that reaches here, outside the first-only block above, so a report that
        # failed to file is retried. refresh_discovery() owns the compare/retry/guard loop and never raises.
        # An EV charger whose first charge has just reached the history totals is added here
        self.refresh_discovery()
        self._log_ev_chargers()

        # Apply controls
        # Treat an active Axle event as read-only: Axle is driving the battery, so Predbat
        # must not also be issuing charge/discharge commands at the same inverter.
        is_readonly = self.get_state_wrapper("switch.{}_set_read_only".format(self.prefix), default="off") == "on" or self._axle_has_control()
        if self.enable_controls and not is_readonly:
            if first or seconds % 60 == 0:
                for sid in list(self.systems.keys()):
                    if self.current_mode.get(sid) != SIGENERGY_MODE_VPP:
                        current = self.current_mode.get(sid, -1)
                        if current in SIGENERGY_THIRD_PARTY_MODES:
                            # Nothing to approve — another controller holds the system.
                            self.log(
                                "Warn: SigenergyAPI: System {} is held by another controller ({}) — controls skipped until VPP mode is reclaimed".format(
                                    sid, SIGENERGY_MODE_NAMES.get(current, "Unknown")
                                )
                            )
                        else:
                            self.log(
                                "Warn: SigenergyAPI: System {} is not in VPP mode ({}) — controls skipped until onboard is approved".format(
                                    sid, SIGENERGY_MODE_NAMES.get(current, "Unknown")
                                )
                            )
                        continue
                    if not self._controls_bound(sid):
                        if sid not in self._unbound_controls_warned:
                            self._unbound_controls_warned.add(sid)
                            self.log(
                                "Warn: SigenergyAPI: System {} has controls enabled but no inverter control in apps.yaml uses its control entities, so Predbat's plan cannot reach it - "
                                "no battery commands will be sent (VPP mode is still kept). Set sigenergy_automatic: true (recommended), or turn on the system's offboard switch to hand it to another controller".format(sid)
                            )
                        continue
                    self._unbound_controls_warned.discard(sid)
                    await self.apply_controls(sid)
        else:
            if first:
                if is_readonly:
                    self.log("SigenergyAPI: Read-only mode active — controls skipped")
                else:
                    self.log("SigenergyAPI: Controls disabled")

        # Leave the five-minute lifetime totals poll and dispatch cycle clear.
        if self._load_request and not first and seconds % SIGENERGY_POLL_INTERVAL == 120:
            try:
                await self._fetch_load_day(datetime.now(self.local_tz))
            except Exception as error:
                # A failure in the optional history path must not fail the live poll.
                self.log("Warn: SigenergyAPI: Load history unavailable ({})".format(type(error).__name__))

        self.update_success_timestamp()
        return True

    async def final(self):
        """Cancel the background MQTT listener task on component shutdown."""
        if self._mqtt_task is not None and not self._mqtt_task.done():
            self.log("SigenergyAPI: Cancelling MQTT listener task")
            self._mqtt_task.cancel()
            try:
                await self._mqtt_task
            except (asyncio.CancelledError, Exception):
                pass
        self.log("SigenergyAPI: final() complete")


class MockBase(SharedMockBase):  # pragma: no cover
    """Mock base for the Sigenergy command-line harness, which can pre-seed read-only mode."""

    def __init__(self, readonly=False):
        """Initialise the shared mock, seeding the read-only switch so control writes are gated."""
        super().__init__()
        self.entities["switch.predbat_set_read_only"] = {"state": "on" if readonly else "off", "attributes": {}}


async def test_sigenergy_api(app_key, app_secret, base_url, system_id, test_mode, action=None, mqtt_host=None, ca_cert=None, client_cert=None, client_key=None, readonly=False):  # pragma: no cover
    """Run one cycle of the Sigenergy API and optionally test a control mode or boarding action.

    Args:
        app_key: Sigenergy Application Key.
        app_secret: Sigenergy Application Secret.
        base_url: API base URL.
        system_id: Optional system ID filter string (required for onboard/offboard).
        test_mode: One of 'eco', 'charge', 'freeze_charge', 'export', 'freeze_export', or None.
        action: One of 'onboard', 'offboard', or None.
        readonly: When True simulate the Predbat read-only switch being on.
    """
    print("\n{}".format("=" * 60))
    print("Testing Sigenergy Cloud API")
    print("Base URL: {}".format(base_url))
    print("App Key: {}...".format(app_key[:10] if len(app_key) >= 10 else app_key))
    if system_id:
        print("System ID filter: {}".format(system_id))
    if test_mode:
        print("Test mode: {}".format(test_mode))
    if action:
        print("Action: {}".format(action))
    if readonly:
        print("Read-only: ON")
    print("{}\n".format("=" * 60))

    mock_base = MockBase(readonly=readonly)

    sig = SigenergyAPI(
        mock_base,
        app_key=app_key,
        app_secret=app_secret,
        base_url=base_url,
        mqtt_host=mqtt_host,
        ca_cert=ca_cert,
        client_cert=client_cert,
        client_key=client_key,
        system_id=system_id,
        automatic=True,
        enable_controls=(test_mode is not None),
    )

    # For boarding actions we only need the token, not a full system scan
    if action in ("onboard", "offboard"):
        if not system_id:
            print("x --system-id is required for --{}\n".format(action))
            return 1
        token = await sig.get_access_token()
        if not token:
            print("x Authentication failed")
            return 1
        print("+ Authentication successful")
        if action == "onboard":
            board_result = await sig.onboard_systems(system_id)
        else:
            board_result = await sig.offboard_systems(system_id)
        if board_result is not True:
            print("x {} failed or pending for system {}".format(action.capitalize(), system_id))
            return 1
        print("+ {} successful for system {}".format(action.capitalize(), system_id))
        return 0

    if not test_mode:
        result = await sig.run(first=True, seconds=0)
        if not result:
            print("x Initialisation failed")
            return 1
        print("+ Initialisation successful")

    if test_mode:
        await sig.discover_systems()
        if not sig.systems:
            print("x No systems found")
            return 1
        sid = list(sig.systems.keys())[0]
        #await sig.fetch_current_mode(sid)
        flow = sig.energy_flow.get(sid, {})
        battery_soc_pct = _safe_float(flow.get("batterySoc", 50))
        now = datetime.now(sig.local_tz)

        print("\n{}".format("=" * 60))
        print("Testing control mode: {}".format(test_mode))
        print("System ID: {}  SOC: {:.0f}%".format(sid, battery_soc_pct))
        print("{}\n".format("=" * 60))

        def _window(offset_start_min, offset_end_min):
            """Return HH:MM:SS strings offset from now."""
            s = (now + timedelta(minutes=offset_start_min)).strftime("%H:%M:%S")
            e = (now + timedelta(minutes=offset_end_min)).strftime("%H:%M:%S")
            return s, e

        # Each window uses its own direction's ceiling, as apply_controls does, so the test asks for what the plant accepts
        charge_max_w = round(sig._get_battery_max_power_kw(sid, "charge") * 1000) or 5000
        export_max_w = round(sig._get_battery_max_power_kw(sid, "discharge") * 1000) or 5000

        if test_mode == "eco":
            sig.controls[sid] = {
                "reserve": 10,
                "charge": {"start_time": "23:00:00", "end_time": "23:30:00", "enable": False, "target_soc": 100, "rate": charge_max_w},
                "export": {"start_time": "23:30:00", "end_time": "23:59:00", "enable": False, "target_soc": 10, "rate": export_max_w},
            }
            print("+ Configured for ECO mode (no active windows)")

        elif test_mode == "charge":
            cs, ce = _window(-30, 120)
            sig.controls[sid] = {
                "reserve": 10,
                "charge": {"start_time": cs, "end_time": ce, "enable": True, "target_soc": 95, "rate": charge_max_w},
                "export": {"start_time": "23:30:00", "end_time": "23:59:00", "enable": False, "target_soc": 10, "rate": export_max_w},
            }
            print("+ Configured for CHARGE mode ({} - {}, target 95%)".format(cs, ce))

        elif test_mode == "freeze_charge":
            cs, ce = _window(-30, 120)
            target = round(battery_soc_pct)  # same as current = freeze
            sig.controls[sid] = {
                "reserve": 10,
                "charge": {"start_time": cs, "end_time": ce, "enable": True, "target_soc": target, "rate": charge_max_w},
                "export": {"start_time": "23:30:00", "end_time": "23:59:00", "enable": False, "target_soc": 10, "rate": export_max_w},
            }
            print("+ Configured for FREEZE CHARGE mode ({} - {}, target=current {:.0f}%)".format(cs, ce, battery_soc_pct))

        elif test_mode == "export":
            es, ee = _window(-30, 120)
            sig.controls[sid] = {
                "reserve": 10,
                "charge": {"start_time": "23:00:00", "end_time": "23:30:00", "enable": False, "target_soc": 100, "rate": charge_max_w},
                "export": {"start_time": es, "end_time": ee, "enable": True, "target_soc": 15, "rate": export_max_w},
            }
            print("+ Configured for EXPORT mode ({} - {}, target 15%)".format(es, ee))

        elif test_mode == "freeze_export":
            es, ee = _window(-30, 120)
            target = min(100, round(battery_soc_pct) + 10)  # above current = freeze
            sig.controls[sid] = {
                "reserve": 10,
                "charge": {"start_time": "23:00:00", "end_time": "23:30:00", "enable": False, "target_soc": 100, "rate": charge_max_w},
                "export": {"start_time": es, "end_time": ee, "enable": True, "target_soc": target, "rate": export_max_w},
            }
            print("+ Configured for FREEZE EXPORT mode ({} - {}, current {:.0f}% target {}%)".format(es, ee, battery_soc_pct, target))

        else:
            print("x Unknown test mode: {}".format(test_mode))
            return 1

        print("\nApplying controls...")
        ok = await sig.apply_controls(sid)
        if ok:
            print("+ Controls applied successfully")
        else:
            print("x Controls application failed")
            return 1

    return 0


async def test_mqtt_connection(app_key, app_secret, base_url, system_id=None, topic_filter=None, ca_cert=None, client_cert=None, client_key=None):  # pragma: no cover
    """Connect to the Sigenergy MQTT broker, request push data, and print all incoming messages.

    Delegates to ``SigenergyAPI._mqtt_listener_loop()`` which is the single
    implementation of the reconnect/subscribe/dispatch logic used by both the
    test CLI and the live component.  Received messages are printed to stdout
    via ``SigenergyAPI.log()`` (which maps to ``print()`` in the mock base).

    Args:
        app_key: Sigenergy Application Key.
        app_secret: Sigenergy Application Secret.
        base_url: REST API base URL (MQTT host is derived from this).
        system_id: Optional system ID (or comma-separated list) to subscribe to.
        topic_filter: Unused in this implementation; wildcard topics are built
                      automatically from the app_key.
        ca_cert: PEM text of the CA certificate for TLS verification.
        client_cert: PEM text of the client certificate for mutual TLS.
        client_key: PEM text of the client private key for mutual TLS.

    Returns:
        0 on clean exit, 1 on error.
    """
    if not HAS_AIOMQTT:
        print("x aiomqtt is not installed.  Run: pip install aiomqtt")
        return 1

    print("\n{}".format("=" * 60))
    print("Sigenergy MQTT test mode")
    print("Base URL : {}".format(base_url))
    print("App Key  : {}...".format(app_key[:10] if len(app_key) >= 10 else app_key))
    print("{}\n".format("=" * 60))

    mock_base = MockBase()
    sig = SigenergyAPI(
        mock_base,
        app_key=app_key,
        app_secret=app_secret,
        base_url=base_url,
        ca_cert=ca_cert,
        client_cert=client_cert,
        client_key=client_key,
        system_id=system_id,
    )

    # Authenticate and discover systems so the listener knows what to subscribe to
    token = await sig.get_access_token()
    if not token:
        print("x Authentication failed")
        return 1
    print("+ Authentication successful")
    print("+ MQTT broker: {}:{}".format(sig.mqtt_host, SIGENERGY_MQTT_PORT))
    if sig.ca_cert:
        print("+ CA cert    : {}".format(sig.ca_cert))
    if sig.client_cert:
        print("+ Client cert: {}".format(sig.client_cert))

    if system_id:
        # Populate systems dict from the provided IDs so the listener uses them
        for sid in [s.strip() for s in system_id.split(",") if s.strip()]:
            if sid not in sig.systems:
                sig.systems[sid] = {}
    else:
        print("+ No --system-id provided; scanning for authorised systems ...")
        await sig.fetch_system_list()
        if not sig.systems:
            print("x No systems found; cannot build subscription request")
            return 1
        print("+ Found systems: {}".format(list(sig.systems.keys())))

    print("+ Topics: change, period, alarm for app_key wildcard")
    print("+ Waiting for messages (Ctrl+C to stop) ...\n")

    # Run the shared listener loop — it handles reconnect, subscribe, dispatch
    # and prints via self.log() → MockBase.log() → print()
    sig.api_stop = False
    try:
        await sig._mqtt_listener_loop()
    except KeyboardInterrupt:
        sig.api_stop = True
        print("\n[{}] Ctrl+C received".format(datetime.now().strftime("%H:%M:%S")))


async def test_mqtt_command(app_key, app_secret, base_url, system_id=None, active_mode=SIGENERGY_ACTIVE_MODE_SELF, duration_minutes=5, charging_power_kw=None, listen_seconds=60, mqtt_host=None, ca_cert=None, client_cert=None, client_key=None):  # pragma: no cover
    """Check whether the Sigenergy MQTT broker still accepts battery commands, and print a verdict.

    Reads each system's operating mode and battery power over REST, runs
    ``SigenergyAPI.mqtt_command_probe()``, then reads battery power again so the effect of the
    command can be compared.  Commands are only actioned while a system is in VPP mode.

    Returns:
        0 when the broker accepted everything and pushed data back, 1 otherwise.
    """
    if not HAS_AIOMQTT:
        print("x aiomqtt is not installed.  Run: pip install aiomqtt")
        return 1

    print("\n{}".format("=" * 60))
    print("Sigenergy MQTT command test")
    print("Base URL : {}".format(base_url))
    print("App Key  : {}...".format(app_key[:10] if len(app_key) >= 10 else app_key))
    print("Command  : {} for {} min{}".format(active_mode, duration_minutes, " at {}kW".format(charging_power_kw) if charging_power_kw is not None else ""))
    print("{}\n".format("=" * 60))

    sig = SigenergyAPI(
        MockBase(),
        app_key=app_key,
        app_secret=app_secret,
        base_url=base_url,
        mqtt_host=mqtt_host,
        ca_cert=ca_cert,
        client_cert=client_cert,
        client_key=client_key,
        system_id=system_id,
    )

    if not await sig.get_access_token():
        print("x REST authentication failed")
        return 1
    print("+ REST authentication successful")
    print("+ MQTT broker: {}:{}".format(sig.mqtt_host, sig.mqtt_port))

    await sig.discover_systems()
    system_ids = list(sig.systems.keys())
    if not system_ids:
        print("x No authorised systems found")
        return 1
    print("+ Systems: {}".format(system_ids))

    def _battery_kw(sid):
        """Battery power from the last energy-flow read (+discharge / -charge), or None."""
        flow = sig.energy_flow.get(sid)
        return flow.get("batteryPower") if flow else None

    before = {}
    for sid in system_ids:
        await sig.fetch_current_mode(sid)
        await sig.fetch_energy_flow(sid)
        before[sid] = _battery_kw(sid)
        mode = sig.current_mode.get(sid)
        print("  {}: mode {} battery {}kW".format(sid, SIGENERGY_MODE_NAMES.get(mode, mode), before[sid]))
        if mode != SIGENERGY_MODE_VPP:
            print("  ~ {} is not in VPP mode - the system will ignore battery commands even if the broker accepts them".format(sid))

    print("\nRunning MQTT probe ...\n")
    report = await sig.mqtt_command_probe(system_ids, active_mode=active_mode, duration_minutes=duration_minutes, charging_power_kw=charging_power_kw, listen_seconds=listen_seconds)

    print("\nBattery power before / after the command (REST energy flow):")
    for sid in system_ids:
        await sig.fetch_energy_flow(sid)
        print("  {}: {}kW -> {}kW".format(sid, before[sid], _battery_kw(sid)))

    ok, lines = command_probe_verdict(report)
    print("\n{}".format("=" * 60))
    for line in lines:
        print(line)
    print("{}".format("=" * 60))
    print("RESULT: {}".format("PASS" if ok else "FAIL"))
    return 0 if ok else 1


async def test_mqtt_scan(app_key, app_secret, base_url, system_id=None, extra_filters=None, listen_seconds=60, mqtt_host=None, ca_cert=None, client_cert=None, client_key=None):  # pragma: no cover
    """Run SigenergyAPI.mqtt_topic_scan() and print which filters were granted and what arrived.

    With --system-id the IDs are used as given, so no REST discovery call is spent (the device
    list may only be read once per five minutes per system).

    Returns:
        0 when the broker connected, 1 otherwise.
    """
    if not HAS_AIOMQTT:
        print("x aiomqtt is not installed.  Run: pip install aiomqtt")
        return 1

    print("\n{}".format("=" * 60))
    print("Sigenergy MQTT topic scan")
    print("Base URL : {}".format(base_url))
    print("App Key  : {}...".format(app_key[:10] if len(app_key) >= 10 else app_key))
    print("{}\n".format("=" * 60))

    sig = SigenergyAPI(MockBase(), app_key=app_key, app_secret=app_secret, base_url=base_url, mqtt_host=mqtt_host, ca_cert=ca_cert, client_cert=client_cert, client_key=client_key, system_id=system_id)
    if not await sig.get_access_token():
        print("x REST authentication failed")
        return 1
    print("+ MQTT broker: {}:{}".format(sig.mqtt_host, sig.mqtt_port))

    if system_id:
        system_ids = [sid.strip() for sid in system_id.split(",") if sid.strip()]
    else:
        await sig.discover_systems()
        system_ids = list(sig.systems.keys())
    if not system_ids:
        print("x No systems to build filters for")
        return 1
    print("+ Systems: {}\n".format(system_ids))

    report = await sig.mqtt_topic_scan(system_ids, extra_filters=extra_filters, listen_seconds=listen_seconds)
    print("\n{}".format("=" * 60))
    for line in topic_scan_summary(report):
        print(line)
    print("=" * 60)
    return 0 if report.get("connected") else 1


def main():  # pragma: no cover
    """Main entry point for standalone testing."""
    parser = argparse.ArgumentParser(
        description="Test Sigenergy Cloud API and control modes",
        epilog="Example: python sigenergy.py --app-key YOUR_KEY --app-secret YOUR_SECRET --test-mode charge",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--app-key", required=True, help="Sigenergy Application Key")
    parser.add_argument("--app-secret", required=True, help="Sigenergy Application Secret")
    parser.add_argument("--base-url", default=SIGENERGY_DEFAULT_BASE_URL, help="API base URL (default: {})".format(SIGENERGY_DEFAULT_BASE_URL))
    parser.add_argument("--system-id", help="Optional system ID filter")
    parser.add_argument(
        "--test-mode",
        choices=["eco", "charge", "freeze_charge", "export", "freeze_export"],
        help="Control mode to test",
    )
    parser.add_argument("--mqtt-host", default=None, help="Override MQTT broker hostname (default: derived from --base-url)")
    parser.add_argument("--mqtt-topic", action="append", default=None, help="Extra topic filter for --mqtt-scan, tried before the built-in ones (repeatable)")
    parser.add_argument("--cert-dir", default=None, help="Directory containing ca.pem, client.pem and client.key TLS certificate files")
    parser.add_argument("--ca-cert", default=None, help="Path to CA certificate PEM file (overrides --cert-dir/ca.pem)")
    parser.add_argument("--client-cert", default=None, help="Path to client certificate PEM file (overrides --cert-dir/client.pem)")
    parser.add_argument("--client-key", default=None, help="Path to client private key file (overrides --cert-dir/client.key)")
    parser.add_argument("--readonly", action="store_true", help="Simulate read-only mode (switch.predbat_set_read_only = on)")
    parser.add_argument(
        "--command-mode",
        default=None,
        choices=[SIGENERGY_ACTIVE_MODE_SELF, SIGENERGY_ACTIVE_MODE_IDLE, SIGENERGY_ACTIVE_MODE_CHARGE, SIGENERGY_ACTIVE_MODE_DISCHARGE],
        help="Battery command sent by --command-test (default: {})".format(SIGENERGY_ACTIVE_MODE_SELF),
    )
    parser.add_argument("--command-duration", type=int, default=None, help="Duration in minutes of the --command-test command (default: 5)")
    parser.add_argument("--command-power", type=float, default=None, help="Optional chargingPower in kW for the --command-test command")
    parser.add_argument("--listen-seconds", type=int, default=None, help="How long --command-test waits for broker messages after publishing (default: 60)")

    action_group = parser.add_mutually_exclusive_group()
    action_group.add_argument(
        "--onboard",
        action="store_true",
        help="Onboard the system specified by --system-id",
    )
    action_group.add_argument(
        "--offboard",
        action="store_true",
        help="Offboard (remove) the system specified by --system-id",
    )
    action_group.add_argument(
        "--mqtt-test",
        action="store_true",
        help="Connect to the MQTT broker and print all received messages until Ctrl+C",
    )
    action_group.add_argument(
        "--command-test",
        action="store_true",
        help="Send a battery command over MQTT and report whether the broker accepted it and still pushes data",
    )
    action_group.add_argument(
        "--mqtt-scan",
        action="store_true",
        help="Subscribe to a ladder of wildcard topic filters and report which the broker grants and what arrives, in case the topics have moved",
    )

    args = parser.parse_args()

    # These only shape --command-test (and --mqtt-scan); without it they would be silently ignored and the run would look like a test
    command_options = {"--command-mode": args.command_mode, "--command-duration": args.command_duration, "--command-power": args.command_power}
    orphaned = [flag for flag, value in command_options.items() if value is not None]
    if orphaned and not args.command_test:
        parser.error("{} only applies with --command-test".format(", ".join(orphaned)))
    if args.listen_seconds is not None and not (args.command_test or args.mqtt_scan):
        parser.error("--listen-seconds only applies with --command-test or --mqtt-scan")
    if args.mqtt_topic and not args.mqtt_scan:
        parser.error("--mqtt-topic only applies with --mqtt-scan")

    # Resolve TLS certificate file paths — individual flags override cert-dir — then read contents
    import os

    def _read_cert(path):
        """Read a certificate or key file and return its text content, or None."""
        if not path:
            return None
        try:
            with open(path) as f:
                return f.read()
        except OSError as e:
            print("Error: Cannot read TLS file {}: {}".format(path, e))
            raise SystemExit(1)

    ca_cert_path = args.ca_cert or (os.path.join(args.cert_dir, "ca.pem") if args.cert_dir else None)
    client_cert_path = args.client_cert or (os.path.join(args.cert_dir, "client.pem") if args.cert_dir else None)
    client_key_path = args.client_key or (os.path.join(args.cert_dir, "client.key") if args.cert_dir else None)

    ca_cert = _read_cert(ca_cert_path)
    client_cert = _read_cert(client_cert_path)
    client_key = _read_cert(client_key_path)

    if args.command_test:
        result = asyncio.run(
            test_mqtt_command(
                args.app_key,
                args.app_secret,
                args.base_url,
                args.system_id,
                active_mode=args.command_mode if args.command_mode is not None else SIGENERGY_ACTIVE_MODE_SELF,
                duration_minutes=args.command_duration if args.command_duration is not None else 5,
                charging_power_kw=args.command_power,
                listen_seconds=args.listen_seconds if args.listen_seconds is not None else 60,
                mqtt_host=args.mqtt_host,
                ca_cert=ca_cert,
                client_cert=client_cert,
                client_key=client_key,
            )
        )
    elif args.mqtt_scan:
        result = asyncio.run(
            test_mqtt_scan(
                args.app_key,
                args.app_secret,
                args.base_url,
                args.system_id,
                extra_filters=args.mqtt_topic,
                listen_seconds=args.listen_seconds if args.listen_seconds is not None else 60,
                mqtt_host=args.mqtt_host,
                ca_cert=ca_cert,
                client_cert=client_cert,
                client_key=client_key,
            )
        )
    elif args.mqtt_test:
        result = asyncio.run(test_mqtt_connection(args.app_key, args.app_secret, args.base_url, args.system_id, None, ca_cert=ca_cert, client_cert=client_cert, client_key=client_key))
    else:
        action = "onboard" if args.onboard else ("offboard" if args.offboard else None)
        result = asyncio.run(test_sigenergy_api(args.app_key, args.app_secret, args.base_url, args.system_id, args.test_mode, action, mqtt_host=args.mqtt_host, ca_cert=ca_cert, client_cert=client_cert, client_key=client_key, readonly=args.readonly))
    raise SystemExit(result or 0)


if __name__ == "__main__":  # pragma: no cover
    main()
