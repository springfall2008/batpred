# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init


"""GivTCP component - publishes GivEnergy REST controls as HA entities.

Polls GivTCP's REST API in the background (one GivTCPRest client per configured
inverter) and publishes its status as plain HA entities - the same shape every
other vendor already uses. Predbat's Inverter class never talks REST directly;
automatic_config() points its normal entity-based apps.yaml args at the
entities this component creates.

Uses givtcp_rest.py's GivTCPRest as the actual REST client, awaiting its
coroutines on this component's event loop and supplying the one HTTP session
they share - this component's own job is purely the publish/subscribe/auto-config glue
(dashboard_item calls, select/number/switch event handlers, automatic_config),
matching the pattern already used by fox.py, ohme.py, solax.py etc.

This now covers the whole surface Inverter used to read or write over REST:
the live status/control entities, inverter_mode and pause_mode, the #4517
discharge-target model check, and the one-time battery/capacity discovery
(capacity, nominal capacity, temperature, inverter clock, max rates and
calibration state) that Inverter.__init__ used to read off the REST blob.

GivTCPRest itself is still the REST client underneath - it is this component
that owns it now rather than Inverter.
"""

import asyncio
import copy
import re
from datetime import timedelta

from bindings import SITE_SETTINGS, SUMMED_SETTINGS, slot_value, user_named_totals
from component_base import ComponentBase
from const import EXPORT_LIMIT_DEFAULT_W
from coordinator import ONLINE_MAX_AGE, inverter_record
from utils import dp4, givenergy_model_is_hybrid
from givtcp_rest import GIVTCP_EMS_SLOTS, GivTCPRest, InverterRestState
from givenergy_ems import EMS_REPAIR_BACKOFF_MAX_SECONDS, EMS_REPAIR_BACKOFF_SECONDS, EMS_SLOT_FULL_DAY_END, EMS_SLOT_FULL_DAY_START, GEE_CAPABILITIES, EMSLoadReset

# Every minute of the day, matching GivTCP's own slot resolution. This has to be the full 1440
# entries rather than a coarser step: adjust_charge_window()/adjust_force_export() write whatever
# minute the plan lands on, shifted again by inverter_clock_skew_*, so any coarser option list
# would simply not contain the value the entity is actually holding.
GIVTCP_TIME_OPTIONS = ["{:02d}:{:02d}:00".format(m // 60, m % 60) for m in range(0, 24 * 60)]

# GivTCP's own pause-mode vocabulary, as written to /setBatteryPauseMode and read back from
# Control.Battery_pause_mode. Deliberately not the GE Cloud spelling ("Pause Charge", "Not Paused",
# ...) - Inverter.adjust_pause_mode picks between the two by looking at the value it reads back, so
# publishing the native spelling is what keeps it on the GivTCP side of that branch.
GIVTCP_PAUSE_MODES = ["Disabled", "PauseCharge", "PauseDischarge", "PauseBoth"]

# GivTCP raw.invertor.model values confirmed not to support the Discharge_Target_SOC_1 register
# (#4517). "Ac" (AC Coupled) and "Hybrid_gen1" are confirmed live - the latter on two separate
# reporter inverters, still repeating the write every cycle post-fix until added here.
# "Hybrid_gen2" was first inferred from the same GivEnergy firmware-archive generational split
# (github.com/DJBenson/giv-firmware), and has since been confirmed on real Gen2 hardware (#5679).
#
# These inverters accept the write and report success, but it never persists, so the caller sees a
# permanent mismatch and rewrites every cycle. Not publishing the entity at all is what stops that:
# Inverter.adjust_force_export already leaves a target it cannot read alone. automatic_config() also
# leaves discharge_target_soc unclaimed for these models, so nothing is bound to an entity that is
# never published.
DISCHARGE_TARGET_UNSUPPORTED_MODELS = ("Ac", "Hybrid_gen1", "Hybrid_gen2")

# The same inverters identified from Invertor_Type, which is what GivTCP v3 actually reports in
# words - its raw.invertor.model is a numeric code ('2' on the captured system), so matching that
# alone left the #4517 guard inert on the version most users are on.
#
# Matched on the set of alphanumeric tokens because the two vocabularies disagree on word order and
# spacing: "Gen 1 Hybrid" against "Hybrid_gen1". Both reduce to {gen, 1, hybrid}.
#
# Gen2 Hybrid was originally left out because "Hybrid_gen2" above was only inferred. It is now
# confirmed (#5679, giv_tcp#664): GivTCP 3.6 refuses the per-slot write as unsupported on a Gen2
# Hybrid, so the read-back stays 0 and Predbat retried and warned on every export cycle.
DISCHARGE_TARGET_UNSUPPORTED_TYPES = (
    frozenset({"ac"}),
    frozenset({"gen", "1", "hybrid"}),
    frozenset({"gen", "2", "hybrid"}),
)


def discharge_target_unsupported(rest):
    """
    Whether this inverter has no working Discharge_Target_SOC_1 register (#4517, #5679).

    Matches both the raw GivTCP model code and the readable Invertor_Type, using the two tables
    above. publish_data() uses it to withhold the entity, and automatic_config() to leave
    discharge_target_soc unclaimed, so the two cannot disagree about which inverters have it.
    """
    rest_data = rest.inverter.rest_data
    if not rest_data:
        return False
    inverter_model = rest_data.get("raw", {}).get("invertor", {}).get("model", "")
    inverter_type_tokens = frozenset(re.findall(r"[a-z]+|\d+", rest.inverter_type().lower()))
    return inverter_model in DISCHARGE_TARGET_UNSUPPORTED_MODELS or inverter_type_tokens in DISCHARGE_TARGET_UNSUPPORTED_TYPES


# Control.Mode values. Predbat only ever writes Eco or Timed Export, but the inverter reports the
# others, and an option list that omitted them could not represent the mode the inverter is in.
GIVTCP_INVERTER_MODES = ["Eco", "Eco (Paused)", "Timed Export", "Timed Charge", "Timed Demand"]

# Poll GivTCP's REST API this often (seconds). Matches the cadence other components use for a
# background refresh (e.g. Ohme's device/session poll).
GIVTCP_POLL_SECONDS = 60

# How often to re-probe endpoints that have never answered, so an inverter that was unreachable at
# startup (GivTCP still booting, a network blip) or one added since is picked up without a Predbat
# restart. Only endpoints not already being managed are probed, and only ever to add them.
GIVTCP_REDISCOVER_SECONDS = 3600

# GivEnergy holds the charge and discharge rates as a whole percent of nominal battery capacity,
# rounded down - 1300W on a 13.41kWh battery reads back 1206W (#5324)
GIVTCP_RATE_STEP_PERCENT_OF_CAPACITY = 1

# control name -> (domain, GivTCPRest write method name, HA entity attributes)
GIVTCP_CONTROLS = {
    "charge_rate": ("number", "set_charge_rate", {"unit_of_measurement": "W", "device_class": "power", "icon": "mdi:battery-charging", "min": 0, "max": 20000, "step": 100}),
    "discharge_rate": ("number", "set_discharge_rate", {"unit_of_measurement": "W", "device_class": "power", "icon": "mdi:battery-arrow-down", "min": 0, "max": 20000, "step": 100}),
    "charge_limit": ("number", "set_charge_target", {"unit_of_measurement": "%", "device_class": "battery", "icon": "mdi:battery-charging-100", "min": 4, "max": 100, "step": 1}),
    "reserve": ("number", "set_reserve", {"unit_of_measurement": "%", "device_class": "battery", "icon": "mdi:battery-low", "min": 4, "max": 100, "step": 1}),
    "discharge_target_soc": ("number", "set_discharge_target", {"unit_of_measurement": "%", "device_class": "battery", "icon": "mdi:battery-arrow-down", "min": 4, "max": 100, "step": 1}),
    "charge_limit_enable": ("switch", "enable_charge_target", {"icon": "mdi:battery-charging-100"}),
    "scheduled_charge_enable": ("switch", "enable_charge_schedule", {"icon": "mdi:battery-charging"}),
    "scheduled_discharge_enable": ("switch", "enable_discharge_schedule", {"icon": "mdi:battery-arrow-down"}),
    "charge_start_time": ("select", "_set_charge_slot", {"icon": "mdi:clock-start", "options": GIVTCP_TIME_OPTIONS}),
    "charge_end_time": ("select", "_set_charge_slot", {"icon": "mdi:clock-end", "options": GIVTCP_TIME_OPTIONS}),
    "discharge_start_time": ("select", "_set_discharge_slot", {"icon": "mdi:clock-start", "options": GIVTCP_TIME_OPTIONS}),
    "discharge_end_time": ("select", "_set_discharge_slot", {"icon": "mdi:clock-end", "options": GIVTCP_TIME_OPTIONS}),
    "inverter_mode": ("select", "set_battery_mode", {"icon": "mdi:home-battery", "options": GIVTCP_INVERTER_MODES}),
    "pause_mode": ("select", "set_battery_pause_mode", {"icon": "mdi:pause-octagon", "options": GIVTCP_PAUSE_MODES}),
    "pause_start_time": ("select", "_set_pause_slot", {"icon": "mdi:clock-start", "options": GIVTCP_TIME_OPTIONS}),
    "pause_end_time": ("select", "_set_pause_slot", {"icon": "mdi:clock-end", "options": GIVTCP_TIME_OPTIONS}),
    # A GivEnergy EMS's own windows (#6497): only an EMS endpoint publishes these
    "export_start_time": ("select", "_set_export_slot", {"icon": "mdi:clock-start", "options": GIVTCP_TIME_OPTIONS}),
    "export_end_time": ("select", "_set_export_slot", {"icon": "mdi:clock-end", "options": GIVTCP_TIME_OPTIONS}),
}

# sensor name -> HA entity attributes
GIVTCP_SENSORS = {
    "soc_kw": {"unit_of_measurement": "kWh", "device_class": "energy", "icon": "mdi:battery"},
    "soc_percent": {"unit_of_measurement": "%", "device_class": "battery", "icon": "mdi:battery"},
    "battery_power": {"unit_of_measurement": "W", "device_class": "power", "icon": "mdi:battery-charging"},
    "pv_power": {"unit_of_measurement": "W", "device_class": "power", "icon": "mdi:solar-power"},
    "grid_power": {"unit_of_measurement": "W", "device_class": "power", "icon": "mdi:transmission-tower"},
    "load_power": {"unit_of_measurement": "W", "device_class": "power", "icon": "mdi:home-lightning-bolt"},
    "battery_voltage": {"unit_of_measurement": "V", "device_class": "voltage", "icon": "mdi:sine-wave"},
    "soc_max": {"unit_of_measurement": "kWh", "device_class": "energy", "icon": "mdi:battery-high"},
    "battery_temperature": {"unit_of_measurement": "°C", "device_class": "temperature", "icon": "mdi:thermometer"},
    "inverter_time": {"icon": "mdi:clock-outline"},
    "battery_rate_max": {"unit_of_measurement": "W", "device_class": "power", "icon": "mdi:battery-arrow-up"},
    "inverter_limit": {"unit_of_measurement": "W", "device_class": "power", "icon": "mdi:transmission-tower"},
    "export_limit": {"unit_of_measurement": "W", "device_class": "power", "icon": "mdi:transmission-tower-export"},
    "battery_calibration": {"icon": "mdi:battery-sync"},
    "battery_soh": {"icon": "mdi:battery-heart-variant"},
    "battery_dod": {"icon": "mdi:battery-arrow-down-outline"},
    "battery_dod_soh": {"icon": "mdi:battery-heart-outline"},
    # Identity, published so the version/firmware/serial are readable state rather than something
    # only a log line ever knew. Inverter.__init__ used to do a REST read of its own purely for
    # these three.
    # The day's running energy totals. Predbat reads the HISTORY of these to build its load model
    # (minute_data_load over max_days_previous), so device_class/state_class matter: they are what
    # make Home Assistant record them as a daily accumulating total rather than a plain number.
    "load_today": {"unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total_increasing", "icon": "mdi:home-lightning-bolt"},
    "import_today": {"unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total_increasing", "icon": "mdi:transmission-tower-import"},
    "export_today": {"unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total_increasing", "icon": "mdi:transmission-tower-export"},
    "pv_today": {"unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total_increasing", "icon": "mdi:solar-power"},
    # The battery flows, which Predbat does not consume but which complete the daily set above.
    "battery_charge_today": {"unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total_increasing", "icon": "mdi:battery-plus-outline"},
    "battery_discharge_today": {"unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total_increasing", "icon": "mdi:battery-minus-outline"},
    # Lifetime counters. total_increasing is right for these too - they only ever go up, and never
    # reset the way the daily ones do at midnight.
    "load_total": {"unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total_increasing", "icon": "mdi:home-lightning-bolt"},
    "import_total": {"unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total_increasing", "icon": "mdi:transmission-tower-import"},
    "export_total": {"unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total_increasing", "icon": "mdi:transmission-tower-export"},
    "pv_total": {"unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total_increasing", "icon": "mdi:solar-power"},
    "battery_charge_total": {"unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total_increasing", "icon": "mdi:battery-plus-outline"},
    "battery_discharge_total": {"unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total_increasing", "icon": "mdi:battery-minus-outline"},
    "givtcp_version": {"icon": "mdi:tag-outline"},
    "firmware_version": {"icon": "mdi:chip"},
    "serial_number": {"icon": "mdi:identifier"},
}

# Human-readable names for every entity above, prefixed with the inverter index at publish time
# (see _attributes). Without a friendly_name Home Assistant falls back to showing the raw entity
# id, which is how the whole fleet ended up displayed as "predbat_givtcp_0_charge_rate".
#
# Written out rather than derived from the key so the units and initialisms read properly - the
# key "soc_kw" holds kWh and would title-case to "Soc Kw" - matching how gecloud's attribute_table
# names its entities. Every key in GIVTCP_CONTROLS and GIVTCP_SENSORS must appear here.
GIVTCP_FRIENDLY_NAMES = {
    # Controls
    "charge_rate": "Charge Rate",
    "discharge_rate": "Discharge Rate",
    "charge_limit": "Charge Limit",
    "reserve": "Reserve",
    "discharge_target_soc": "Discharge Target SoC",
    "charge_limit_enable": "Charge Limit Enable",
    "scheduled_charge_enable": "Scheduled Charge Enable",
    "scheduled_discharge_enable": "Scheduled Discharge Enable",
    "charge_start_time": "Charge Start Time",
    "charge_end_time": "Charge End Time",
    "discharge_start_time": "Discharge Start Time",
    "discharge_end_time": "Discharge End Time",
    "inverter_mode": "Inverter Mode",
    "pause_mode": "Pause Mode",
    "pause_start_time": "Pause Start Time",
    "pause_end_time": "Pause End Time",
    "export_start_time": "EMS Export Start Time",
    "export_end_time": "EMS Export End Time",
    # Sensors
    "soc_kw": "SoC kWh",
    "soc_percent": "SoC %",
    "battery_power": "Battery Power",
    "pv_power": "PV Power",
    "grid_power": "Grid Power",
    "load_power": "Load Power",
    "battery_voltage": "Battery Voltage",
    "soc_max": "Battery Capacity",
    "battery_temperature": "Battery Temperature",
    "inverter_time": "Inverter Time",
    "battery_rate_max": "Battery Max Rate",
    "inverter_limit": "Inverter Limit",
    "export_limit": "Export Limit",
    "battery_calibration": "Battery Calibration",
    "battery_soh": "Battery State of Health",
    "battery_dod": "Battery Depth of Discharge",
    "battery_dod_soh": "Battery Scaling",
    "load_today": "Load Energy Today",
    "import_today": "Import Energy Today",
    "export_today": "Export Energy Today",
    "pv_today": "PV Energy Today",
    "battery_charge_today": "Battery Charge Energy Today",
    "battery_discharge_today": "Battery Discharge Energy Today",
    "load_total": "Load Energy Total",
    "import_total": "Import Energy Total",
    "export_total": "Export Energy Total",
    "pv_total": "PV Energy Total",
    "battery_charge_total": "Battery Charge Energy Total",
    "battery_discharge_total": "Battery Discharge Energy Total",
    "givtcp_version": "GivTCP Version",
    "firmware_version": "Firmware Version",
    "serial_number": "Serial Number",
}

# Discovery values Inverter.__init__ used to read straight off the REST blob. Published as sensors
# and claimed below so that path becomes an ordinary entity read like every other inverter type.
# Published only when GivTCP reports the underlying Control field, so claimed per key the same way
# the discovery keys are - an unreported schedule flag leaves the user's own switch in play.
GIVTCP_AUTO_CONFIG_SCHEDULE_KEYS = [
    "scheduled_charge_enable",
    "scheduled_discharge_enable",
]

GIVTCP_AUTO_CONFIG_DISCOVERY_KEYS = [
    "soc_max",
    "battery_temperature",
    "inverter_time",
    "inverter_limit",
    "export_limit",
    "battery_calibration",
    # The day's energy totals. Claimed through the same "only if every inverter published it" gate
    # as the rest: a GivTCP that reports no Energy block would otherwise point these at entities
    # that do not exist, and Predbat would plan against no load history at all.
    "load_today",
    "import_today",
    "export_today",
    "pv_today",
]

# GivTCP's Energy.Today field name for each of those keys.
GIVTCP_ENERGY_TODAY_FIELDS = {
    "load_today": "Load_Energy_Today_kWh",
    "import_today": "Import_Energy_Today_kWh",
    "export_today": "Export_Energy_Today_kWh",
    "pv_today": "PV_Energy_Today_kWh",
}

# The keys automatic_config() will NOT overwrite when the user named a sensor of their own in
# apps.yaml - they are passed to set_arg_auto(overwrite=False).
#
# These four are the only keys claimed here whose recorder HISTORY Predbat reads:
# minute_data_load()/minute_data_import_export() go back max_days_previous days. A user who was
# already naming the GivTCP HA integration's own sensors has months of that history behind them,
# and repointing the key at a sensor this component only just created throws it away - Predbat then
# plans with no load model at all until the days build back up. Everything else claimed here
# (soc_max, the controls, the power figures) is read as a current value, where a repoint costs
# nothing, so those keep overwriting as before.
#
# export_limit joins them for a different reason: installs set up from the template carry a
# hand-typed export_limit, and that stays authoritative until the user deletes the line - the
# inverter's own reading only fills the key in when apps.yaml is silent. automatic_config() notes
# when the two disagree so a stale value can be spotted.
#
# Applied per key, so naming one of these by hand does not opt the others out. Under discovery the four energy
# totals go further: one apps.yaml names is skipped as the user's whole list (givtcp_user_total_keys(), #6562), so
# keeping them here matters only to apply_givtcp_legacy_bindings().
GIVTCP_AUTO_CONFIG_USER_WINS_KEYS = tuple(GIVTCP_ENERGY_TODAY_FIELDS) + ("export_limit",)

# The energy totals a GivTCP site measures once, at the grid CT its inverters share: every inverter on one site reports the
# same import, export and house load, so summing them double counts (#6562). Only the first driven inverter's record binds
# them. pv_today stays per inverter, as each inverter measures its own PV. A site with one CT per inverter (three phase,
# one inverter per phase) lists its load sensors in apps.yaml, as docs/apps-yaml.md says.
GIVTCP_SITE_TOTAL_KEYS = ("load_today", "import_today", "export_today")

# Keys whose apps.yaml value wins only when it is more than the neutral value given here. A hand-set
# battery_scaling has long been the documented correction for batteries GivTCP reports gross (an
# All-in-One gives about 16.8 kWh for 13.5 kWh usable), so it must survive discovery (#6520). But the
# shipped apps.yaml and GivTCP template carried battery_scaling: [1.0] - no correction at all - and
# treating that as the user's would stop discovery binding the SoH x DoD sensor on every install
# made from them. A value of 1.0 (scalar, string or every list entry) counts as not set.
GIVTCP_AUTO_CONFIG_USER_SET_KEYS = {"battery_scaling": 1.0}


def _is_neutral_value(value, neutral):
    """Whether an apps.yaml value is only the neutral one: absent, that number, or a list of nothing else."""
    if value is None:
        return True
    if isinstance(value, (list, tuple)):
        return all(_is_neutral_value(entry, neutral) for entry in value)
    if isinstance(value, bool):
        return False
    try:
        return float(value) == neutral
    except (TypeError, ValueError):
        return False


def givtcp_user_wins_keys(apps_yaml):
    """
    The keys whose apps.yaml value wins over discovery for this snapshot. Pure.

    Every GIVTCP_AUTO_CONFIG_USER_WINS_KEYS key, plus each GIVTCP_AUTO_CONFIG_USER_SET_KEYS key that apps_yaml sets to more
    than its neutral value. The whole key is the user's then, so in battery_scaling: [0.85, 1.0] the 1.0 is kept too.
    """
    snapshot = apps_yaml or {}
    return tuple(GIVTCP_AUTO_CONFIG_USER_WINS_KEYS) + tuple(key for key, neutral in GIVTCP_AUTO_CONFIG_USER_SET_KEYS.items() if not _is_neutral_value(snapshot.get(key), neutral))


def givtcp_user_total_keys(apps_yaml):
    """
    The energy totals apps.yaml names, which GivTCP leaves to the user as a whole (skip_settings). Pure.

    Each GIVTCP_ENERGY_TODAY_FIELDS key apps_yaml gives a value with any entry (user_named_totals(), which says why as a
    whole). A key apps.yaml leaves out is still bound per inverter.
    """
    return user_named_totals(apps_yaml, GIVTCP_ENERGY_TODAY_FIELDS)


# Where the configuration the coordinator builds from GivTCP's records knowingly differs from _legacy_bindings(), with the
# reason. check_automatic_config() logs these at Info, never as a warning.
GIVTCP_FLEET_GATED = "the previous automatic configuration binds it only when every inverter supports it, discovery per inverter (spec D10)"

GIVTCP_KNOWN_DIFFERENCES = {
    "pause_mode": GIVTCP_FLEET_GATED,
    "pause_start_time": GIVTCP_FLEET_GATED,
    "pause_end_time": GIVTCP_FLEET_GATED,
    "charge_limit_enable": GIVTCP_FLEET_GATED,
    "battery_voltage": GIVTCP_FLEET_GATED,
    "discharge_target_soc": GIVTCP_FLEET_GATED,
}


def apply_givtcp_legacy_bindings(bound, args, apps_yaml):
    """
    A copy of args with _legacy_bindings() output applied as the previous automatic configuration wrote it. Pure.

    A givtcp_user_wins_keys() key is left alone where apps_yaml (the snapshot) gives it a value other than the
    bound one, as set_arg_auto(..., overwrite=False) did; every other key is written as set_arg() did, None deleting it.
    """
    result = copy.deepcopy(args or {})
    snapshot = apps_yaml or {}
    user_wins = givtcp_user_wins_keys(snapshot)
    for setting, value in bound.items():
        if setting in user_wins:
            raw_value = snapshot.get(setting)
            if raw_value is not None and raw_value != value:
                continue
        if value is None:
            result.pop(setting, None)
        else:
            result[setting] = copy.deepcopy(value)
    return result


# Everything else the Energy block carries, as key -> (section, field). From the same snapshot at no
# extra cost, and published but NOT auto-configured: Predbat has no apps.yaml key that consumes a
# battery flow or a lifetime counter, so there is nothing to point at them.
#
# They are here for the user - on a REST-only setup, with GivTCP's own HA integration not installed,
# these are the only GivEnergy energy entities in Home Assistant, and grid in/out, solar and battery
# in/out are the set its Energy Dashboard asks for. The battery flows are published for the day as
# well as the lifetime, so the daily set lines up with the four above rather than the battery being
# the one flow available only as a running total.
#
# GivTCP reports four more of each - AC_Charge, Battery_Throughput, Invertor and Self_Consumption -
# left out rather than published as entities nothing asked for. Add them here if a use appears.
GIVTCP_ENERGY_EXTRA_FIELDS = {
    "battery_charge_today": ("Today", "Battery_Charge_Energy_Today_kWh"),
    "battery_discharge_today": ("Today", "Battery_Discharge_Energy_Today_kWh"),
    "load_total": ("Total", "Load_Energy_Total_kWh"),
    "import_total": ("Total", "Import_Energy_Total_kWh"),
    "export_total": ("Total", "Export_Energy_Total_kWh"),
    "pv_total": ("Total", "PV_Energy_Total_kWh"),
    "battery_charge_total": ("Total", "Battery_Charge_Energy_Total_kWh"),
    "battery_discharge_total": ("Total", "Battery_Discharge_Energy_Total_kWh"),
}

# apps.yaml keys automatic_config() points at the published entities - keys not listed here
# (soc_max, battery_power_invert, ...) are left for the user/other discovery to configure.
#
# soc_kw (not soc_percent) is deliberate: Inverter.update_status() prefers soc_percent when both
# are set, but GivTCP only reports whole-percent SOC, which on a ~9.5kWh battery quantises SoC to
# ~0.1kWh steps. SOC_kWh is reported to 3 decimal places, so pointing soc_kw at it keeps the
# precision the old direct-REST path had. The soc_percent sensor is still published for display.
GIVTCP_AUTO_CONFIG_KEYS = [
    "charge_rate",
    "discharge_rate",
    "charge_limit",
    "reserve",
    "charge_start_time",
    "charge_end_time",
    "discharge_start_time",
    "discharge_end_time",
    "inverter_mode",
    "soc_kw",
]

# The discharge (export) target is GivTCP v3 only - v2 has no /setDischargeTarget endpoint, which is
# why main gated its whole export-target block on "self.rest_data and self.rest_v3". Publishing the
# control on v2 restarts the every-cycle rewrite loop of #4517: real v2 captures do carry
# raw.invertor.discharge_target_soc_1, so read_discharge_target() returns a value rather than None,
# and every force-export cycle then POSTs to an endpoint that does not exist.
GIVTCP_AUTO_CONFIG_DISCHARGE_TARGET_KEYS = [
    "discharge_target_soc",
]

# Pause control is GivTCP v3 only - v2 has no /setBatteryPauseMode endpoint, and
# Inverter.adjust_pause_mode's REST path was gated on rest_v3 for the same reason. Auto-configured
# only when every discovered inverter reports v3, so a mixed fleet leaves these to the user rather
# than pointing half of them at entities that can never be written. Endpoints that never answered
# are excluded - they default to rest_v3 False and would otherwise veto a wholly-v3 live fleet.
#
# The version is necessary but not sufficient: it describes GivTCP, not the inverter behind it, so
# each half is additionally gated on the registers actually being reported (pause_mode_supported /
# pause_slots_supported). They are separate keys because the capabilities are separate - an inverter
# that can pause but cannot schedule a window keeps its pause_mode, and adjust_pause_mode writes the
# mode alone, which is exactly what it already does when the window entities are absent.
GIVTCP_AUTO_CONFIG_PAUSE_MODE_KEYS = [
    "pause_mode",
]

GIVTCP_AUTO_CONFIG_PAUSE_SLOT_KEYS = [
    "pause_start_time",
    "pause_end_time",
]

# The Enable_Charge_Target register (reg 20) gates whether the inverter acts on Target_SOC at all,
# so Predbat has to set it alongside the limit or the battery charges to 100% regardless (#4141).
# Claimed only when every discovered inverter actually reports the register - enable_charge_target()
# verifies its write by reading that field back, so publishing a control for a register GivTCP never
# reports would burn the retry ladder on every charge limit change, and would displace the user's
# own apps.yaml charge_limit_enable that could have done the job.
GIVTCP_AUTO_CONFIG_CHARGE_ENABLE_KEYS = [
    "charge_limit_enable",
]

# battery_scaling points at the combined depth-of-discharge x state-of-health sensor, the same shape
# GE Cloud uses (battery_dod_soh). Inverter computes soc_max = nominal_capacity * battery_scaling, so
# with soc_max carrying the design capacity this yields the true usable size while leaving
# nominal_capacity as the nameplate figure that battery_scaling_auto measures degradation against.
# Claimed only when a state of health was reported or the model implies a depth of discharge (a
# directly connected All-in-One) - see publish_data().
GIVTCP_AUTO_CONFIG_SCALING_KEYS = [
    "battery_scaling",
]

# Power/voltage keys are auto-configured separately: givtcp_rest_power_ignore opts out of them.
GIVTCP_AUTO_CONFIG_POWER_KEYS = [
    "battery_power",
    "pv_power",
    "grid_power",
    "load_power",
]

# Split from the power keys because only GivTCP v3 reports Battery_Voltage - v2's Power block has
# none. Claimed only where every managed inverter actually published one, so a v2 fleet keeps the
# user's own voltage sensor rather than having the key pointed at an entity nothing can fill.
GIVTCP_AUTO_CONFIG_VOLTAGE_KEYS = [
    "battery_voltage",
]

# The behaviour of a GivTCP-driven GivEnergy inverter, as the discovery record's capabilities: the
# seven behaviour keys of the GE INVERTER_DEF row, stated here rather than read back from it so the
# completeness test proves the record can stand in for the row (vocabulary spec section 1.1).
GIVTCP_CAPABILITIES = {
    "support_charge_freeze": True,
    "support_discharge_freeze": True,
    "support_feedin_first": False,
    "can_span_midnight": True,
    "charge_discharge_with_rate": False,
    "charge_control_immediate": False,
    "target_soc_used_for_discharge": False,
}

# Settings automatic_config() binds that the discovery record leaves out, because inverter.py
# replaces the binding with a dummy entity for a GE inverter: its row has has_discharge_enable_time
# False, so inverter.py:620-622 never reads or writes the published scheduled_discharge_enable switch.
GIVTCP_RECORD_DUMMIED_KEYS = ("scheduled_discharge_enable",)

# Every setting automatic_config() can bind for one inverter, in its own key lists, less the ones
# the record leaves out. build_discovery() keeps the ones actually published for that inverter.
GIVTCP_RECORD_KEYS = [
    key
    for key in (
        GIVTCP_AUTO_CONFIG_KEYS
        + GIVTCP_AUTO_CONFIG_POWER_KEYS
        + GIVTCP_AUTO_CONFIG_VOLTAGE_KEYS
        + GIVTCP_AUTO_CONFIG_DISCOVERY_KEYS
        + GIVTCP_AUTO_CONFIG_SCHEDULE_KEYS
        + GIVTCP_AUTO_CONFIG_SCALING_KEYS
        + GIVTCP_AUTO_CONFIG_CHARGE_ENABLE_KEYS
        + GIVTCP_AUTO_CONFIG_DISCHARGE_TARGET_KEYS
        + GIVTCP_AUTO_CONFIG_PAUSE_MODE_KEYS
        + GIVTCP_AUTO_CONFIG_PAUSE_SLOT_KEYS
    )
    if key not in GIVTCP_RECORD_DUMMIED_KEYS
]

# The shape of the inverter_time sensor's value: publish_data() passes GivTCP's Invertor_Time
# through unchanged, and GivTCP reports it as ISO 8601 with an offset ("2024-12-30T13:07:22+00:00"
# in both the v2 and v3 captures under coverage/cases). The GE row's clock_time_format stays
# "%H:%M:%S" - it also serves installs that do not use this component (spec D13).
GIVTCP_INVERTER_TIME_FORMAT = "%Y-%m-%dT%H:%M:%S%z"

# A GivEnergy EMS endpoint (#6497) is driven as one Predbat inverter of type GEE standing for the whole plant: the EMS
# schedules the battery inverters behind it, and reports the site's power, energy and remaining charge itself. The
# record carries the battery inverters' serials, so their own GivTCP endpoints, if listed, stand by behind it.
#
# The GEE row's behaviour, as GE Cloud states it for its EMS
GIVTCP_EMS_CAPABILITIES = GEE_CAPABILITIES

# The control an EMS endpoint publishes for each Predbat setting, and where GivTCP reports its value. The charge window
# and target are the EMS charge slot 1 and the export window the export slot 1 - as GE Cloud binds an EMS. The EMS
# discharge slot 1's window is not Predbat's: as on GE Cloud (#6693) it is held at the whole day, by
# _hold_ems_slots(). A setting whose control is named for what it drives (discharge_* -> export_*) keeps the
# entity's name true to the slot it writes. The reserve is the EMS discharge slot 1's target, the floor the EMS discharges
# the batteries to, as GE Cloud binds it (#6694).
GIVTCP_EMS_CONTROL_SETTINGS = {
    "charge_start_time": "charge_start_time",
    "charge_end_time": "charge_end_time",
    "charge_limit": "charge_limit",
    "discharge_start_time": "export_start_time",
    "discharge_end_time": "export_end_time",
    "reserve": "reserve",
}

# The Timeslots key each EMS window control shows and writes
GIVTCP_EMS_TIMESLOTS = {
    "charge_start_time": "EMS_Charge_start_time_slot_1",
    "charge_end_time": "EMS_Charge_end_time_slot_1",
    "export_start_time": "Export_start_time_slot_1",
    "export_end_time": "Export_end_time_slot_1",
}

# The EMS slots Predbat does not drive, as (kind, slot): the window each is held at (_hold_ems_slots()), in the order they are
# written. Discharge slot 1 comes first, as the other discharge slots wait for it. GivTCP has no slot 4.
GIVTCP_EMS_HELD_SLOTS = {("discharge", 1): (EMS_SLOT_FULL_DAY_START, EMS_SLOT_FULL_DAY_END), **{(kind, slot): ("00:00", "00:00") for kind in GIVTCP_EMS_SLOTS for slot in (2, 3)}}

# The GivTCPRest write each EMS control takes, where it differs from GIVTCP_CONTROLS: GivTCP refuses /setChargeTarget
# on an EMS, so the target goes with the charge slot write instead; the reserve is the EMS discharge target, which
# GivTCP's /setDischargeTarget writes on an EMS (3.6.12 onwards)
GIVTCP_EMS_WRITE_METHODS = {
    "charge_limit": "set_ems_charge_target",
    "reserve": "set_ems_discharge_target",
}

# Rate controls an EMS has no register for that Predbat drives anyway, as the GEE row has power rates. The component holds
# each itself: published, written by Predbat, sent nowhere - as inverter.py makes its own entity for a control a type
# lacks. Bound by the EMS record, so a rate write is neither an error every cycle nor sent to a battery inverter behind the
# EMS. GEE does not charge or discharge through its rate (charge_discharge_with_rate False), so a held rate loses nothing.
GIVTCP_EMS_HELD_RATES = ("charge_rate", "discharge_rate")

# Where a held rate starts without a battery_rate_max (nothing is capped then): inverter.py's own default for a
# GivEnergy inverter that reports no rate
GIVTCP_EMS_DEFAULT_RATE_W = 2600

# Inverter controls an EMS has no register for and Predbat does not need there, which an apps.yaml from the GivTCP template
# before #6651 binds to the first battery inverter's entities. Discovery clears them (allow_automatic_config's
# reset_settings) when an EMS is discovered, so Predbat does not write that inverter behind the EMS. reset_settings covers
# every endpoint of the source, but a GE inverter's record binds each whenever its GivTCP reports it, so beside an EMS only
# a GE inverter lacking the control loses the user's own value for it.
GIVTCP_EMS_RESET_SETTINGS = ("charge_limit_enable", "discharge_target_soc")

# Energy counters an EMS reports, as sensor -> (section, field). The battery's lifetime counters are left out: GE Cloud
# found an EMS's battery *_total counters unusable, and nothing auto-configures a lifetime counter anyway.
GIVTCP_EMS_ENERGY_FIELDS = {
    "import_today": ("Today", "Import_Energy_Today_kWh"),
    "export_today": ("Today", "Export_Energy_Today_kWh"),
    "pv_today": ("Today", "Generation_Energy_Today_kWh"),
    "battery_charge_today": ("Today", "Inverter_In_Energy_Today_kWh"),
    "battery_discharge_today": ("Today", "Inverter_Out_Energy_Today_kWh"),
    "import_total": ("Total", "Import_Energy_Total_kWh"),
    "export_total": ("Total", "Export_Energy_Total_kWh"),
    "pv_total": ("Total", "Generation_Energy_Total_kWh"),
}

# Every setting an EMS record binds that Predbat only reads, to the sensor of the same name. soc_max is not reported by
# an EMS, so it stays with apps.yaml; the rates are the component's own (GIVTCP_EMS_HELD_RATES).
GIVTCP_EMS_SENSOR_SETTINGS = ["soc_kw", "battery_power", "pv_power", "grid_power", "load_power", "load_today", "import_today", "export_today", "pv_today", "inverter_time", "export_limit"]

# How long a write event pressed from another event loop waits for the component's loop to apply it.
# A write is five attempts at most, each a POST, a status read and a 2s pause, so it normally takes
# seconds; this covers every attempt running into INVERTER_REST_TIMEOUT.
GIVTCP_WRITE_HANDOVER_TIMEOUT = 120


class GivTCPComponent(ComponentBase, EMSLoadReset):
    """
    Publishes one or more GivTCP-connected inverters as HA entities.

    One instance handles every URL in the (scalar-or-list, per-inverter-indexed) `givtcp_rest`
    apps.yaml arg - the same key and shape Inverter itself used to read directly, so an existing
    user's apps.yaml needs no changes to pick this component up.
    """

    EMS_LOAD_STORAGE_MODULE = "givtcp"
    EMS_LOAD_LOG_NAME = "GivTCP"

    # The GE INVERTER_DEF row's write_and_poll_sleep: GivTCP applies a write on its own poll cycle,
    # so inverter.py waits longer before reading a setting back than it does for a cloud API.
    WRITE_AND_POLL_SLEEP = 10

    def initialize(self, rest_urls, automatic=True):
        rest_urls = rest_urls if isinstance(rest_urls, list) else [rest_urls]
        # Whether to point Predbat's apps.yaml keys at the entities published here. Off means the
        # user is configuring those themselves; the entities are published either way, so they can
        # still be named by hand - and so nothing that reads them stops working when it is off.
        self.automatic = automatic
        self.rest = []
        for n, url in enumerate(rest_urls):
            state = InverterRestState(id=n, rest_api=url)
            self.rest.append(GivTCPRest(self.base, state, http_session=self.rest_session))
        # The one HTTP session every client's requests are made on while the component is running.
        # Only ever made and used on the component's own loop; see rest_session().
        self.session = None
        self.automatic_config_done = False
        # givtcp_rest is the key that enables this component, but its length says nothing about how
        # many inverters exist - the shipped apps.yaml pairs num_inverters: 1 with a two-entry list,
        # the same over-provisioning every other per-inverter key in that template uses. discovered
        # holds the indices that actually answered, and is what drives automatic_config().
        self.discovered = []
        self.discovery_done = False
        # The endpoints that returned data on the last poll: a record is online only while its endpoint is one of them
        self.last_answered = set()
        # Gateway URLs whose "cannot control its one AIO" warning has been logged
        self.gateway_warned = set()
        # Which inverters have had their identity logged. Version, firmware and serial are worth
        # saying once when an inverter is first seen, not every 60s poll for the life of the
        # process - Inverter.__init__ used to report this off a REST read of its own.
        self.identified = set()
        # The discovered set automatic_config() was last run against, so a fleet that grows on a
        # later re-probe reconfigures rather than staying at its startup size.
        self.configured_for = []
        # Whether the most recent poll read every inverter being managed. run() withholds the
        # success timestamp while this is False, which is what eventually puts the component into
        # error - a failed read otherwise leaves stale entities republishing as though nothing
        # were wrong.
        self.poll_healthy = False
        # Which discovery sensors each inverter actually published. automatic_config claims a
        # discovery key only when every managed inverter reported it - claiming one that was never
        # published points the arg at a non-existent entity, and get_arg then returns its default
        # instead of the user's own apps.yaml value.
        self.published_discovery = {}
        # automatic_config()'s once-only warnings: no coordinator to configure through, and each URL that has not answered
        self.automatic_unavailable_warned = False
        self.unanswered_warned = set()
        # check_automatic_config() lines already logged, so each says itself once per process
        self.automatic_check_logged = set()
        # publish_data() runs every poll; the unsupported-model notice is per inverter and only
        # worth saying once rather than every 60 seconds for the life of the process
        self.discharge_target_warned = {}
        # (inverter, apps.yaml value, reported value) mismatches of export_limit already logged, so
        # each re-run of automatic_config() does not repeat the note
        self.export_limit_mismatch_noted = set()
        # Per EMS endpoint, the state behind its derived load_today (ems_load_step())
        self.ems_load_state = {}
        # Per EMS endpoint, the rates Predbat last wrote to it (GIVTCP_EMS_HELD_RATES), and its reserve where GivTCP
        # cannot write it
        self.ems_held = {}
        # EMS endpoints already warned that their GivTCP cannot write the reserve
        self.ems_reserve_held_warned = set()
        # Per EMS endpoint and (kind, slot), a held slot that could not be written: when to try again, and the wait that was
        # (_hold_ems_slots())
        self.ems_slot_hold = {}
        # Inverters whose 0 export limit (read as no limit, #6819) has already been explained in the log
        self.export_limit_zero_noted = set()

    def rest_session(self):
        """Return the component's open HTTP session, opening one if there is none, or None off its loop.

        Called by the REST clients for every request, so GivTCP's connection is reused from one
        poll or write to the next. run() ticks on the component's loop and write events are handed
        over to it, so that is where every request is made while the component is running.

        A call made before the component has started, or after it has stopped, runs on whatever
        loop awaited it. An aiohttp session belongs to the loop it was made on, and one made on a
        caller's passing loop could never be closed, so there the answer is None and the client has
        a session made for that one request instead.
        """
        if asyncio.get_running_loop() is not self.component_loop:
            return None
        if self.session is None or getattr(self.session, "closed", True) is not False:
            self.session = self.http_session(trust_env=True)
        return self.session

    async def final(self):
        """Close the HTTP session as the component stops."""
        session, self.session = self.session, None
        if session is not None and getattr(session, "closed", True) is False:
            try:
                await session.close()
            except Exception as e:
                self.log("Warn: GivTCP: failed to close HTTP session: {}".format(e))

    async def run(self, seconds, first):
        # Captured before the poll block so the pass that performs initial discovery does not also
        # immediately re-probe. Only worth doing while something is still unaccounted for.
        rediscover = self.discovery_done and len(self.discovered) < len(self.rest) and (seconds % GIVTCP_REDISCOVER_SECONDS) == 0

        polled = first or (seconds % GIVTCP_POLL_SECONDS) == 0
        if polled:
            # Probe every configured URL until discovery settles, then only the ones that answered:
            # read_data() retries with 20s then 40s sleeps, so re-probing a placeholder URL every
            # cycle would spend longer failing than the poll interval it runs on.
            poll = range(len(self.rest)) if not self.discovery_done else self.discovered
            answered = []
            for n in poll:
                rest = self.rest[n]
                data = await rest.read_data()
                if data:
                    rest.inverter.rest_data = data
                    answered.append(n)
                    if n not in self.identified:
                        self.identified.add(n)
                        self.log("GivTCP: inverter {} at {} - GivTCP version {}, firmware {}, serial {}".format(n, rest.inverter.rest_api, rest.givtcp_version, rest.firmware_version, rest.serial_number))

            # Settle discovery on the first pass that finds anything. A pass where nothing answers
            # leaves it open so the next cycle re-probes every URL, rather than locking in an empty
            # fleet because GivTCP happened to be starting up.
            if not self.discovery_done and answered:
                self.discovered = answered
                self.discovery_done = True
                self.log("GivTCP: discovered {} inverter(s) from {} configured REST endpoint(s)".format(len(answered), len(self.rest)))
                missing = [self.rest[n].inverter.rest_api for n in range(len(self.rest)) if n not in answered]
                if missing:
                    self.log("Warn: GivTCP: no inverter answered at {} - those endpoints will not be managed. Restart Predbat once they are reachable if that is wrong.".format(", ".join(missing)))

            # An endpoint that has never been adopted is not a failure - the shipped apps.yaml
            # over-provisions givtcp_rest, so a placeholder entry is the normal case. Only the
            # inverters actually being managed count against the component's health.
            self.last_answered = set(answered)
            failed = [n for n in self.discovered if n not in answered]
            for n in failed:
                self.log("Warn: GivTCP: inverter {} at {} did not respond - its entities are now stale, and the component will go into error if this continues".format(n, self.rest[n].inverter.rest_api))
            self.poll_healthy = not failed

            await self.publish_data()

        # Report failure while nothing has ever been read, so ComponentBase.start() keeps retrying
        # with backoff instead of reporting a healthy component. Crucially this also holds back
        # automatic_config(): pointing Predbat's apps.yaml keys at entities that were never
        # published would override the user's own working config with unavailable entities, and
        # it only ever runs once.
        if not self.discovered:
            self.log("Warn: GivTCP: no data read from any configured REST endpoint yet")
            return False

        # Independent of self.automatic and of automatic_config(): the catalogue describes what
        # hardware is physically there, not whether this component wired Predbat's apps.yaml to it -
        # that distinction is recorded in the report's own "automatic" flag.
        #
        # Deliberately placed BEFORE "if rediscover:" below: rediscover() appends a newly-found
        # index to self.discovered without publishing anything for it (publish_data() already ran,
        # above, over self.discovered as it stood at the TOP of this cycle), so a report built after
        # it would describe the rediscovered inverter with an empty entity map. Positioned here,
        # this cycle's report is built over the fleet publish_data() actually published for, so it
        # is unchanged and files nothing; the next cycle republishes the grown fleet first, and the
        # report that finally fires sees real entities.
        #
        # On the first cycle with data, opt in to the coordinator first (automatic_config() files the report itself once
        # it has): a report filed before the opt-in would let another component's configure pass in between see GivTCP
        # as a component that configures inverters itself, and log that it is not supported.
        if not self.automatic_config_done:
            await self.automatic_config()
            self.configured_for = list(self.discovered)
            self.automatic_config_done = True
        self.refresh_discovery()

        if rediscover:
            fleet_before = len(self.discovered)
            await self.rediscover()
            if len(self.discovered) > fleet_before:
                # automatic_config() below gates each discovery key on every managed inverter having
                # published it, and the adopted inverter has not been published yet this cycle. Without
                # this every such gate fails on the re-run and the key is handed back to apps.yaml for
                # the whole fleet, with nothing to re-run it once the next poll does publish.
                await self.publish_data()

        # Re-runs when the fleet has grown. Deliberately not when it shrinks: self.discovered is
        # append-only, because dropping an inverter that stopped answering would rebuild Predbat's
        # inverter list for a smaller fleet and leave a real battery uncontrolled at whatever
        # settings it last had. Leaving it in makes Inverter.__init__ fail visibly instead.
        if self.discovered != self.configured_for:
            await self.automatic_config()
            self.configured_for = list(self.discovered)
            self.automatic_config_done = True

        # After automatic_config(), so an EMS it has just bound is seen as driven. Only on a poll, and only for an endpoint
        # that answered it: an older snapshot may no longer be what the EMS holds.
        if polled:
            for n in sorted(self.last_answered):
                await self._hold_ems_slots(n)

        # Deliberately still True: a failed poll should not tear the component down and restart it
        # over a transient blip. Withholding the timestamp lets ComponentManager's staleness check
        # mark it not-alive once the failure persists.
        if self.poll_healthy:
            self.update_success_timestamp()
        return True

    async def rediscover(self):
        """Re-probe endpoints that have never answered, adopting any inverter that has appeared."""
        for n in range(len(self.rest)):
            if n in self.discovered:
                continue
            rest = self.rest[n]
            # A single cheap GET, unlike startup discovery: read_data()'s 20s/40s retry ladder is
            # there for a GivTCP that might merely be booting, and spending ~100s on a placeholder
            # URL that will never answer would outlast the poll interval this runs on.
            data = await rest.read_data("readData", False)
            if not data:
                continue
            rest.inverter.rest_data = data
            # It answered this cycle, so its record is online from the first report that carries it
            self.last_answered.add(n)
            # The order of self.discovered carries no meaning: automatic_config() fills Predbat
            # inverter n from REST endpoint n whatever order the endpoints answered in (#5209).
            self.discovered.append(n)
            self.identified.add(n)
            self.log(
                "GivTCP: inverter {} at {} answered on re-probe - GivTCP version {}, firmware {}, serial {} - now managing {} inverter(s)".format(
                    n, rest.inverter.rest_api, rest.givtcp_version, rest.firmware_version, rest.serial_number, len(self.discovered)
                )
            )

    def _entity_id(self, domain, n, control):
        return "{}.{}_givtcp_{}_{}".format(domain, self.prefix, n, control)

    def _attributes(self, n, control):
        """
        The published attributes for one entity of inverter n: the shared table's, plus its name.

        Always a fresh copy. GIVTCP_CONTROLS/GIVTCP_SENSORS are module constants shared by every
        inverter in the fleet, so writing the per-inverter friendly name (or the per-inverter min
        and max that the rate and reserve entities go on to set) into one would hand every other
        inverter whichever value published last.
        """
        attributes = dict(GIVTCP_CONTROLS[control][2] if control in GIVTCP_CONTROLS else GIVTCP_SENSORS[control])
        attributes["friendly_name"] = "GivTCP {} {}".format(n, GIVTCP_FRIENDLY_NAMES[control])
        return attributes

    def _rate_attributes(self, n, control, max_rate):
        """
        The published attributes of endpoint n's charge_rate or discharge_rate: max is max_rate, the battery's real
        maximum, not the generic ceiling in GIVTCP_CONTROLS. Inverter.__init__ derives battery_rate_max_raw for a GE
        inverter from exactly this attribute, so the generic value would tell it the battery can take 20kW.

        With no max_rate there is no max at all: an absent attribute falls back to Inverter's own 2600W default (ha.py
        get_state returns the caller's default for a missing attribute), which is what main did when REST reported no rate.
        """
        attributes = self._attributes(n, control)
        if max_rate:
            attributes["max"] = max_rate
        else:
            attributes.pop("max", None)
        return attributes

    def _reserve_attributes(self, n, slot):
        """
        The published attributes of endpoint n's reserve. Inverter clamps its reserve target to this entity's min/max
        (GH#4826) so it never asks for a value the device silently clamps and confirms, which would leave
        write_and_poll_value retrying forever - the reserve writes verify an exact match.

        4 is GE's practical floor rather than a bound discovered from GivTCP: nothing in a readData dump reports one.
        battery_discharge_min_power_reserve looks like a candidate but is the discharge floor *setting*, not a limit on
        it, so using it would pin reserve to wherever it already sits and stop it ever coming down.

        battery_min_soc is how a user states their battery goes lower (set_reserve_min allows 0), so it lowers the
        advertised minimum. It never raises it: keeping a target above a policy floor is Inverter's own reserve_percent
        job, and duplicating that here would put the same rule in two places that can disagree.

        slot is the Predbat inverter slot battery_min_soc is read at (an inverter passes n, as before discovery; an EMS its
        own slot, _ems_slot()), or None for no lowering.
        """
        attributes = self._attributes(n, "reserve")
        battery_min_soc = self.get_arg("battery_min_soc", default=None, index=slot) if slot is not None else None
        if battery_min_soc is not None:
            try:
                attributes["min"] = min(attributes["min"], int(float(battery_min_soc)))
            except (ValueError, TypeError):
                pass
        return attributes

    async def publish_data(self):
        """Publish current status as HA entities for every configured inverter."""
        for n, rest in enumerate(self.rest):
            # Each inverter is published independently: publish_data walks the fleet in order,
            # so anything raising part-way through one inverter would otherwise leave every later
            # one with nothing published at all this cycle. Naming the inverter matters too - the
            # bare exception reaching ComponentBase.start() says nothing about which it was.
            try:
                if not rest.inverter.rest_data:
                    continue
                published = self.published_discovery.setdefault(n, set())
                # Once per endpoint per pass. The readers below call inverter_details() again,
                # and a warning inside the reader would be repeated for every one of them.
                # A non-empty snapshot that still does not identify a details block used to
                # leave the previous inverter_time entity where it was, so Inverter kept
                # comparing a stale clock. Unavailable clears that reading. It is recorded in
                # published_discovery only when a real clock was seen first: an endpoint that
                # has never supplied one must not gain the capability from the placeholder.
                # A block that resolves but carries no usable Invertor_Time (absent, null, or a
                # truthy non-dict from the serial-named path) leaves the clock just as stale, so the
                # unavailable publish below keys on the clock itself, not on the block resolving.
                inverter_details = rest.inverter_details()
                inverter_time = inverter_details.get("Invertor_Time") if isinstance(inverter_details, dict) else None
                if not inverter_details:
                    self.log("Warn: GivTCP: inverter {} at {} - REST data lacked identifiable inverter details".format(n, rest.inverter.rest_api))
                elif not inverter_time:
                    self.log("Warn: GivTCP: inverter {} at {} - inverter details carried no usable Invertor_Time".format(n, rest.inverter.rest_api))

                # A GivEnergy EMS reports a different shape from an inverter, and has only some of its controls (#6497)
                if rest.is_ems():
                    await self._publish_ems(n, rest, published)
                    continue

                # The rate entities carry the inverter's real maximum rate as their "max" attribute, not
                # the generic ceiling in GIVTCP_CONTROLS. Inverter.__init__ derives battery_rate_max_raw
                # for a GE inverter from exactly this attribute, so publishing the generic value would
                # tell it the battery can take 20kW.
                max_battery_rate = rest.max_battery_rate()
                charge_rate_attributes = self._rate_attributes(n, "charge_rate", max_battery_rate)
                discharge_rate_attributes = self._rate_attributes(n, "discharge_rate", max_battery_rate)

                self.dashboard_item(self._entity_id("number", n, "charge_rate"), state=rest.inverter.rest_data.get("Control", {}).get("Battery_Charge_Rate", 0), attributes=charge_rate_attributes, app="givtcp")
                self.dashboard_item(self._entity_id("number", n, "discharge_rate"), state=rest.inverter.rest_data.get("Control", {}).get("Battery_Discharge_Rate", 0), attributes=discharge_rate_attributes, app="givtcp")
                target_soc = rest.target_soc
                if target_soc is not None:
                    self.dashboard_item(self._entity_id("number", n, "charge_limit"), state=target_soc, attributes=self._attributes(n, "charge_limit"), app="givtcp")
                self.dashboard_item(self._entity_id("number", n, "reserve"), state=rest.inverter.rest_data.get("Control", {}).get("Battery_Power_Reserve", 0), attributes=self._reserve_attributes(n, n), app="givtcp")
                # An unsupported model gets no entity at all - see DISCHARGE_TARGET_UNSUPPORTED_MODELS.
                # Publishing one would restart the every-cycle rewrite loop of #4517, because the write
                # reports success and then silently fails to persist.
                inverter_model = rest.inverter.rest_data.get("raw", {}).get("invertor", {}).get("model", "")
                model_unsupported = discharge_target_unsupported(rest)
                if not rest.rest_v3:
                    # v2 has no /setDischargeTarget - see GIVTCP_AUTO_CONFIG_DISCHARGE_TARGET_KEYS
                    pass
                elif model_unsupported:
                    if not self.discharge_target_warned.get(n):
                        self.log("Info: GivTCP: inverter {} is {}, which has no working discharge target register - export target will not be written".format(n, rest.inverter_type() or inverter_model))
                        self.discharge_target_warned[n] = True
                else:
                    discharge_target = rest.read_discharge_target()
                    if discharge_target is not None:
                        self.dashboard_item(self._entity_id("number", n, "discharge_target_soc"), state=discharge_target, attributes=self._attributes(n, "discharge_target_soc"), app="givtcp")

                # Only when GivTCP reports it: see GivTCPRest.charge_target_enabled
                charge_target_enabled = rest.charge_target_enabled
                if charge_target_enabled is not None:
                    self.dashboard_item(self._entity_id("switch", n, "charge_limit_enable"), state="on" if charge_target_enabled else "off", attributes=self._attributes(n, "charge_limit_enable"), app="givtcp")
                # Only when GivTCP reports them: an unknown published as "off" would tell Predbat the
                # schedule is disabled and have it write to turn it back on.
                charge_enable_time = rest.charge_enable_time
                if charge_enable_time is not None:
                    self.dashboard_item(self._entity_id("switch", n, "scheduled_charge_enable"), state="on" if charge_enable_time else "off", attributes=self._attributes(n, "scheduled_charge_enable"), app="givtcp")
                    published.add("scheduled_charge_enable")
                discharge_enable_time = rest.discharge_enable_time
                if discharge_enable_time is not None:
                    self.dashboard_item(self._entity_id("switch", n, "scheduled_discharge_enable"), state="on" if discharge_enable_time else "off", attributes=self._attributes(n, "scheduled_discharge_enable"), app="givtcp")
                    published.add("scheduled_discharge_enable")

                control = rest.inverter.rest_data.get("Control", {})
                self.dashboard_item(self._entity_id("select", n, "inverter_mode"), state=control.get("Mode", "Eco"), attributes=self._attributes(n, "inverter_mode"), app="givtcp")

                # v3 only, and only when the inverter actually has the register - see
                # GIVTCP_AUTO_CONFIG_PAUSE_MODE_KEYS. Publishing a fallback for a register GivTCP never
                # reported made a control that does not exist look real to Predbat.
                if rest.rest_v3 and rest.pause_mode_supported:
                    self.dashboard_item(self._entity_id("select", n, "pause_mode"), state=control["Battery_pause_mode"], attributes=self._attributes(n, "pause_mode"), app="givtcp")

                timeslots = rest.inverter.rest_data.get("Timeslots", {})
                if rest.rest_v3 and rest.pause_slots_supported:
                    self.dashboard_item(self._entity_id("select", n, "pause_start_time"), state=timeslots["Battery_pause_start_time_slot"], attributes=self._attributes(n, "pause_start_time"), app="givtcp")
                    self.dashboard_item(self._entity_id("select", n, "pause_end_time"), state=timeslots["Battery_pause_end_time_slot"], attributes=self._attributes(n, "pause_end_time"), app="givtcp")

                self.dashboard_item(self._entity_id("select", n, "charge_start_time"), state=timeslots.get("Charge_start_time_slot_1", "00:00:00"), attributes=self._attributes(n, "charge_start_time"), app="givtcp")
                self.dashboard_item(self._entity_id("select", n, "charge_end_time"), state=timeslots.get("Charge_end_time_slot_1", "00:00:00"), attributes=self._attributes(n, "charge_end_time"), app="givtcp")
                self.dashboard_item(self._entity_id("select", n, "discharge_start_time"), state=timeslots.get("Discharge_start_time_slot_1", "00:00:00"), attributes=self._attributes(n, "discharge_start_time"), app="givtcp")
                self.dashboard_item(self._entity_id("select", n, "discharge_end_time"), state=timeslots.get("Discharge_end_time_slot_1", "00:00:00"), attributes=self._attributes(n, "discharge_end_time"), app="givtcp")

                self._publish_identity(n, rest)

                soc_kwh = rest.soc_kwh
                if soc_kwh is not None:
                    self.dashboard_item(self._entity_id("sensor", n, "soc_kw"), state=soc_kwh, attributes=self._attributes(n, "soc_kw"), app="givtcp")
                soc_percent = rest.inverter.rest_data.get("Power", {}).get("Power", {}).get("SOC", None)
                if soc_percent is not None:
                    self.dashboard_item(self._entity_id("sensor", n, "soc_percent"), state=soc_percent, attributes=self._attributes(n, "soc_percent"), app="givtcp")

                # Discovery values - see GIVTCP_AUTO_CONFIG_DISCOVERY_KEYS. Each is only published when
                # GivTCP actually reports it, so a missing one falls back to the user's own apps.yaml
                # value rather than being published as a zero that would look authoritative.
                #
                # soc_max carries the design capacity - Battery_Capacity_kWh already is that, the same
                # figure raw.invertor.battery_nominal_capacity gives in Ah - and battery health is
                # expressed separately through battery_scaling, matching GE Cloud (battery_size +
                # battery_dod_soh). Inverter computes soc_max = nominal_capacity * battery_scaling and
                # measures degradation against nominal_capacity, so the design figure has to stay here
                # and the derate has to live in the scaling.
                design_capacity = rest.battery_capacity_kwh() or rest.nominal_capacity()

                # Real state of health, from the per-module Battery_Capacity vs Battery_Design_Capacity
                # the BMS reports. Predbat has never used these for GivTCP: battery_scaling stayed at
                # the user's manual value and degradation was left for battery_scaling_auto to infer
                # from history.
                soh = rest.battery_soh()

                if soh is not None and self.get_arg("battery_capacity_nominal", default=False):
                    # main's expert switch meant "size the battery from the nameplate". Suppressing the
                    # health derate is what that means once health is a separate factor.
                    self.log("Info: GivTCP: inverter {} battery_capacity_nominal is set - using the full design capacity and ignoring the reported state of health {}".format(n, soh))
                    soh = 1.0

                for key, field in GIVTCP_ENERGY_TODAY_FIELDS.items():
                    value = rest.energy_reading("Today", field)
                    if value is not None:
                        self.dashboard_item(self._entity_id("sensor", n, key), state=value, attributes=self._attributes(n, key), app="givtcp")
                        published.add(key)

                # Not added to `published`: nothing auto-configures these, so there is no key whose
                # claim depends on whether they made it out.
                for key, (period, field) in GIVTCP_ENERGY_EXTRA_FIELDS.items():
                    value = rest.energy_reading(period, field)
                    if value is not None:
                        self.dashboard_item(self._entity_id("sensor", n, key), state=value, attributes=self._attributes(n, key), app="givtcp")

                soc_max = design_capacity
                if soc_max:
                    self.dashboard_item(self._entity_id("sensor", n, "soc_max"), state=soc_max, attributes=self._attributes(n, "soc_max"), app="givtcp")
                    published.add("soc_max")

                # GivTCP reports no depth of discharge anywhere in a full /readData dump. It comes from
                # givtcp_battery_dod when set, else from the model where that implies one (a directly
                # connected All-in-One reports its gross capacity), else 1.0. Inverter applies one
                # scaling factor, so the combined product is what battery_scaling points at. Published
                # when either factor is actually known; an unknown health counts as 1.0 in the product.
                model_dod = rest.model_depth_of_discharge()
                if soh is not None or model_dod is not None:
                    user_dod = self.get_arg("givtcp_battery_dod", default=None, index=n)
                    dod = float(user_dod) if user_dod is not None else (model_dod if model_dod is not None else 1.0)
                    if soh is not None:
                        self.dashboard_item(self._entity_id("sensor", n, "battery_soh"), state=soh, attributes=self._attributes(n, "battery_soh"), app="givtcp")
                    self.dashboard_item(self._entity_id("sensor", n, "battery_dod"), state=dod, attributes=self._attributes(n, "battery_dod"), app="givtcp")
                    self.dashboard_item(self._entity_id("sensor", n, "battery_dod_soh"), state=dp4((soh if soh is not None else 1.0) * dod), attributes=self._attributes(n, "battery_dod_soh"), app="givtcp")

                battery_temperature = rest.battery_temperature()
                if battery_temperature is not None:
                    self.dashboard_item(self._entity_id("sensor", n, "battery_temperature"), state=battery_temperature, attributes=self._attributes(n, "battery_temperature"), app="givtcp")
                    published.add("battery_temperature")

                if inverter_time:
                    self.dashboard_item(self._entity_id("sensor", n, "inverter_time"), state=inverter_time, attributes=self._attributes(n, "inverter_time"), app="givtcp")
                    published.add("inverter_time")
                elif "inverter_time" in published:
                    self.dashboard_item(self._entity_id("sensor", n, "inverter_time"), state="unavailable", attributes=self._attributes(n, "inverter_time"), app="givtcp")

                if max_battery_rate:
                    self.dashboard_item(self._entity_id("sensor", n, "battery_rate_max"), state=max_battery_rate, attributes=self._attributes(n, "battery_rate_max"), app="givtcp")

                max_inverter_rate = rest.max_inverter_rate()
                if max_inverter_rate:
                    self.dashboard_item(self._entity_id("sensor", n, "inverter_limit"), state=max_inverter_rate, attributes=self._attributes(n, "inverter_limit"), app="givtcp")
                    published.add("inverter_limit")

                # A 0 register means no limit is set, not a zero-export site (#6819): published as
                # EXPORT_LIMIT_DEFAULT_W, as the gateway publishes the hub's 0, since Predbat reads 0 as "no export"
                export_limit = rest.export_limit()
                if export_limit is not None:
                    if not export_limit:
                        export_limit = int(EXPORT_LIMIT_DEFAULT_W)
                        if n not in self.export_limit_zero_noted and self.apps_yaml_value("export_limit") is None:
                            self.export_limit_zero_noted.add(n)
                            # export_limit takes one entry per inverter, so a bare 0 is rejected on a fleet of two or more
                            zeros = ", ".join(["0"] * max(self._configured_num_inverters(), len(self.rest), 1))
                            self.log("Info: GivTCP: inverter {} reports an export limit of 0, which Predbat reads as no limit; if your site may not export, set export_limit: [{}] in apps.yaml, one 0 per inverter".format(n, zeros))
                    self.dashboard_item(self._entity_id("sensor", n, "export_limit"), state=export_limit, attributes=self._attributes(n, "export_limit"), app="givtcp")
                    published.add("export_limit")

                # Always published, unlike the values above: "not calibrating" is a real answer that
                # Predbat needs, and an absent entity would be indistinguishable from one
                self.dashboard_item(self._entity_id("sensor", n, "battery_calibration"), state="on" if rest.in_calibration() else "off", attributes=self._attributes(n, "battery_calibration"), app="givtcp")
                published.add("battery_calibration")

                power = rest.power_readings()
                if power:
                    self.dashboard_item(self._entity_id("sensor", n, "battery_power"), state=power["battery_power"], attributes=self._attributes(n, "battery_power"), app="givtcp")
                    self.dashboard_item(self._entity_id("sensor", n, "pv_power"), state=power["pv_power"], attributes=self._attributes(n, "pv_power"), app="givtcp")
                    self.dashboard_item(self._entity_id("sensor", n, "grid_power"), state=power["grid_power"], attributes=self._attributes(n, "grid_power"), app="givtcp")
                    self.dashboard_item(self._entity_id("sensor", n, "load_power"), state=power["load_power"], attributes=self._attributes(n, "load_power"), app="givtcp")
                    if power["battery_voltage"] is not None:
                        self.dashboard_item(self._entity_id("sensor", n, "battery_voltage"), state=power["battery_voltage"], attributes=self._attributes(n, "battery_voltage"), app="givtcp")
                        published.add("battery_voltage")
            except Exception as e:
                self.log("Warn: GivTCP: failed to publish inverter {} at {}: {}".format(n, rest.inverter.rest_api, e))
                self.non_fatal_error_occurred()

    def _publish_identity(self, n, rest):
        """
        Publish endpoint n's GivTCP version, firmware and serial number.

        Always published (never withheld on "Unknown") - a missing entity and an unknown version are different states,
        and the latter is the useful one to see.
        """
        self.dashboard_item(self._entity_id("sensor", n, "givtcp_version"), state=rest.givtcp_version, attributes=self._attributes(n, "givtcp_version"), app="givtcp")
        self.dashboard_item(self._entity_id("sensor", n, "firmware_version"), state=rest.firmware_version, attributes=self._attributes(n, "firmware_version"), app="givtcp")
        self.dashboard_item(self._entity_id("sensor", n, "serial_number"), state=rest.serial_number, attributes=self._attributes(n, "serial_number"), app="givtcp")

    async def _publish_ems(self, n, rest, published):
        """
        Publish a GivEnergy EMS endpoint's entities (#6497), adding the discovery keys published to published.

        The EMS's charge slot 1 window and target and its export slot 1, each only
        when GivTCP reports it; the reserve (discharge slot 1's target); the rates the component holds itself
        (GIVTCP_EMS_HELD_RATES); the site's
        remaining charge, power and energy; and load_today, which the EMS does not report, derived from its daily counters
        (ems_load_step()). An inverter's other controls - mode, pause, schedule switches - are not published: the EMS has
        none of them.
        """
        rest_data = rest.inverter.rest_data
        timeslots = rest_data.get("Timeslots", {})
        for control, key in GIVTCP_EMS_TIMESLOTS.items():
            if timeslots.get(key) is not None:
                self.dashboard_item(self._entity_id("select", n, control), state=timeslots[key], attributes=self._attributes(n, control), app="givtcp")
        target_soc = rest.ems_target_soc()
        if target_soc is not None:
            self.dashboard_item(self._entity_id("number", n, "charge_limit"), state=target_soc, attributes=self._attributes(n, "charge_limit"), app="givtcp")
        slot = self._ems_slot(n)
        reserve = rest.ems_reserve()
        if reserve is not None and not rest.ems_reserve_writable:
            # GivTCP before 3.6.12 cannot write it: the reserve is held here like the rates, so it is still the EMS's own
            # entity (not a battery inverter's) and no error every cycle, but nothing holds the battery at it
            if n not in self.ems_reserve_held_warned:
                self.ems_reserve_held_warned.add(n)
                self.log("Warn: GivTCP: GivTCP {} cannot set the GivEnergy EMS's reserve (needs 3.6.12 or later) - reserve hold and Freeze Charge will not take effect until it is upgraded".format(rest.givtcp_version))
            reserve = self.ems_held.get(n, {}).get("reserve", reserve)
        if reserve is not None:
            self.dashboard_item(self._entity_id("number", n, "reserve"), state=reserve, attributes=self._reserve_attributes(n, slot), app="givtcp")
        rate_max = self._ems_rate_max(slot)
        for control in GIVTCP_EMS_HELD_RATES:
            self._publish_ems_rate(n, control, rate_max)

        self._publish_identity(n, rest)

        soc_kwh = rest.ems_soc_kwh()
        if soc_kwh is not None:
            self.dashboard_item(self._entity_id("sensor", n, "soc_kw"), state=soc_kwh, attributes=self._attributes(n, "soc_kw"), app="givtcp")

        power = rest.ems_power_readings()
        if power:
            for key in ("battery_power", "pv_power", "grid_power", "load_power"):
                self.dashboard_item(self._entity_id("sensor", n, key), state=power[key], attributes=self._attributes(n, key), app="givtcp")

        for key, (period, field) in GIVTCP_EMS_ENERGY_FIELDS.items():
            value = rest.energy_reading(period, field)
            if value is not None:
                self.dashboard_item(self._entity_id("sensor", n, key), state=value, attributes=self._attributes(n, key), app="givtcp")
                if key in GIVTCP_ENERGY_TODAY_FIELDS:
                    published.add(key)

        counters = rest.ems_today_counters()
        if counters is not None:
            load = await self.ems_load_update(n, counters, self.now_utc_exact)
            self.dashboard_item(self._entity_id("sensor", n, "load_today"), state=load, attributes=self._attributes(n, "load_today"), app="givtcp")
            published.add("load_today")

        inverter_time = rest.inverter_time()
        if inverter_time:
            self.dashboard_item(self._entity_id("sensor", n, "inverter_time"), state=inverter_time, attributes=self._attributes(n, "inverter_time"), app="givtcp")
            published.add("inverter_time")

        export_limit = rest.export_limit()
        if export_limit is not None:
            self.dashboard_item(self._entity_id("sensor", n, "export_limit"), state=export_limit, attributes=self._attributes(n, "export_limit"), app="givtcp")
            published.add("export_limit")

    def _configured_value(self, key):
        """
        What is configured for key right now: the live args, or apps.yaml where nothing has set it.

        The live args are what a later get_arg() will actually read, so they are what "leave it
        alone" has to mean - they hold apps.yaml's own value until something replaces it, and an
        earlier component's automatic_config() where one has.
        """
        live = (getattr(self.base, "args", None) or {}).get(key)
        if live is not None:
            return live
        return (getattr(self.base, "args_from_apps_yaml", None) or {}).get(key)

    def _configured_num_inverters(self):
        """The largest fleet size already configured, by apps.yaml or by whatever has set it since, or 0."""
        largest = 0
        for value in ((getattr(self.base, "args", None) or {}).get("num_inverters"), (getattr(self.base, "args_from_apps_yaml", None) or {}).get("num_inverters")):
            try:
                largest = max(largest, int(value))
            except (TypeError, ValueError):
                continue
        return largest

    def _per_endpoint_values(self, key, make, fleet_size):
        """
        One value per Predbat inverter, where Predbat inverter n is always REST endpoint n.

        A discovered endpoint's slot gets make(n). Every other slot keeps whatever is already
        configured for it. Filling the slots positionally from self.discovered instead meant an
        endpoint that was down at startup shifted every later inverter's entities down one slot,
        while per-inverter settings that are not auto-configured (inverter_limit_charge and the
        like) stayed where they were - one physical inverter then got driven by two Predbat
        inverters and another by none, and adopting the late endpoint on re-probe turned the shift
        into a rotation (#5209).

        Past the last discovered endpoint the rest of the fleet is configured some other way, and
        replacing the whole list with only this component's entities left those inverters pointing
        at nothing (#5029). A scalar value applies to every index, so it is broadcast rather than
        dropped; a configured list shorter than the fleet is left short there rather than padded
        with a made-up entry - Inverter fills its own dummies in for the keys that need one, and
        inventing a type or an entity for an inverter that is not ours is how it ends up mis-driven.
        A slot below the last discovered endpoint cannot be left out without renumbering everything
        after it, and it is one of our own endpoints that has not answered yet, so where nothing is
        configured for it, it gets make(n) - what it will be once it does.
        """
        configured = self._configured_value(key)
        if configured is not None and not isinstance(configured, list):
            configured = [configured] * fleet_size
        last_discovered = max(self.discovered)
        values = []
        for n in range(fleet_size):
            if n in self.discovered:
                values.append(make(n))
            elif configured is not None and n < len(configured):
                values.append(configured[n])
            elif n < last_discovered:
                values.append(make(n))
            else:
                break
        return values

    async def automatic_config(self):
        """
        Hand this component's inverters to the discovery coordinator, which configures them from build_discovery()'s records.

        GivTCP never writes an inverter binding itself any more: it opts in to the coordinator, which binds the entities
        each record names, and check_automatic_config() compares that with _legacy_bindings(). givtcp_rest_power_ignore
        skips the power and voltage keys, and each energy total apps.yaml names (givtcp_user_total_keys()); export_limit keeps a value the user set in apps.yaml. With no
        coordinator (a bare base) it logs one warning and configures nothing.
        """
        if not self.automatic:
            self.log("Info: GivTCP: givtcp_automatic is off - publishing entities but leaving apps.yaml to you")
            return

        discovered = self.discovered
        if not discovered:
            self.log("Warn: GivTCP automatic_config: no inverters discovered, skipping configuration")
            return

        self.log("GivTCP: discovery configures the inverters from this component's report")
        for n in range(len(self.rest)):
            url = self.rest[n].inverter.rest_api
            if n not in discovered and n < max(discovered) and url not in self.unanswered_warned:
                self.unanswered_warned.add(url)
                self.log("Warn: GivTCP: no inverter has answered yet at {} - it is not configured until it answers".format(url))

        # An energy total apps.yaml names is the user's whole total, never padded per inverter (#6562)
        skip_settings = givtcp_user_total_keys(getattr(self.base, "args_from_apps_yaml", None))
        if any(self.get_arg("givtcp_rest_power_ignore", default=False, index=n) for n in discovered):
            self.log("Info: GivTCP: givtcp_rest_power_ignore is set - leaving power/voltage entities to your apps.yaml config")
            skip_settings += tuple(GIVTCP_AUTO_CONFIG_POWER_KEYS) + tuple(GIVTCP_AUTO_CONFIG_VOLTAGE_KEYS)

        reset_settings = GIVTCP_EMS_RESET_SETTINGS if any(self.rest[n].is_ems() for n in discovered) else ()
        if self.allow_automatic_config(skip_settings=skip_settings, keep_user_settings=givtcp_user_wins_keys(getattr(self.base, "args_from_apps_yaml", None)), include_pv_only=False, reset_settings=reset_settings):
            # The coordinator configures args when it has this component's report; file it now rather than at the next cycle
            self.refresh_discovery()
        elif not self.automatic_unavailable_warned:
            self.automatic_unavailable_warned = True
            self.log("Warn: GivTCP: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured")

        # Not gated on the claim: in a mixed fleet the key stays unclaimed, yet an inverter that does
        # report its limit can still show a hand-typed figure is stale
        self._note_export_limit_mismatch(claimed="export_limit" in self._legacy_bindings())

    def _legacy_bindings(self):
        """
        What the previous automatic configuration bound: {setting: value}, the value it wrote for each key it claimed. Pure - writes nothing, logs nothing.

        Kept only so check_automatic_config() can compare against it, as GE Cloud keeps its own; to be removed once
        discovery is trusted. The body is the one automatic_config() ran before discovery configured GivTCP: Predbat
        inverter n is REST endpoint n (#5209), the fleet only grows (#5029), and each capability-gated key is claimed
        only when every managed inverter supports it. A key it would not claim is absent. A
        givtcp_user_wins_keys() key was written with overwrite=False, so the user's apps.yaml value won;
        apply_givtcp_legacy_bindings() applies that rule. {} when nothing has been discovered.
        """
        discovered = self.discovered
        if not discovered:
            return {}

        # Predbat inverter n is REST endpoint n, so the fleet reaches at least the highest endpoint
        # that answered. It only ever grows here: an inverter this component cannot discover -
        # another vendor's, or one configured by hand - is still part of the fleet, so writing the
        # discovered count over a larger configured num_inverters dropped it from Predbat entirely
        # (#5029).
        n_covered = max(discovered) + 1
        n_inverters = max(n_covered, self._configured_num_inverters())
        bound = {"inverter_type": self._per_endpoint_values("inverter_type", lambda n: "GE", n_inverters), "num_inverters": n_inverters}

        keys = list(GIVTCP_AUTO_CONFIG_KEYS)

        # givtcp_rest_power_ignore is the documented opt-out for users whose GivTCP power readings
        # are wrong for their setup - typically multi-inverter systems using their own combined
        # power sensors (see docs/apps-yaml-inverter.md). Claiming those keys here would silently override
        # exactly the config they set it to protect. It is a per-inverter arg, but these keys are
        # written as one whole list, so any inverter opting out leaves all of them to the user.
        if not any(self.get_arg("givtcp_rest_power_ignore", default=False, index=n) for n in discovered):
            keys += GIVTCP_AUTO_CONFIG_POWER_KEYS
            if all("battery_voltage" in self.published_discovery.get(n, set()) for n in discovered):
                keys += GIVTCP_AUTO_CONFIG_VOLTAGE_KEYS

        # Discovery keys are claimed per key, and only where every managed inverter actually
        # published that sensor. Claiming one that was never published leaves the arg pointing at a
        # non-existent entity, so get_arg falls through to its own default rather than to the user's
        # apps.yaml value - for soc_max that default is 0.0, which walks Inverter all the way to its
        # "using 8 kWh default ... you must set soc_max in apps.yaml" fallback, advice the user may
        # well have already followed before auto-config overwrote it.
        for key in GIVTCP_AUTO_CONFIG_DISCOVERY_KEYS + GIVTCP_AUTO_CONFIG_SCHEDULE_KEYS:
            if all(key in self.published_discovery.get(n, set()) for n in discovered):
                keys.append(key)

        # battery_temperature_history has to follow battery_temperature. The forward temperature
        # prediction is built from it, so a different sensor - typically the GivTCP template's
        # battery stack BMS sensor, which can read a flat 0 - plans every charge at the charge curve's
        # coldest rate while the live reading is warm (#6193). One site-wide entity, from the lowest
        # endpoint that answered: the first-device rule GE Cloud and SolaX use (discovery spec D15).
        if "battery_temperature" in keys:
            keys.append("battery_temperature_history")

        if all(self.rest[n].battery_soh() is not None or self.rest[n].model_depth_of_discharge() is not None for n in discovered):
            keys += GIVTCP_AUTO_CONFIG_SCALING_KEYS

        if all(self.rest[n].charge_target_enabled is not None for n in discovered):
            keys += GIVTCP_AUTO_CONFIG_CHARGE_ENABLE_KEYS

        if all(self.rest[n].rest_v3 and not discharge_target_unsupported(self.rest[n]) for n in discovered):
            keys += GIVTCP_AUTO_CONFIG_DISCHARGE_TARGET_KEYS

        if all(self.rest[n].rest_v3 for n in discovered):
            if all(self.rest[n].pause_mode_supported for n in discovered):
                keys += GIVTCP_AUTO_CONFIG_PAUSE_MODE_KEYS

            if all(self.rest[n].pause_slots_supported for n in discovered):
                keys += GIVTCP_AUTO_CONFIG_PAUSE_SLOT_KEYS

        for key in keys:
            domain, _, _ = GIVTCP_CONTROLS.get(key, (None, None, None))
            domain = domain or "sensor"
            if key == "battery_scaling":
                bound[key] = self._per_endpoint_values(key, lambda n: self._entity_id("sensor", n, "battery_dod_soh"), n_inverters)
                continue
            if key == "battery_temperature_history":
                # Read as history, but unlike the energy totals the user's sensor does not win: the
                # prediction looks back only 24 hours and holds the current temperature flat until
                # history builds, so repointing it costs at most a day of trend, not the plan.
                bound[key] = self._entity_id("sensor", min(discovered), "battery_temperature")
                continue
            # Indexed by REST endpoint, not by position: _parse_entity feeds self.rest[n] on every
            # write, so renumbering would route the surviving inverter's writes at a dead client.
            #
            # overwrite=False on the history-bearing energy totals leaves a sensor the user named
            # themselves in place, so its recorded history survives - set_arg_auto still fills the
            # key in when they named nothing.
            bound[key] = self._per_endpoint_values(key, lambda n, domain=domain, key=key: self._entity_id(domain, n, key), n_inverters)

        return bound

    def check_automatic_config(self, slots):
        """
        Compare _legacy_bindings() with live args for the slots discovery gave this component's inverters; log and return one line per unexpected difference.

        Called by the coordinator after a configure pass that wrote one of this component's slots. Each discovered endpoint
        n is found by its device_id in discovery_slot_map() (slots, the coordinator's per-record list, is accepted for the
        interface and not needed). An endpoint with no slot that is on the coordinator's standby list or is a Gateway that
        cannot be driven is skipped (the coordinator and build_discovery() already say why); any other is one Warn line.
        Legacy entry n is compared with args at that slot; SUMMED_SETTINGS as an ordered subsequence, a grid-CT total
        (GIVTCP_SITE_TOTAL_KEYS) only for its _site_total_source() endpoint; scalars and
        SITE_SETTINGS directly; num_inverters not at all; a skipped setting never. A difference on a
        GIVTCP_KNOWN_DIFFERENCES key, or on a user-wins key where apps.yaml gives the slot a value, is an Info line with
        its reason; any other is a Warn line, returned. Each distinct line is logged once per process.

        Threading contract, as GE Cloud's: synchronous, no I/O, takes no lock of its own (discovery_standby() reads the
        coordinator's bindings briefly under its lock, in the coordinator's documented order), never calls refresh_discovery() or
        allow_automatic_config(), changes no configuration and no health, and never raises - a failure is one Info
        line and gives [].
        """
        try:
            self._check_ems_soc_max()
        except Exception as e:
            self._log_check_once("Info: GivTCP: could not check the GivEnergy EMS's soc_max: {}".format(e))
        try:
            return self._check_automatic_config()
        except Exception as e:
            self._log_check_once("Info: GivTCP: could not compare the discovery configuration with the previous automatic configuration: {}".format(e))
            return []

    def _check_ems_soc_max(self):
        """
        Log, and return, one Warn line for each EMS slot whose soc_max is a battery inverter's own capacity sensor (#6497).

        The EMS reports no battery size, so its slot keeps the user's soc_max; an apps.yaml from the GivTCP template before
        #6651 points that at the first battery inverter's sensor.givtcp_<serial>_battery_capacity_kwh, while soc_kw is
        the charge across all of them. Only that exact entity is flagged, so a user's own total named after an inverter is not.
        Not a difference from the previous automatic configuration, so check_automatic_config() does not return it.
        """
        warnings = []
        slot_of = self.discovery_slot_map()
        for n in sorted(self.discovered):
            rest = self.rest[n]
            slot = slot_of.get(self._device_id(n)) if rest.is_ems() else None
            value = slot_value(self.base.args.get("soc_max"), slot) if slot is not None else None
            if not isinstance(value, str):
                continue
            named = [serial for serial in rest.ems_battery_serials() if serial and re.fullmatch(r"sensor\.givtcp\d*_{}_battery_capacity_kwh".format(re.escape(str(serial).lower())), value.lower())]
            if named:
                line = "Warn: GivTCP: soc_max for the GivEnergy EMS (inverter {}) is {}, battery inverter {}'s alone - set it to the total of all the batteries behind the EMS".format(slot, value, named[0])
                warnings.append(line)
                self._log_check_once(line)
        return warnings

    def _log_check_once(self, line):
        """Log one check_automatic_config() line the first time it is seen in this process."""
        if line not in self.automatic_check_logged:
            self.automatic_check_logged.add(line)
            self.log(line)

    def _check_automatic_config(self):
        """The body of check_automatic_config(), which catches anything it raises."""
        legacy = self._legacy_bindings()
        if not legacy:
            return []
        slot_of = self.discovery_slot_map()
        standby = {entry.get("device_id") for entry in self.discovery_standby()}
        not_driven = {self._device_id(n) for n in self.discovered if self._gateway_not_driven(n)}
        skipped = set(GIVTCP_AUTO_CONFIG_POWER_KEYS) | set(GIVTCP_AUTO_CONFIG_VOLTAGE_KEYS) if any(self.get_arg("givtcp_rest_power_ignore", default=False, index=n) for n in self.discovered) else set()
        skipped |= set(givtcp_user_total_keys(getattr(self.base, "args_from_apps_yaml", None)))
        args = self.base.args
        warnings = []
        known = []
        slots = {}
        # An inverter another source configures (standby) is not compared, and while any is, neither are the site totals
        # and site settings it would have fed: the source driving it binds those (as GE Cloud's checker does). Nor is an
        # EMS (#6497): the previous automatic configuration drove one as an inverter, so it would only flag what
        # discovery now builds for it - and the EMS binds the site's totals in place of the inverters behind it.
        ems = {n for n in self.discovered if self.rest[n].is_ems()}
        any_standby = bool(ems) or any(self._device_id(n) in standby for n in self.discovered)
        for n in sorted(self.discovered):
            if n in ems:
                continue
            device_id = self._device_id(n)
            slot = slot_of.get(device_id)
            if slot is None:
                if device_id not in standby and device_id not in not_driven:
                    line = "Warn: GivTCP: discovery gave inverter {} ({}) no slot, the previous automatic configuration would configure it".format(n, self.rest[n].inverter.rest_api)
                    warnings.append(line)
                    self._log_check_once(line)
                continue
            slots[n] = slot

        def differs(setting, where, actual, expected, slot=None):
            """Classify and log one difference."""
            reason = GIVTCP_KNOWN_DIFFERENCES.get(setting)
            if reason is None and setting in GIVTCP_RECORD_DUMMIED_KEYS:
                reason = "inverter.py replaces it with a dummy for GE, so the discovery record leaves it out"
            user_value = self.apps_yaml_value(setting)
            # Kept where apps.yaml gives the slot a value, or one single value for every slot, as the coordinator keeps it
            if (
                reason is None
                and setting in givtcp_user_wins_keys(getattr(self.base, "args_from_apps_yaml", None))
                and slot is not None
                and (slot_value(user_value, slot) is not None or (user_value is not None and not isinstance(user_value, (list, tuple))))
            ):
                reason = "the user's apps.yaml value for the slot is kept"
            if reason is not None:
                known.append(setting)
                self._log_check_once("Info: GivTCP: discovery differs on {} ({}): {} is {}, the previous automatic configuration would set {}".format(setting, reason, where, actual, expected))
            else:
                line = "Warn: GivTCP: discovery set {} to {}, the previous automatic configuration would set {}".format(where, actual, expected)
                warnings.append(line)
                self._log_check_once(line)

        for setting, value in legacy.items():
            if setting == "num_inverters" or setting in skipped:
                continue
            live = args.get(setting)
            if any_standby and (setting in SITE_SETTINGS or setting in SUMMED_SETTINGS or not isinstance(value, list)):
                continue
            if setting in SITE_SETTINGS or not isinstance(value, list):
                if live != value:
                    differs(setting, setting, live, value)
            elif setting in SUMMED_SETTINGS:
                # A grid-CT total comes from one inverter now, where the previous configuration summed every inverter's (#6562)
                counted = [self._site_total_source(setting)] if setting in GIVTCP_SITE_TOTAL_KEYS else sorted(slots)
                expected = [slot_value(value, n) for n in counted if n in slots and slot_value(value, n) is not None]
                entries = iter(live if isinstance(live, (list, tuple)) else ([] if live is None else [live]))
                # A subsequence: each legacy entry for a configured endpoint is found, in order, in what is left of the live list
                if not all(any(entry == candidate for candidate in entries) for entry in expected):
                    differs(setting, setting, live, value, slot=min(slots.values()) if slots else None)
            else:
                for n, slot in sorted(slots.items()):
                    expected = slot_value(value, n)
                    if slot_value(live, slot) != expected:
                        differs(setting, "{}[{}]".format(setting, slot), slot_value(live, slot), expected, slot=slot)

        if not warnings:
            self._log_check_once("GivTCP: discovery configuration matches the previous automatic configuration{}".format(" apart from {} known difference(s)".format(len(set(known))) if known else ""))
        return warnings

    def _note_export_limit_mismatch(self, claimed):
        """
        Say, once per inverter and value pair, when a numeric apps.yaml export_limit differs from the inverter's own.

        The apps.yaml value wins (GIVTCP_AUTO_CONFIG_USER_WINS_KEYS), so a limit changed on the
        inverter would otherwise go unnoticed behind an old hand-typed one. A sensor reference in
        apps.yaml is left alone - it is the user's chosen source, not a stale figure.

        Each inverter is checked against its own reading, so a mixed fleet where only some report a
        limit is covered too. The advice follows the claim: when every inverter reports one, deleting
        the line hands the key to their own sensors; when not, deleting it would leave every inverter
        unlimited, so the note asks for the figure to be corrected instead.
        """
        raw = (getattr(self.base, "args_from_apps_yaml", None) or {}).get("export_limit")
        if raw is None:
            return
        for n in self.discovered:
            configured = raw[n] if isinstance(raw, list) and n < len(raw) else (None if isinstance(raw, list) else raw)
            try:
                configured = float(configured)
            except (ValueError, TypeError):
                continue
            reported = self.rest[n].export_limit()
            # A 0 register means no limit is set (#6819), so there is no figure to suggest in its place
            if not reported or reported == configured or (n, configured, reported, claimed) in self.export_limit_mismatch_noted:
                continue
            self.export_limit_mismatch_noted.add((n, configured, reported, claimed))
            if claimed:
                advice = "remove export_limit from apps.yaml to use the inverter's own limit"
            else:
                advice = "not every inverter reports its export limit, so set inverter {}'s apps.yaml entry to {:.0f} if the inverter's figure is right".format(n, reported)
            self.log("Info: GivTCP: apps.yaml sets export_limit to {:.0f}W for inverter {} but the inverter reports {:.0f}W - keeping your apps.yaml value; {}".format(configured, n, reported, advice))

    def _discovery_descriptor(self, n, name, domain, access, attrs, max_battery_rate):
        """
        One entity descriptor for the discovery catalogue, or None if this entity was never published.

        Checked against the state store (get_state_wrapper()) rather than against
        publish_data()'s own gating conditions a second time here: discharge_target_soc, the pause
        entities, charge_limit_enable, the two scheduled_*_enable switches and most of the
        discovery sensors are each conditional there on GivTCP version, register support or a
        non-None reading, and duplicating those conditions in this file's second half would
        eventually drift out of step with the first. publish_data() always runs earlier in the same
        run() cycle before this is called, so an entity's presence in the state store already IS
        the ground truth for whether it was actually published - no separate bookkeeping needed.

        Draws from the same attribute table publish_data() already turns into this entity's HA
        attributes, so a descriptor that IS produced can never disagree with what was published.
        charge_rate/discharge_rate get the per-device rate maximum from rest.max_battery_rate() in
        place of the generic ceiling, exactly as publish_data() does - or no "max" at all when
        GivTCP has not reported one, rather than a generic figure claiming a battery capability
        that may not exist.

        A time-of-day select's option list (charge/discharge/pause start and end time) is recorded
        as format="HH:MM:SS" rather than its 1440 discrete minute values: the catalogue's option
        container caps at 256 entries, so publishing the raw list would be silently truncated to
        "00:00:00".."04:15:00" - every afternoon and evening slot lost from the document. This
        matches the design's own convention for a time-valued select.
        """
        entity_id = self._entity_id(domain, n, name)
        if self.get_state_wrapper(entity_id) is None:
            return None
        descriptor = {"entity_id": entity_id, "domain": domain, "access": access}
        if "unit_of_measurement" in attrs:
            descriptor["unit"] = attrs["unit_of_measurement"]
        for field in ("device_class", "min", "max", "step"):
            if field in attrs:
                descriptor[field] = attrs[field]
        options = attrs.get("options")
        if options is GIVTCP_TIME_OPTIONS:
            descriptor["format"] = "HH:MM:SS"
        elif options:
            descriptor["options"] = options
        if name in ("charge_rate", "discharge_rate"):
            descriptor["step_percent_of_capacity"] = GIVTCP_RATE_STEP_PERCENT_OF_CAPACITY
            if max_battery_rate:
                descriptor["max"] = max_battery_rate
            else:
                descriptor.pop("max", None)
        return descriptor

    def _record_entities(self, n, max_battery_rate):
        """
        The discovery record's entity map for inverter n: each setting automatic_config() binds, keyed by that setting.

        Walks the same key lists automatic_config() does (GIVTCP_RECORD_KEYS) and forms each entity id
        with the same _entity_id() call, so the two cannot drift. A key is kept only when
        publish_data() actually published its entity for this inverter (see _discovery_descriptor).
        battery_scaling is bound to the combined battery_dod_soh sensor, exactly as automatic_config()
        binds it, and inverter_time carries the format its value is published in. The site-wide
        battery_temperature_history goes on the lowest discovered inverter's record only, whenever
        that inverter published battery_temperature - the same per-device rule as every other key.
        The grid-CT totals (GIVTCP_SITE_TOTAL_KEYS) go on one record only, the lowest driven inverter
        that published them (_site_total_source()), so they are not summed across inverters that share
        one CT (#6562).

        The record describes this device alone (spec D10 and D11). automatic_config()'s fleet-wide
        gates - a key claimed only when every discovered inverter published it or runs GivTCP v3 -
        and the user's givtcp_rest_power_ignore opt-out are not applied here; the coordinator that
        configures from records applies them.
        """
        if self.rest[n].is_ems():
            return self._ems_record_entities(n)
        entities = {}
        for key in GIVTCP_RECORD_KEYS:
            if key == "battery_scaling":
                descriptor = self._discovery_descriptor(n, "battery_dod_soh", "sensor", "r", GIVTCP_SENSORS["battery_dod_soh"], max_battery_rate)
            elif key in GIVTCP_CONTROLS:
                domain, _, attrs = GIVTCP_CONTROLS[key]
                descriptor = self._discovery_descriptor(n, key, domain, "rw", attrs, max_battery_rate)
            else:
                descriptor = self._discovery_descriptor(n, key, "sensor", "r", GIVTCP_SENSORS[key], max_battery_rate)
            if descriptor is None:
                continue
            if key == "inverter_time":
                descriptor["format"] = GIVTCP_INVERTER_TIME_FORMAT
            entities[key] = descriptor
        # Site-wide, so only the first device's record carries it (spec D15), bound as automatic_config() binds it
        if self.discovered and n == min(self.discovered) and "battery_temperature" in entities:
            entities["battery_temperature_history"] = dict(entities["battery_temperature"])
        # A grid-CT total is the site's, so only one inverter's record binds it (#6562)
        for key in GIVTCP_SITE_TOTAL_KEYS:
            if self._site_total_source(key) != n:
                entities.pop(key, None)
        return entities

    def _ems_slot(self, n):
        """
        EMS endpoint n's Predbat inverter slot, or None before discovery has given it one (or when discovery does not
        configure it). The REST endpoint index is not a slot: the battery inverters' own endpoints may come first.
        """
        return self.discovery_slot_map().get(self._device_id(n))

    def _ems_rate_max(self, slot):
        """
        The rate cap in W of an EMS's held charge and discharge rates: the user's battery_rate_max at slot, the EMS's
        Predbat slot (_ems_slot()), or None when none is set or slot is None. The EMS reports none, and Inverter reads the
        charge rate's max as the battery's.
        """
        if slot is None:
            return None
        rate_max = self.get_arg("battery_rate_max", default=None, index=slot, required_unit="W")
        try:
            return float(rate_max) if rate_max is not None and float(rate_max) > 0 else None
        except (TypeError, ValueError):
            return None

    def _publish_ems_rate(self, n, control, rate_max):
        """
        Publish EMS endpoint n's held charge_rate or discharge_rate: what Predbat last wrote, or rate_max (_ems_rate_max())
        before any write. Capped by rate_max when there is one; without one (the EMS has no slot yet, or no
        battery_rate_max is set) it starts at GIVTCP_EMS_DEFAULT_RATE_W and nothing is capped, so a write made before the
        slot is known is not read back as failed.
        """
        held = self.ems_held.get(n, {}).get(control)
        if rate_max:
            state = rate_max if held is None else min(held, rate_max)
        else:
            state = GIVTCP_EMS_DEFAULT_RATE_W if held is None else held
        self.dashboard_item(self._entity_id("number", n, control), state=state, attributes=self._rate_attributes(n, control, rate_max), app="givtcp")

    def _ems_record_entities(self, n):
        """
        The discovery record's entity map for EMS endpoint n: each setting bound to the control or sensor _publish_ems() published for it.

        The charge window and target bind the EMS charge slot 1, the export window (discharge_start/end_time) the
        export slot 1 and the reserve the discharge slot 1's target (GIVTCP_EMS_CONTROL_SETTINGS); the rates the
        component's held ones (GIVTCP_EMS_HELD_RATES); the site's readings the sensors of the same name
        (GIVTCP_EMS_SENSOR_SETTINGS). Only what was actually published is kept.
        """
        entities = {}
        for setting, control in GIVTCP_EMS_CONTROL_SETTINGS.items():
            domain, _, attrs = GIVTCP_CONTROLS[control]
            descriptor = self._discovery_descriptor(n, control, domain, "rw", attrs, None)
            if descriptor is not None:
                entities[setting] = descriptor
        rate_max = self._ems_rate_max(self._ems_slot(n))
        for control in GIVTCP_EMS_HELD_RATES:
            descriptor = self._discovery_descriptor(n, control, "number", "rw", GIVTCP_CONTROLS[control][2], rate_max)
            if descriptor is not None:
                # A held rate is stored as written, with no inverter register to quantise it (the GEE row has no step)
                descriptor.pop("step_percent_of_capacity", None)
                entities[control] = descriptor
        for setting in GIVTCP_EMS_SENSOR_SETTINGS:
            descriptor = self._discovery_descriptor(n, setting, "sensor", "r", GIVTCP_SENSORS[setting], None)
            if descriptor is None:
                continue
            if setting == "inverter_time":
                descriptor["format"] = GIVTCP_INVERTER_TIME_FORMAT
            entities[setting] = descriptor
        return entities

    def _ems_driven(self, n):
        """
        Whether Predbat is controlling the plant through EMS endpoint n: in charge of the charge or export window, not read
        only, and with a setting bound to one of the EMS's own controls, by discovery or by hand.
        """
        if not (self.charge_window_controlled or self.export_window_controlled):
            return False
        for setting, control in GIVTCP_EMS_CONTROL_SETTINGS.items():
            configured = self._configured_value(setting)
            if self._entity_id(GIVTCP_CONTROLS[control][0], n, control) in (configured if isinstance(configured, list) else [configured]):
                return True
        return False

    async def _hold_ems_slots(self, n):
        """
        While Predbat is controlling EMS endpoint n, hold the slots it does not drive (GIVTCP_EMS_HELD_SLOTS): discharge slot 1
        at 00:00-23:59, as GE Cloud does (repair_ems_baseline()), and charge, discharge and export slots 2 and 3 off.

        The plant cannot discharge outside discharge slot 1, so a shorter one - set by hand, or left by a Predbat before
        v10.0.1 that wrote it as an idle window - leaves the house on the grid. Predbat never uses it as a window, only its
        target as the reserve. The EMS runs a slot 2 or 3 that is set on its own schedule and to its own target, so it would
        charge from the grid or export against the plan. A charge slot goes off only while Predbat controls the charge window
        and an export slot only while it controls the export window: in Control charge mode it leaves export to the owner. The
        discharge slots go with either, as the reserve does, once discharge slot 1 spans the day, or the plant would be left
        no slot to discharge in.

        A slot GivTCP does not report is left alone. A write that does not land is held off for EMS_REPAIR_BACKOFF_SECONDS,
        doubling to EMS_REPAIR_BACKOFF_MAX_SECONDS, until the slot reads right. It also ends the poll's writes, as it has
        spent a whole retry ladder finding out; the slots after it are written on the next poll.
        """
        rest = self.rest[n]
        if not rest.is_ems() or not self._ems_driven(n):
            return
        controlled = {"charge": self.charge_window_controlled, "discharge": True, "export": self.export_window_controlled}
        holds = self.ems_slot_hold.setdefault(n, {})
        for (kind, slot), wanted in GIVTCP_EMS_HELD_SLOTS.items():
            # Read each time round, as every write brings a new snapshot
            slots = rest.ems_slots()
            window = slots.get((kind, slot))
            if window is None or not controlled[kind]:
                continue
            if window == wanted:
                holds.pop((kind, slot), None)
                continue
            hold = holds.get((kind, slot))
            if hold and self.now_utc_exact < hold["until"]:
                continue
            if kind == "discharge" and slot != 1 and slots.get(("discharge", 1)) != GIVTCP_EMS_HELD_SLOTS[("discharge", 1)]:
                continue
            self.log("GivTCP: Setting the GivEnergy EMS's {} slot {} (endpoint {}) to {}-{}, previous value was {}-{}".format(kind, slot, n, *wanted, *window))
            if await (rest.set_ems_discharge_slot1(*("{}:00".format(value) for value in wanted)) if slot == 1 else rest.clear_ems_slot(kind, slot)):
                holds.pop((kind, slot), None)
                continue
            seconds = min(hold["seconds"] * 2, EMS_REPAIR_BACKOFF_MAX_SECONDS) if hold else EMS_REPAIR_BACKOFF_SECONDS
            # From now, not from before the write, which spends its whole retry ladder finding out it failed
            holds[(kind, slot)] = {"until": self.now_utc_exact + timedelta(seconds=seconds), "seconds": seconds}
            reason = "the battery cannot discharge outside this slot" if slot == 1 else "the EMS runs this slot whatever Predbat's plan"
            self.log("Warn: GivTCP: could not set the GivEnergy EMS's {} slot {} (endpoint {}) to {}-{}, will try again in {} hour(s) - set it by hand, as {}".format(kind, slot, n, *wanted, seconds // 3600, reason))
            return

    def _site_total_source(self, key):
        """
        The endpoint whose counter binds grid-CT total key (GIVTCP_SITE_TOTAL_KEYS): the lowest driven one that published it, or None.

        Published is judged as _discovery_descriptor() judges it, by the entity's presence in the state store, so the
        source always has a descriptor to bind - never published_discovery, which only grows.
        """
        sources = [m for m in self.discovered if not self._gateway_not_driven(m) and self.get_state_wrapper(self._entity_id("sensor", m, key)) is not None]
        return min(sources) if sources else None

    def build_discovery(self):
        """
        Describe the discovered inverters for the discovery catalogue.

        One record per REST endpoint that actually answered discovery (self.discovered), never the
        full configured list - the shipped apps.yaml deliberately over-provisions givtcp_rest with
        placeholder URLs that were never adopted. device_id is "givtcp:{serial}", falling back to
        "givtcp:{rest_api}" when the inverter reports no serial - the same fallback identity
        publish_data()'s own identity entities would show as "Unknown".

        entities holds every setting automatic_config() binds for the inverter (_record_entities),
        only where publish_data() actually published the entity this run, so the catalogue never
        lists a control or sensor that does not exist in Home Assistant. capabilities is the GE
        inverter's behaviour (GIVTCP_CAPABILITIES). flags record the per-inverter probes: rest_v3
        (GivTCP v3, which the pause and export-target controls need) and reports_soh (battery state
        of health reported, one of the two factors battery_dod_soh combines; battery_scaling is bound when it or a
        model depth of discharge is known, so an All-in-One binds it without this flag). ratings use Predbat's setting names:
        soc_max (the design capacity in kWh, only as GivTCP reports it), battery_rate_max and
        inverter_limit (W). hybrid comes from the readable Invertor_Type (rest.inverter_type(), the model
        `info` reports) by GE Cloud's rule (utils.givenergy_model_is_hybrid), and is left out when GivTCP
        reports no type: raw.invertor.model is a numeric code on v3, so it is never read for this. The
        discovery coordinator sets inverter_hybrid from it; GivTCP never writes the switch itself.

        Reporting is independent of self.automatic: the catalogue records what hardware is
        physically there, not whether this component wired Predbat's apps.yaml to it - that
        distinction is what the report's own "automatic" flag is for, not a gate on reporting here.

        Every record is connection "local", online while its endpoint answered the last poll with data GivTCP read no more
        than ONLINE_MAX_AGE ago, and carries its givtcp_rest URL as hardware_ids.rest_url, which is how discovery
        recognises the apps.yaml slot naming that endpoint. A Gateway endpoint is composition "gateway" with the AIO
        serials GivTCP lists in serials, as GE Cloud reports a Gateway (GivTCP lists an AIO only once it has charged that
        day, so the list can be short). One that says it fronts a single AIO (Parallel_Total_AIO_Number 1) cannot control
        it, so it is reported with no inverter_type (never driven) and, when no endpoint here can be that AIO, one warning
        says to add the AIO's own endpoint. A Gateway that does not give its AIO count is driven as a Gateway.
        """
        inverters = []
        now = self.now_utc_exact
        endpoint_serials = {self._known_serial(n).casefold() for n in self.discovered if self._known_serial(n)}
        for n in self.discovered:
            rest = self.rest[n]
            known_serial = self._known_serial(n)
            device_id = self._device_id(n)
            updated = rest.last_updated()
            online = n in self.last_answered and (updated is None or now - updated <= ONLINE_MAX_AGE)
            hardware_ids = {"rest_url": rest.inverter.rest_api}
            if known_serial:
                hardware_ids["serial"] = known_serial

            aios = rest.gateway_aio_serials()
            if self._gateway_not_driven(n):
                # A Gateway with one AIO behind it cannot control it: the AIO's own endpoint must drive it, so this
                # record is reported but never driven (no inverter_type). Before the AIO is listed (it has not charged
                # today) its serial is unknown, and any other endpoint here may be it
                others = [m for m in self.discovered if m != n]
                aio_read_here = bool({aio.casefold() for aio in aios} & endpoint_serials) if aios else bool(others)
                if not aio_read_here and rest.inverter.rest_api not in self.gateway_warned:
                    self.gateway_warned.add(rest.inverter.rest_api)
                    self.log("Warn: GivTCP: the Gateway at {} has one AIO ({}) behind it and cannot control it - add the AIO's own GivTCP endpoint to givtcp_rest".format(rest.inverter.rest_api, aios[0] if aios else "unknown"))
                inverters.append(inverter_record(device_id, connection="local", online=online, composition="gateway", control=False, serials=aios, hardware_ids=hardware_ids))
                continue

            max_battery_rate = rest.max_battery_rate()
            entities = self._record_entities(n, max_battery_rate)

            flags = []
            if rest.rest_v3:
                flags.append("rest_v3")
            if rest.battery_soh() is not None:
                flags.append("reports_soh")

            info = {}
            model = rest.inverter_type()
            if model:
                info["model"] = model
            if rest.firmware_version and rest.firmware_version != "Unknown":
                info["firmware"] = rest.firmware_version
            if rest.givtcp_version and rest.givtcp_version != "Unknown":
                info["givtcp_version"] = rest.givtcp_version

            # Ratings are figures the device reports (spec D14). soc_max is one only when GivTCP
            # reports Battery_Capacity_kWh itself: publish_data()'s fallback, the nominal Ah scaled by
            # an assumed 51.2V pack voltage, is Predbat's derivation, so it stays an entity binding only.
            ratings = {}
            reported_capacity = rest.battery_capacity_kwh()
            if reported_capacity:
                ratings["soc_max"] = reported_capacity
            if max_battery_rate:
                ratings["battery_rate_max"] = max_battery_rate
            max_inverter_rate = rest.max_inverter_rate()
            if max_inverter_rate:
                ratings["inverter_limit"] = max_inverter_rate
            export_limit = rest.export_limit()
            # A 0 (no limit set, #6819) is left out, as the gateway's ratings leave out the hub's 0
            if export_limit:
                ratings["export_limit"] = export_limit

            if rest.is_ems():
                # The whole plant as one GEE inverter, fronting the battery inverters it lists - so their own endpoints,
                # if listed too, stand by behind it. An EMS's inverters are AC-coupled: never hybrid (#6497)
                inverters.append(
                    inverter_record(
                        device_id,
                        connection="local",
                        online=online,
                        inverter_type="GEE",
                        composition="ems",
                        serials=rest.ems_battery_serials(),
                        functions=["solar", "battery"],
                        capabilities=dict(GIVTCP_EMS_CAPABILITIES),
                        flags=flags,
                        hardware_ids=hardware_ids,
                        info=info,
                        ratings=ratings,
                        entities=entities,
                        hybrid=False,
                    )
                )
                continue

            inverters.append(
                inverter_record(
                    device_id,
                    connection="local",
                    online=online,
                    inverter_type="GE",
                    composition="gateway" if rest.is_gateway() else "direct",
                    serials=aios if rest.is_gateway() else None,
                    functions=["solar", "battery"],
                    capabilities=dict(GIVTCP_CAPABILITIES),
                    flags=flags,
                    hardware_ids=hardware_ids,
                    info=info,
                    ratings=ratings,
                    entities=entities,
                    hybrid=givenergy_model_is_hybrid(model),
                )
            )

        return {"automatic": self.automatic, "inverters": inverters}

    def _gateway_not_driven(self, n):
        """Whether endpoint n is a Gateway that says it fronts exactly one AIO, which it cannot control: never driven. A Gateway whose count is unknown is driven, as before."""
        return self.rest[n].gateway_aio_count() == 1

    def _known_serial(self, n):
        """Endpoint n's serial number from its last read, or None before GivTCP has reported one."""
        serial = self.rest[n].serial_number
        return serial if serial and serial != "Unknown" else None

    def _device_id(self, n):
        """Endpoint n's discovery device_id: givtcp:<serial>, or givtcp:<url> until a serial has been read."""
        return "givtcp:{}".format(self._known_serial(n) or self.rest[n].inverter.rest_api)

    def _parse_entity(self, entity_id):
        """entity_id -> (inverter index, control name), or (None, None) if it doesn't match."""
        prefix = "givtcp_"
        idx = entity_id.find(prefix)
        if idx < 0:
            return None, None
        rest = entity_id[idx + len(prefix) :]
        parts = rest.split("_", 1)
        if len(parts) != 2:
            return None, None
        try:
            n = int(parts[0])
        except ValueError:
            return None, None
        return n, parts[1]

    def _window_for_write(self, rest, entity_id, control, start_control, start_key, end_key, value):
        """
        The (start, end) pair to program, or None when the other end is not known.

        GivTCP's slot endpoints take both ends, but a write only carries one of them, so the other
        has to come from the last status snapshot. Defaulting it would program a made-up window -
        a zero-length or midnight-terminated one - on real hardware. Refusing instead leaves
        Inverter's write-and-poll to notice the entity never changed and report it the usual way.

        Reachable after a component restart from the web UI: restart() re-runs initialize(), so
        rest_data is None again while Predbat's args still point at these entities.
        """
        timeslots = (rest.inverter.rest_data or {}).get("Timeslots", {})
        other_key = end_key if control == start_control else start_key
        other = timeslots.get(other_key, None)
        if other is None:
            self.log("Warn: GivTCP: refusing write to {} - no status for {} yet, so the other end of the window is unknown".format(entity_id, other_key))
            return None
        return (value, other) if control == start_control else (other, value)

    async def _set_charge_slot(self, entity_id, value):
        """Write one end of the charge slot 1 window: an inverter's own, or an EMS's charge slot 1 (#6497)."""
        n, control = self._parse_entity(entity_id)
        rest = self.rest[n]
        if rest.is_ems():
            window = self._window_for_write(rest, entity_id, control, "charge_start_time", GIVTCP_EMS_TIMESLOTS["charge_start_time"], GIVTCP_EMS_TIMESLOTS["charge_end_time"], value)
            if window is not None:
                await rest.set_ems_charge_slot1(window[0], window[1])
            return
        window = self._window_for_write(rest, entity_id, control, "charge_start_time", "Charge_start_time_slot_1", "Charge_end_time_slot_1", value)
        if window is None:
            return
        await rest.set_charge_slot1(window[0], window[1])

    async def _set_export_slot(self, entity_id, value):
        """Write one end of an EMS's export slot 1 window, Predbat's export window (#6497)."""
        n, control = self._parse_entity(entity_id)
        rest = self.rest[n]
        window = self._window_for_write(rest, entity_id, control, "export_start_time", GIVTCP_EMS_TIMESLOTS["export_start_time"], GIVTCP_EMS_TIMESLOTS["export_end_time"], value)
        if window is None:
            return
        await rest.set_ems_export_slot1(window[0], window[1])

    async def _set_discharge_slot(self, entity_id, value):
        n, control = self._parse_entity(entity_id)
        rest = self.rest[n]
        window = self._window_for_write(rest, entity_id, control, "discharge_start_time", "Discharge_start_time_slot_1", "Discharge_end_time_slot_1", value)
        if window is None:
            return
        await rest.set_discharge_slot1(window[0], window[1])

    async def _set_pause_slot(self, entity_id, value):
        n, control = self._parse_entity(entity_id)
        rest = self.rest[n]
        window = self._window_for_write(rest, entity_id, control, "pause_start_time", "Battery_pause_start_time_slot", "Battery_pause_end_time_slot", value)
        if window is None:
            return
        await rest.set_pause_slot(window[0], window[1])

    async def _handle_write(self, entity_id, value, is_switch=False, is_number=False):
        """
        Apply one entity write on the component's own event loop, waiting for it to finish.

        The event is awaited from whichever loop pressed it, but the HTTP session belongs to the
        loop run() ticks on, and that is also where rest_data is polled - so the write is handed
        over (ComponentBase.on_component_loop) rather than run here beside a poll on another thread.
        """
        await self.on_component_loop(self._apply_write(entity_id, value, is_switch, is_number), timeout=GIVTCP_WRITE_HANDOVER_TIMEOUT, what="GivTCP write to {}".format(entity_id))

    async def _apply_write(self, entity_id, value, is_switch=False, is_number=False):
        """
        Apply one entity write to the inverter, then immediately republish so the entity reflects it.

        This must complete inline, before returning to the caller - it cannot be deferred to the
        next run() tick. Inverter.write_and_poll_value/option() call the HA service and then poll
        the entity back (every inv_write_and_poll_sleep, up to INVERTER_MAX_RETRY times) to decide
        whether the write landed, and the service call itself does not update the entity - only the
        publish_data() below does. Deferring the write to run() (a 60s cadence) would mean every
        rate/window/reserve write is judged failed long before it is even attempted. This is why
        fox.py handles its write events inline too.
        """
        try:
            n, control = self._parse_entity(entity_id)
            if n is None or n >= len(self.rest) or control not in GIVTCP_CONTROLS:
                self.log("Warn: GivTCP: write event for unknown entity {}".format(entity_id))
                return
            rest = self.rest[n]
            if rest.inverter.rest_data is None:
                # Not read since a component restart (_window_for_write()), so whether the endpoint is an EMS is not
                # known yet: an inverter write sent to an EMS is refused (#6497). Inverter's write-and-poll retries it.
                self.log("Warn: GivTCP: refusing write to {} - no status for endpoint {} yet".format(entity_id, n))
                return
            _, method_name, _ = GIVTCP_CONTROLS[control]
            if rest.is_ems():
                if control in GIVTCP_EMS_HELD_RATES:
                    # Held here, not sent: the EMS has no such register (GIVTCP_EMS_HELD_RATES)
                    self.ems_held.setdefault(n, {})[control] = float(value)
                    self._publish_ems_rate(n, control, self._ems_rate_max(self._ems_slot(n)))
                    return
                if control == "reserve" and not rest.ems_reserve_writable:
                    # Held too where GivTCP cannot write the EMS's discharge target (before 3.6.12, _publish_ems())
                    self.ems_held.setdefault(n, {})["reserve"] = float(value)
                    await self.publish_data()
                    return
                # Otherwise an EMS has only its own windows, charge target and reserve (#6497); anything else is an inverter's control
                if control not in GIVTCP_EMS_CONTROL_SETTINGS.values():
                    self.log("Warn: GivTCP: write event for {} - endpoint {} is a GivEnergy EMS, which has no such control".format(entity_id, n))
                    return
                method_name = GIVTCP_EMS_WRITE_METHODS.get(control, method_name)

            if method_name in ("_set_charge_slot", "_set_discharge_slot", "_set_pause_slot", "_set_export_slot"):
                await getattr(self, method_name)(entity_id, value)
            elif is_switch:
                await getattr(rest, method_name)(value == "on")
            elif is_number:
                await getattr(rest, method_name)(value)
            else:
                # Plain select (inverter_mode, pause_mode) - the chosen option is the value the
                # write method takes, unlike the slot selects which need both ends of the window
                await getattr(rest, method_name)(value)
            await self.publish_data()
        except Exception as e:
            # A failed write must not propagate into the shared HA event dispatch, which would stop
            # other components seeing this event. Inverter's own write-and-poll retry notices the
            # entity never changed and reports the failure through its usual path.
            self.log("Warn: GivTCP: write event error for {}: {}".format(entity_id, e))
            self.non_fatal_error_occurred()

    async def select_event(self, entity_id, value):
        await self._handle_write(entity_id, value)

    async def number_event(self, entity_id, value):
        await self._handle_write(entity_id, value, is_number=True)

    async def switch_event(self, entity_id, service):
        value = "on" if service == "turn_on" else "off" if service == "turn_off" else None
        if value is None:
            return
        await self._handle_write(entity_id, value, is_switch=True)
