# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# Sunsynk Cloud API constants
# -----------------------------------------------------------------------------

"""Sunsynk Connect API constants and the RSA login helper.

Sunsynk publishes no API documentation, so values marked ``# VERIFY@SPIKE`` are
inferred from third-party clients (solarsynkv3 and synkctl) and have not been
confirmed against live hardware. Per the design spec, DEYE is assumed for
*semantics* (the six sequential time-of-use slots, the three work modes and what
they do) but never for *encoding* — every field name and wire value here comes
from a Sunsynk source. All component logic imports from this module so a
correction needs no downstream edits.
"""

import base64
import os

SUNSYNK_REGIONS = {
    "sunsynk": {"host": "https://api.sunsynk.net", "source": "sunsynk"},
    "inteless": {"host": "https://pv.inteless.com", "source": "elinter"},
}

SUNSYNK_ENDPOINTS = {
    "public_key": "/anonymous/publicKey",
    "token": "/oauth/token/new",
    "token_legacy": "/oauth/token",
    "inverter_list": "/api/v1/inverters",
    "inverter_detail": "/api/v1/inverter/{sn}",
    "battery": "/api/v1/inverter/battery/{sn}/realtime",
    "grid": "/api/v1/inverter/grid/{sn}/realtime",
    "load": "/api/v1/inverter/load/{sn}/realtime",
    "input": "/api/v1/inverter/{sn}/realtime/input",
    "settings_read": "/api/v1/common/setting/{sn}/read",
    "settings_set": "/api/v1/common/setting/{sn}/set",
}

SUNSYNK_TIMEOUT = 30
SUNSYNK_RETRIES = 3
SUNSYNK_PAGE_SIZE = 10
SUNSYNK_CLIENT_ID = "csp-web"

# Hard ceiling on inverter-list discovery pages (SunsynkAPI.get_device_list), independent
# of the server-reported `total` field and of whether each page keeps contributing serials
# not seen before. `total` is entirely server-controlled and never otherwise sanity-checked,
# so a corrupt or absurd value must not be able to hammer the API indefinitely. At
# SUNSYNK_PAGE_SIZE per page this covers 5000 inverters - far beyond any real installation -
# while bounding the worst case to hundreds rather than millions of HTTP calls. Hitting it
# is logged as a warning so a genuinely large account is diagnosable rather than silently
# truncated.
SUNSYNK_MAX_DISCOVERY_PAGES = 500

TOU_SLOT_COUNT = 6
FREEZE_EXPORT_SOC = 99

# CONFIRMED live (inverter 2405116013, 2026-08-18). The Sunsynk app's System Mode screen
# lists Work Mode as Selling First / Zero-Export + Limit To Load Only / Limited to Home, and
# with "Limited to Home" selected the settings object reported sysWorkMode '2' - so the
# numbering follows the app's own order, which is also DEYE's. "Limited to Home" is
# Sunsynk's name for zero-export-to-CT.
#
# The mode does NOT by itself decide whether the system exports: the separate Solar Export
# toggle (solarSell) does. The same inverter exported 11.1 kWh on the day this was confirmed
# while sitting in "Limited to Home", because solarSell was '1'.
SUNSYNK_WORKMODE = {
    "selling_first": "0",
    "zero_export_load": "1",
    "zero_export_ct": "2",
}

# Per-slot field name templates, rendered with n = 1..TOU_SLOT_COUNT.
# Per-slot fields Predbat writes. CONFIRMED live (2026-08-19) that all of "sell",
# "grid_charge" and their siblings must be present in the payload together: with
# sellTime{n}En absent, time{n}on was silently discarded on six consecutive writes across
# every encoding tried, while every other field of the same write persisted. Including it
# made time{n}on stick immediately. The API evidently validates the per-slot field set as a
# whole and drops the flags if it is incomplete.
#
# The three flags are INDEPENDENT once all are present - proven by setting grid charge on a
# slot whose sell flag is 0, and the sell flag on a slot whose grid charge is 0, in one
# write: both landed exactly as sent.
TOU_FIELD = {
    "time": "sellTime{n}",
    "power": "sellTime{n}Pac",
    "soc": "cap{n}",
    "grid_charge": "time{n}on",
    "sell": "sellTime{n}En",
}

# NEVER write this. time{n}On (capital O) is server-derived: it changed from '0' to '65' on
# a write that did not mention it at all, and writing '1' to it also produced '65'. It is
# not the boolean it resembles, and the writable grid-charge flag is time{n}on (lower case).
SUNSYNK_DERIVED_SLOT_FIELDS = tuple(f"time{n}On" for n in range(1, TOU_SLOT_COUNT + 1))

SUNSYNK_DAY_FIELDS = ["mondayOn", "tuesdayOn", "wednesdayOn", "thursdayOn", "fridayOn", "saturdayOn", "sundayOn"]

# The settings/set endpoint accepts ONLY the "System Mode" group of fields. CONFIRMED
# live (inverter 2405116013, 2026-08-19): posting the full 350-key object returned
# {"code":0,"msg":"Success","success":true} and changed NOTHING, twice, including a probe
# that altered a single field and preserved every original string type. Posting just these
# 53 keys with the same single change persisted immediately.
#
# So the whole-object read-modify-write this component originally used could never have
# worked - every write was silently accepted and discarded. Predbat now sends this group
# only, carrying through the fields inside it that it does not own (safetyType, battMode,
# energyMode, zeroExportPower, solarMaxSellPower, pvMaxLimit, sellTime{n}Volt,
# genTime{n}on). Everything outside the group - battery, grid, generator settings - is
# never transmitted at all, so it cannot be disturbed.
#
# Field list taken from solarsynkv3's DetermineSettingCategory, which posts the same group.
SUNSYNK_SYSTEM_MODE_FIELDS = frozenset(
    ["sn", "safetyType", "battMode", "solarSell", "pvMaxLimit", "energyMode", "peakAndVallery", "sysWorkMode", "zeroExportPower", "solarMaxSellPower"]
    + [f"sellTime{n}" for n in range(1, TOU_SLOT_COUNT + 1)]
    + [f"sellTime{n}Pac" for n in range(1, TOU_SLOT_COUNT + 1)]
    + [f"sellTime{n}Volt" for n in range(1, TOU_SLOT_COUNT + 1)]
    + [f"sellTime{n}En" for n in range(1, TOU_SLOT_COUNT + 1)]
    + [f"cap{n}" for n in range(1, TOU_SLOT_COUNT + 1)]
    + ["mondayOn", "tuesdayOn", "wednesdayOn", "thursdayOn", "fridayOn", "saturdayOn", "sundayOn"]
    + [f"time{n}on" for n in range(1, TOU_SLOT_COUNT + 1)]
    + [f"genTime{n}on" for n in range(1, TOU_SLOT_COUNT + 1)]
)

# Top-level settings keys Predbat owns.
# Seconds the standalone CLI's --tou-test waits between writing the settings object and
# reading it back. A settings write is collected by the dongle rather than applied
# synchronously, so an immediate read shows the PREVIOUS programme and would report a
# perfectly good write as a failure.
SUNSYNK_TOU_TEST_SETTLE = 20

SUNSYNK_WORKMODE_FIELD = "sysWorkMode"
SUNSYNK_SOLAR_SELL_FIELD = "solarSell"
SUNSYNK_TOU_ENABLE_FIELD = "peakAndVallery"
SUNSYNK_SERIAL_FIELD = "sn"

# CONFIRMED live (inverter 2405116013, 2026-08-19) that these flags must be sent as the
# STRINGS "true"/"false", not as bare JSON booleans.
#
# A write carrying bare booleans was accepted and every other field of it persisted - slot
# times, target SoCs and powers all landed - while time1on and time2on alone were silently
# discarded and read back at their previous values. Sending them quoted, exactly as the read
# returns them, makes them stick.
#
# This is the opposite of what solarsynkv3's ReplaceTRUE() helper implied. That was the
# original basis for guessing bare booleans, and it was wrong.
# sellTime{n}En is deliberately NOT here: it is written as the numeric string "1"/"0",
# which is how the API returns it, unlike time{n}on which uses "true"/"false".
SUNSYNK_BOOL_FIELDS = frozenset([TOU_FIELD["grid_charge"].format(n=n) for n in range(1, TOU_SLOT_COUNT + 1)] + SUNSYNK_DAY_FIELDS)

# Values that mean False when Sunsynk hands a flag back as a string.
SUNSYNK_FALSE_STRINGS = frozenset(["false", "0", "", "none", "off", "no"])


def encode_setting(name, value):
    """Serialise one settings value the way Sunsynk expects it on the wire.

    Everything is quoted. The boolean fields (per-slot grid charge, day-of-week enables)
    become the strings "true"/"false" rather than bare JSON booleans: the API silently
    discards a bare boolean while accepting the rest of the same write. See
    SUNSYNK_BOOL_FIELDS.
    """
    if name in SUNSYNK_BOOL_FIELDS:
        truthy = value.strip().lower() not in SUNSYNK_FALSE_STRINGS if isinstance(value, str) else bool(value)
        return "true" if truthy else "false"
    return str(value)


# Grid-power source fields (GH#6068). limiterTotalPower is the external CT reading and
# the field grid_power maps to; pac is the fallback for sites with no CT/limiter fitted.
SUNSYNK_GRID_POWER_CT_FIELD = "limiterTotalPower"
SUNSYNK_GRID_POWER_FALLBACK_FIELD = "pac"

# Telemetry: Predbat sensor leaf -> (endpoint key, response field).
SUNSYNK_TELEMETRY = {
    "soc": ("battery", "soc"),
    "battery_power": ("battery", "power"),
    "battery_voltage": ("battery", "voltage"),
    "temperature": ("battery", "temp"),
    "grid_power": ("grid", SUNSYNK_GRID_POWER_CT_FIELD),
    "load_power": ("load", "totalPower"),
    "pv_power": ("input", "pac"),
}

# Daily energy counters: Predbat arg -> (endpoint key, response field).
SUNSYNK_ENERGY = {
    "pv_today": ("input", "etoday"),
    "import_today": ("grid", "etodayFrom"),
    # etodayTo is the inverter port's count, so it includes grid-side house load (GH#6542). A site
    # with a CT publishes the CT-integrated total instead - see SunsynkAPI.group_energy.
    "export_today": ("grid", "etodayTo"),
    "load_today": ("load", "dailyUsed"),
    "battery_charge_today": ("battery", "etodayChg"),
    "battery_discharge_today": ("battery", "etodayDischg"),
}

# Metrics whose sign must be flipped to reach Predbat's convention (battery positive on
# discharge, grid negative on import).
#
# battery_power CONFIRMED live: the app's power-flow diagram showed 478 W flowing
# battery -> house with PV at 0 W while the API reported power +484, so positive already
# means discharging, matching DEYE and Predbat. No flip.
#
# grid_power CONFIRMED live (inverter 2405116013, 2026-08-20 11:25) and negated, which
# settles the VERIFY@SPIKE this line used to carry: Sunsynk reports `pac` NEGATIVE when
# exporting, so it must be flipped to reach Predbat's negative-for-import convention. The
# DEYE-parity guess was right after all.
#
# The sample that settles it, and the trap to avoid repeating: pac -1939 W at a moment when
# PV 2708 W served a 117 W load and charged the battery at 544 W - a 2047 W surplus, whose
# magnitude matches - with etodayFrom (import) sitting at 0.0 kWh for the whole day against
# etodayTo (export) at 2.8 kWh and climbing. Only a sample with real power flowing can show
# this. Two earlier readings taken near the balance point (pac +19 W and +20 W against a
# computed surplus of ~0 W) look like the opposite conclusion and are pure noise; do not
# re-decide this from a sample under a few hundred watts.
#
# `pac` is NOT the right FIELD, despite what this comment used to say (GH#6068): on
# export Sunsynk switches pac to the inverter's own grid-port reading - the same value
# as vip[0].power - which counts house load wired on the grid side of the inverter as
# export. The field that tracks the site flow is limiterTotalPower, the external CT
# reading, so grid_power maps to it and pac is only the fallback for a site with no
# CT/limiter fitted (missing field, or 0 while pac is live). The evidence is in the
# issue: on export pac -3389 W against a CT reading of -1805 W, a 1584 W over-read,
# while on import pac and the CT agree exactly (5411 W, 4049 W, 4012 W); on a quiet
# house the 125/121 W gap equals the grid-side load to the watt. The 2026-08-20 sample
# above still settles the SIGN - pac was negative on export, and the CT reads negative
# on export too, so the negation stands - but it never recorded the CT field, so it
# could not have caught the difference between the two. The idle reading that chose
# pac (0 W while vip[0].power read -418 W) only showed pac matching the app at rest;
# vip[0].power is the inverter's own grid-port reading, not whole-house flow. The
# warning above still holds: do not re-decide this from a sample under a few hundred
# watts.
SUNSYNK_TELEMETRY_NEGATE = ("grid_power",)

# Fields used to derive ratings rather than published directly.
SUNSYNK_CAPACITY_AH_FIELD = "capacity"  # battery realtime, amp-hours
SUNSYNK_CHARGE_VOLT_FIELD = "chargeVolt"  # battery realtime, BMS charge target
SUNSYNK_RATED_POWER_FIELD = "ratePower"  # inverter detail, watts
SUNSYNK_BATTERY_LOW_CAP_FIELD = "batteryLowCap"  # settings, percent floor

# Output power cap. CONFIRMED live that this can sit BELOW the hardware rating: ratePower
# 8000 with pvMaxLimit 7000, so using the rating alone would have Predbat plan a kilowatt
# the inverter will never deliver.
#
# The EXPORT limit. The Sunsynk app shows this same value under two labels with an identical
# 500-16000W range - "Inverter Power Limiter" (System Mode) and "Export power limiter" (Grid
# Settings) - which is why pvMaxLimit was the only field holding the 7000 both screens
# displayed. Per Sunsynk's documentation (confirmed by the system owner) the control despite
# its System Mode label caps EXPORT, not the inverter's AC output: the inverter can still
# deliver its full ratePower to the house. So this backs export_limit, and inverter_limit
# stays on ratePower.
#
# Not to be confused with solarMaxSellPower (SUNSYNK_MAX_SOLAR_FIELD), a separate setting.
SUNSYNK_EXPORT_LIMIT_FIELD = "pvMaxLimit"  # settings, watts

# Grid import cap - "Import power limiter" in the app's Grid Settings. CONFIRMED live:
# app 10350 W, settings importPower '10350'. Not consumed yet; recorded so the mapping is
# not lost, since it bounds how fast Predbat can charge from the grid.
SUNSYNK_IMPORT_LIMIT_FIELD = "importPower"  # settings, watts

# "Max Solar Power" in the app - CONFIRMED live by the system owner: app 9200, settings
# solarMaxSellPower '9200'. Recorded rather than consumed: it is a PV-side cap, not the AC
# export cap Predbat's export_limit wants (see automatic_config for why that is left unset).
SUNSYNK_MAX_SOLAR_FIELD = "solarMaxSellPower"  # settings, watts

# Parallel groups (GH#5594). Two or more units sharing one battery bank, one master and its
# slaves, are modelled as ONE Predbat inverter driven through the master. CONFIRMED live on a
# 2 x 3.6 kW single-phase pair (2026-10-18):
#
# - The inverter list's equipMode is "M1" for the master and "S2" for a slave (letter = role,
#   digit = position), and every member shares plant.id. The settings read agrees: master
#   equipMode "1" / slave "0", both parallel "1". gsn cannot pair them - each unit has its own
#   dongle - and alias is user text.
# - The slave has no BMS link: its battery block reads bmsSoc/bmsVolt/bmsCurrent 0, and its
#   power is garbage (+6007 W "discharging" while the bank charged at 1.2 kW). Its soc and
#   capacity mirror the master's, so the bank is counted once, from the master.
# - The master's battery power is its own share only. bmsCurrent on the master is the whole
#   bank, POSITIVE WHILE CHARGING - the opposite of power/current - so battery power is
#   -bmsCurrent x voltage. 411 of 411 samples with a clear direction agreed (246 charging,
#   165 discharging), and integrated it tracks the SoC change where the counters do not.
# - PV and load are each the unit's own share and are summed. Grid depends on which
#   field sourced it (GH#6068 follow-up): a CT reading (limiterTotalPower) is the
#   site-wide flow, so the group takes the master's and summing would double-count
#   it - but a pac-fallback reading is only that unit's share, so when every member
#   fell back to pac the shares are summed, as they were on main. The pac evidence
#   that used to justify summing grid - master import alone 1.85-1.96x below the
#   supplier's meter over four days, master + slave matching it - was the pac shares
#   adding up to the site flow; with the CT field the master alone reports the site
#   flow. Load reads near-identical on both units because they split it evenly, not
#   because it is mirrored.
# - Daily battery counters follow each unit's own power, not the bank, and the slave's are
#   garbage, so a group's battery_charge/discharge_today are integrated from the BMS power.
SUNSYNK_EQUIP_MODE_FIELD = "equipMode"  # inverter list ("M1"/"S2") and settings ("1"/"0")
SUNSYNK_PARALLEL_FIELD = "parallel"  # settings, "1" on every member of a parallel group
SUNSYNK_BMS_CURRENT_FIELD = "bmsCurrent"  # battery realtime, amps, positive while charging
SUNSYNK_BMS_VOLT_FIELD = "bmsVolt"  # battery realtime, volts at the BMS
SUNSYNK_BMS_LINK_FIELDS = (SUNSYNK_BMS_VOLT_FIELD, "bmsSoc")  # battery realtime, 0 on a unit with no BMS link
SUNSYNK_PARALLEL_SUMMED_POWER = ("load_power", "pv_power")
# grid_power stays out of the summed tuple because its combining depends on its source
# (GH#6068): CT-sourced it is the master's site-wide reading, pac-fallback shares are
# summed instead - see _group_grid_power in sunsynk.py.
SUNSYNK_PARALLEL_SUMMED_ENERGY = ("pv_today", "import_today", "export_today", "load_today")
# Leaf -> integrator total for a group's battery energy.
SUNSYNK_PARALLEL_BATTERY_ENERGY = {"battery_charge_today": "charge", "battery_discharge_today": "discharge"}
# A polling gap longer than this is not integrated, for battery or grid energy alike: filling an
# outage with one stale reading would invent energy. Three live-tier intervals tolerates one or two missed polls.
SUNSYNK_BATTERY_INTEGRATE_MAX_GAP = 15
# Consecutive polls without the CT field, after export_today has started integrating it, before
# the stalled total is logged (GH#6542): the same three live-tier intervals as the gap above.
SUNSYNK_GRID_CT_MISSING_POLLS = 3
# First-cycle attempts startup waits for a parallel slave's battery reading, which decides
# whether it is grouped (no BMS link) or its own inverter. After these the master starts
# alone rather than staying uncontrolled because one slave is offline.
SUNSYNK_SLAVE_STARTUP_RETRIES = 3

# Per-unit battery current cap, amps. CONFIRMED live on the parallel pair above: 65 on each
# unit against the BMS's whole-bank chargeCurrentLimit of 200, with each unit charging at
# ~62 A and the bank at 105-137 A - so this, summed across a group, is what binds, and on a
# single inverter it caps the BMS limit the same way.
SUNSYNK_UNIT_CHARGE_CURRENT_FIELD = "batteryMaxCurrentCharge"  # settings, amps

# The BMS charge limit is LIVE, not a rating: it tapers as the bank fills. CONFIRMED live over a
# day on one bank - 200 A at mid SoC, 175 A at 83%, 108 A at 93%, 0 when full - while the bank
# still charged at 120 A. maxChargeCurrentLimit reads 0 and the settings read's chargeCurrent
# mirrors the live value, so nothing reports the fixed maximum. The highest value seen is kept
# instead, and forgotten if not seen again for this many days (a smaller battery fitted, say).
SUNSYNK_BMS_LIMIT_MAX_AGE_DAYS = 7

# Charge-current limit candidates, in priority order: the FIRST field with a positive value
# wins. CONFIRMED live that a real system reports maxChargeCurrentLimit 0.0 while
# chargeCurrentLimit 216.0 carries the actual limit - reading only the max field derived
# battery_rate_max as 0, so automatic_config skipped it and Predbat ran with no charge-rate
# limit at all. Both names are kept because it is unknown which other firmware populates.
SUNSYNK_CHARGE_CURRENT_FIELDS = ("chargeCurrentLimit", "maxChargeCurrentLimit")

# LiFePO4 pack geometry, used to turn an amp-hour capacity into kWh.
#
# Cell count is inferred from the BMS charge target. Dividing by one assumed volts-per-cell
# is wrong at both ends of the legitimate range: 3.55 turns a 24-cell pack charged at
# 3.65V/cell into 25 cells, and 3.65 turns a 16-cell pack charged at 3.45V/cell into 15.
# Either error is silent, about 4%, and lands in soc_max. Instead the standard stack sizes
# are tried and the one whose implied volts-per-cell falls inside the charge window wins,
# breaking ties toward the typical value - exact for every combination of these stack sizes
# with a 3.45-3.65V/cell target.
#
# CONFIRMED live: chargeVolt 58.4 -> 16 cells at exactly 3.65V/cell -> 51.2V nominal ->
# 200Ah = 10.24 kWh, matching the pack's rating and its bmsVolt of 52.3V at 42% SoC.
LIFEPO4_CELL_COUNTS = (8, 15, 16, 24, 32)
LIFEPO4_CHARGE_VOLTS_MIN = 3.40
LIFEPO4_CHARGE_VOLTS_MAX = 3.75
LIFEPO4_CHARGE_VOLTS_TYPICAL = 3.55
LIFEPO4_NOMINAL_VOLTS_PER_CELL = 3.2

# Refresh cadence per class of state, in minutes. ComponentBase ticks run() every 60
# seconds; these are the maximum ages a cached tier may reach before it is re-polled.
SUNSYNK_TTL_STATIC = 8 * 60  # inverter list and detail — changes when hardware does
SUNSYNK_TTL_CONFIG = 15  # the settings object — installer settings, effectively static
SUNSYNK_TTL_LIVE = 5  # telemetry; four endpoint calls per inverter, so slower than DEYE's

# Restore bound in minutes for the applied-payload cache. It is a change-detection cache
# with no read-back, so restoring it asserts the inverter still holds what Predbat last
# wrote. If it was changed externally while Predbat was down that assertion is false, the
# next write is wrongly SKIPPED and the battery silently diverges from the plan. A
# redundant write is cheap; a skipped one is not.
SUNSYNK_RESTORE_MAX_CONTROL = 15
SUNSYNK_RESTORE_MAX_CONTROL_ACTIVE = 8 * 60

# Config-tier polls (SUNSYNK_TTL_CONFIG apart) that may disagree with the last write before
# Predbat warns and re-sends it. At 1 that is the second diverging poll, 15 to 30 minutes
# after the write, so an hour-long export slot can still be recovered (#6607). Sunsynk
# acknowledges a write at the cloud, but the dongle only collects it on its next poll —
# typically one to five minutes — so divergence within this bound is normal latency.
SUNSYNK_SETTLE_POLLS = 1

SUNSYNK_STORAGE_MODULE = "sunsynk"
SUNSYNK_CACHE_STATIC = "static"  # inverter serials, detail
SUNSYNK_CACHE_CONFIG = "config"  # last-read settings object
SUNSYNK_CACHE_RATINGS = "ratings"  # derived capacity, pack voltage, rated power
SUNSYNK_CACHE_CONTROL = "control"  # control_active ownership cache for reconciliation
SUNSYNK_CACHE_APPLIED_PAYLOAD = "applied_payload"  # last-applied payload cache for change detection
SUNSYNK_CACHE_BATTERY_ENERGY = "battery_energy"  # parallel groups' integrated battery energy for today
SUNSYNK_CACHE_GRID_ENERGY = "grid_energy"  # each driven inverter's grid energy for today, integrated from the CT

# Sunsynk answers an expired token with HTTP 200 carrying a body-level failure, so
# status-code-only handling never triggers a refresh and the component stays broken
# until restart. Matched lower-cased against the body's msg. Keep these narrow enough
# that a genuine non-auth failure is never retried as one.
SUNSYNK_AUTH_ERROR_MARKERS = (
    "invalid token",
    "token invalid",
    "token expired",
    "token is expired",
    "expired token",
    "unauthorized",
    "unauthorised",
    "auth failed",
    "not logged in",
)

# Maximum characters of a request/response body written to the log when debug tracing.
SUNSYNK_DEBUG_MAX_CHARS = 20000

# Body keys redacted from debug traces: these carry credentials or bearer tokens and
# the logs are routinely pasted into issue reports.
SUNSYNK_DEBUG_REDACT_KEYS = ("password", "access_token", "refresh_token", "token", "Authorization", "sign")


def _read_tlv(data, offset):
    """Read one DER tag-length-value at offset, returning (tag, value, next_offset).

    Raises ValueError if the tag/length header or the declared value would read past
    the end of ``data``. Python slicing truncates silently instead of raising, so
    without this check a truncated DER key would "parse" successfully with a
    corrupted trailing field — see ``parse_rsa_public_key`` for why that matters.
    """
    if offset + 2 > len(data):
        raise ValueError("Sunsynk DER TLV header runs past the end of the data")
    tag = data[offset]
    offset += 1
    length = data[offset]
    offset += 1
    if length & 0x80:
        count = length & 0x7F
        if offset + count > len(data):
            raise ValueError("Sunsynk DER TLV long-form length runs past the end of the data")
        length = int.from_bytes(data[offset : offset + count], "big")
        offset += count
    if offset + length > len(data):
        raise ValueError("Sunsynk DER TLV declares more data than is present")
    return tag, data[offset : offset + length], offset + length


def parse_rsa_public_key(der_bytes):
    """Extract (modulus, exponent) from a DER SubjectPublicKeyInfo RSA public key.

    Sunsynk's /anonymous/publicKey returns the key base64-encoded with no PEM armour,
    so it is decoded and walked directly: SEQUENCE { AlgorithmIdentifier, BIT STRING {
    RSAPublicKey SEQUENCE { INTEGER modulus, INTEGER exponent } } }. Raises ValueError
    on anything that is not that structure rather than returning a bogus key — a
    silently wrong modulus would encrypt the password to something unrecoverable.
    """
    if not der_bytes:
        raise ValueError("Sunsynk public key response was empty")
    tag, spki, _ = _read_tlv(der_bytes, 0)
    if tag != 0x30:
        raise ValueError("Sunsynk public key is not a DER SEQUENCE")
    tag, _algorithm, offset = _read_tlv(spki, 0)
    if tag != 0x30:
        raise ValueError("Sunsynk public key has no AlgorithmIdentifier")
    tag, bit_string, _ = _read_tlv(spki, offset)
    if tag != 0x03:
        raise ValueError("Sunsynk public key has no BIT STRING")
    # The BIT STRING's first byte counts unused trailing bits and is always 0 here.
    tag, rsa_key, _ = _read_tlv(bit_string[1:], 0)
    if tag != 0x30:
        raise ValueError("Sunsynk public key BIT STRING is not an RSAPublicKey")
    tag, modulus, offset = _read_tlv(rsa_key, 0)
    if tag != 0x02:
        raise ValueError("Sunsynk public key has no modulus")
    tag, exponent, _ = _read_tlv(rsa_key, offset)
    if tag != 0x02:
        raise ValueError("Sunsynk public key has no exponent")
    return int.from_bytes(modulus, "big"), int.from_bytes(exponent, "big")


def rsa_encrypt_pkcs1v15(public_key_b64, plaintext):
    """RSA-encrypt plaintext with PKCS#1 v1.5 type-2 padding, returning base64 ciphertext.

    This replaces a `cryptography` dependency, which would add a Rust-built binary wheel
    to every architecture the add-on targets. Only public-key encryption happens here —
    there is no private key and no secret-dependent branch, so the usual cautions about
    hand-rolled crypto (timing side channels, padding oracles) do not apply.
    """
    modulus, exponent = parse_rsa_public_key(base64.b64decode(public_key_b64))
    size = (modulus.bit_length() + 7) // 8
    message = plaintext.encode("utf-8")
    # PKCS#1 v1.5 needs 3 framing bytes and at least 8 padding bytes.
    if len(message) > size - 11:
        raise ValueError(f"Sunsynk password is too long for a {size * 8} bit key")
    needed = size - len(message) - 3
    padding = bytearray()
    # Padding must be non-zero: a zero byte would be read as the message separator and
    # truncate the password. Rejection-sample until enough non-zero bytes are collected.
    while len(padding) < needed:
        padding.extend(byte for byte in os.urandom(needed) if byte)
    block = b"\x00\x02" + bytes(padding[:needed]) + b"\x00" + message
    cipher = pow(int.from_bytes(block, "big"), exponent, modulus)
    return base64.b64encode(cipher.to_bytes(size, "big")).decode("ascii")
