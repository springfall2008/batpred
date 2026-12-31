# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init


"""Global constants and default values used throughout PredBat.

Defines time formats, prediction intervals, retry limits, conversion factors,
mode options, and other constants shared across all modules.
"""

from datetime import datetime, timedelta

TIME_FORMAT = "%Y-%m-%dT%H:%M:%S%z"
TIME_FORMAT_SECONDS = "%Y-%m-%dT%H:%M:%S.%f%z"
TIME_FORMAT_SOLCAST = "%Y-%m-%dT%H:%M:%S.%f0%z"  # 2024-05-31T18:00:00.0000000Z
TIME_FORMAT_OCTOPUS = "%Y-%m-%d %H:%M:%S%z"
TIME_FORMAT_SOLIS = "%Y-%m-%d %H:%M:%S"
PREDICT_STEP = 5

# Octopus Energy API. Octopus moved its public API to api.oegb-kraken.energy (GH#5786), with api.octopus.energy kept
# running in parallel for a few months; URLs still naming the old host (apps.yaml, compare and annual configs) are
# rewritten to the new one. Saving sessions are only served by the backend host, which has no new-domain equivalent
OCTOPUS_API_URL = "https://api.oegb-kraken.energy"
OCTOPUS_LEGACY_API_HOST = "api.octopus.energy"
OCTOPUS_BACKEND_API_URL = "https://api.backend.octopus.energy"

# Octopus Intelligent slot confirmation (octopus_intelligent_dynamic): how long a car inside a dispatch must
# show "not charging" before its slots, and their cheap rate, are cancelled. car_charging_now reports the
# car directly, so two minutes (one charger/integration update) is enough once the start band has passed;
# the start band covers the car and charger waking up once Octopus starts the dispatch. The load test reads
# PREDICT_STEP averages that must each lie inside the dispatch, so its grace is one more full window: two
# low windows in a row, 10 minutes into a dispatch that starts on the 5 minute grid.
DYNAMIC_LOAD_CAR_SENSOR_MINUTES = 2
DYNAMIC_LOAD_CAR_START_MINUTES = 3
DYNAMIC_LOAD_CAR_LOAD_MINUTES = 5
# The load test reads "low" - no car can be charging - under this fraction of car_charging_threshold. The
# margin below the threshold allows for a load sensor that under-reads while the battery is charging (GH#5461)
DYNAMIC_LOAD_CAR_LOW_FACTOR = 0.85
# A car_charging_now reading only confirms the half hour it is in (keeping that half hour cheap once the car
# stops, GH#5316) from this many minutes into it: the sensor can lag a car that stopped just before the boundary.
# A charge seen to start since the boundary, by the 15 second poll or the plan cycle, counts at once
# (dynamic_load_car_fresh_start(), GH#6354)
DYNAMIC_LOAD_CAR_CONFIRM_MINUTES = 2
# A start only counts as fresh when the "not charging" reading before it was at most this long before it
DYNAMIC_LOAD_CAR_FRESH_GAP_SECONDS = 60
# How long a half hour an Octopus Intelligent planned dispatch ran in keeps the dispatch rate after it ends,
# while waiting for Octopus to list it as a completed dispatch - seen to take 15 to 60 minutes (GH#5520)
OCTOPUS_DISPATCH_HOLD_MINUTES = 90
# For this many minutes into the half hour after a held one, a car seen charging is taken for the tail of
# the charge before it rather than an unlisted smart charge: car_charging_now can lag a car that stopped at the boundary while
# Octopus still reports the smart charge in progress (GH#5884). One cycle, so a car that really charges on is held
# at the next one
OCTOPUS_DISPATCH_TAIL_MINUTES = 5
# The same hold under the window billing rule (E.ON Next Drive Smart, GH#5521): the supplier bills every half hour a
# planned dispatch was in force off-peak and never lists the ones the car did not charge in, so the hold is the
# record - kept for a day, so today's cost and the hours either side of midnight are priced from it
OCTOPUS_DISPATCH_WINDOW_HOLD_MINUTES = 24 * 60
# Octopus Intelligent device currentState while it is running a smart charge, and the states in which it dispatches
# nothing - the car unplugged or out of reach, or smart control turned off - whatever planned dispatches it still lists
OCTOPUS_STATE_SMART_CONTROL_IN_PROGRESS = "SMART_CONTROL_IN_PROGRESS"
OCTOPUS_STATES_NOT_DISPATCHING = ("SMART_CONTROL_NOT_AVAILABLE", "SMART_CONTROL_OFF")
# How long the last known planned dispatches are kept through empty answers while a smart charge is in progress:
# Octopus answers an empty planned list for a few minutes while it re-plans a running session (seen 2 to 8 minutes)
OCTOPUS_PLANNED_EMPTY_HOLD_MINUTES = 10
# The settings of intelligent_dispatch_billing in apps.yaml
DISPATCH_BILLING_CHOICES = ("auto", "octopus", "window")

# Extra cloud divergence applied to the PV10 scenario on top of the computed cloud factor, so the
# downside case diverges harder than the central one
CLOUD_FACTOR_PV10 = 0.2
# Window the envelope cloud model conserves energy over. Matches the half-hour rate slot so the
# modulation can never shift PV across a slot boundary, and gives six PREDICT_STEP buckets - enough
# granularity for the duty cycle to follow the p10/p50/p90 band's own asymmetry.
CLOUD_WINDOW_MINUTES = 30
# Ceiling for the p90 series' own modulation, as a multiple of DC array kWp. p90 is the top
# percentile the forecaster publishes, so its upside has no next percentile to reach for and is
# extrapolated instead; this rail stops a wide band extrapolating into a physically impossible
# array output. 1.2 allows for cloud-edge enhancement above nameplate.
CLOUD_ARRAY_MARGIN = 1.2
# Sentinel fetch_pv_forecast() returns when the forecast source declares no array size (Solcast and
# the HA integrations). Treated as "unknown", not as a real 9999 kWp array.
PV_ARRAY_KWP_UNKNOWN = 9999
RUN_EVERY = 5
# How far above the reserve (in %) an inverter that has no reserve register stops discharging in Demand
# (reserve_via_discharge_rate). SoC is only read every RUN_EVERY minutes, so holding exactly at the reserve
# would let the house load take the battery below it before the next cycle sees it (#5358).
RESERVE_HOLD_MARGIN_PERCENT = 1
# Once held, how much further the SoC must rise before the hold is released, so solar that only just
# covers the load doesn't switch the discharge rate on and off every cycle.
RESERVE_HOLD_HYSTERESIS_PERCENT = 1

# Lowest rate (in the currency's 1/100 unit per kWh, e.g. p or c) a manual SoC target is penalised at:
# the import rate below a manual_soc or alert floor, and the export rate above a manual_soc_max
# ceiling. The keep penalty is weighted by the minute's own rate, so without this a target in a free
# (0) slot cost nothing to miss and one at a negative rate rewarded missing it (#5162).
KEEP_TARGET_MIN_RATE = 1.0
# Forecast scenarios simulated by the planner.
# PV_SCENARIO_PV10 must remain 1 so it stays interchangeable with the legacy pv10 boolean.
PV_SCENARIO_NOMINAL = 0
PV_SCENARIO_PV10 = 1
PV_SCENARIO_PV90 = 2
LOAD_FORECAST_HISTORY_MAX_DAYS = 30  # Max days of history used by the weighted-bucket load forecast (days_previous_auto)
LOAD_FORECAST_RECORDED_MIN_MINUTES = 60  # Recorded load needed before its average fills slots no history covers (new installs, batpred#5548)
CONFIG_ROOTS = ["/config", "/conf", "/homeassistant", "./"]
TIME_FORMAT_HA = "%Y-%m-%dT%H:%M:%S%z"
TIME_FORMAT_HA_TZ = "%Y-%m-%dT%H:%M:%S.%f%z"
TIME_FORMAT_DAILY = "%Y-%m-%d"
# Dispatch source for a charger's own schedule on a tariff with no dispatch rate (e.g. Ohme off Octopus
# Intelligent): the slots are when the car will charge, but they are billed at the normal tariff rate
DISPATCH_SOURCE_CHARGER_SCHEDULE = "charger-schedule"
# Source for a half hour held because the car was charging in a smart charge Octopus had not listed a dispatch for:
# Octopus starts charging when the car is plugged in, and lists that half hour only once it has completed
DISPATCH_SOURCE_CHARGING_UNLISTED = "charging-unlisted"
TIMEOUT = 60 * 5
CONFIG_REFRESH_PERIOD = 60 * 8
# Once the quick apps.yaml validation retries are used up and errors remain, re-check every 15 minutes
# for the first hour and then hourly, so a sensor that recovers later clears its own warning (#6881)
VALIDATE_CONFIG_SLOW_RETRY_MINUTES = 15
VALIDATE_CONFIG_SLOW_RETRY_COUNT = 4
VALIDATE_CONFIG_HOURLY_RETRY_MINUTES = 60
INVERTER_MAX_RETRY = 10  # Maximum number of retries for inverter commands
# How Inverter spends one write_and_poll_sleep interval while waiting for a written value to appear
# on an entity Predbat publishes itself. The interval is a timeout, not a known duration, so it is
# polled with a backoff rather than slept through in one go - see Inverter._poll_after_write. Reads
# come from the local websocket state cache, so a poll is close to free.
INVERTER_WRITE_POLL_INTERVAL = 0.25  # Seconds before the second look, doubling after each miss
INVERTER_WRITE_POLL_MAX_INTERVAL = 2.0  # Ceiling for that backoff
INVERTER_MAX_RETRY_REST = 5  # Maximum number of retries for inverter REST commands
# Per-control write backoff, for inverter types that opt in with write_backoff in INVERTER_DEF (only
# GWMQTT). A control whose write of the same target has failed to verify this many times in a row
# (one write per plan cycle) is degraded: it is sent once rather than retried in a burst, and at most
# once per INVERTER_WRITE_DEGRADED_INTERVAL seconds, until a write verifies, it reads back as wanted,
# or the target changes. Every call still checks the read-back and reports a mismatch as a failure.
INVERTER_WRITE_BACKOFF_FAILURES = 2
INVERTER_WRITE_DEGRADED_INTERVAL = 300
# Inverter clock skew bands, measured as (inverter time - Predbat computer time) in minutes.
# At or above the restart threshold Predbat warns loudly and triggers auto_restart. Between the warn
# and restart thresholds nothing used to be said at all, yet the drift still shifts every charge and
# export slot Predbat writes (compensation via inverter_clock_skew_* is manual only), so a moderate
# steady skew showed up only as expensive grid import at the edges of every window - see #4989/#4927.
INVERTER_CLOCK_SKEW_RESTART_MINUTES = 30
INVERTER_CLOCK_SKEW_WARN_MINUTES = 5
# GE Cloud status poll interval, ge_cloud_status_poll_minutes (#6471): the default, and the values allowed (each divides a 30-minute slot)
GE_CLOUD_STATUS_POLL_MINUTES = 5
GE_CLOUD_STATUS_POLL_MINUTES_ALLOWED = (5, 10, 15, 30)
INVERTER_CLOCK_SKEW_WARN_REPEAT_MINUTES = 60  # Minimum gap between repeats of the moderate-skew warning, per inverter, so it doesn't fire every 5-minute cycle
BATTERY_SIZE_RETRY_MINUTES = 60  # Gap between retries of a battery size estimate that found nothing today, so an overnight charge is used the same morning
# With no soc_max configured, a measured battery size above BATTERY_SIZE_ESTIMATE_MAX_KWH is thrown away as implausible (#6454):
# a charge history that starts mid-charge or a mis-scaled power sensor can read 1000x too large. Larger batteries must set soc_max
BATTERY_SIZE_ESTIMATE_MAX_KWH = 100
# Most SoC levels the charge optimiser tries per window: its step grows above best_soc_step once soc_max / best_soc_step would
# exceed this, so a huge soc_max cannot make every window try tens of thousands of levels (#6454)
CHARGE_SOC_STEPS_MAX = 100

# battery_temperature_charge_curve / battery_temperature_discharge_curve - how a manual temperature curve is looked up
BATTERY_TEMPERATURE_CURVE_TEMP_MAX = 30  # Warmest degree battery_temperature_*_curve is looked up (and learned) at; a warmer reading uses this degree. Fox fleet BMS limits still rise up to ~25-30 degrees
BATTERY_TEMPERATURE_CURVE_TEMP_FALLBACK = 20  # A positive degree the curve does not set falls back to this entry (then to uncapped), as it did when 20 was the warmest degree looked up
BATTERY_POWER_CURVE_EXPORT_LIMIT_MARGIN = 0.95  # A discharge minute whose grid export is at or above this fraction of export_limit was held back by the export limit, not the battery
# Battery rate grids (battery_rate_grid.py): achievable charge/discharge rate as a fraction of the rated rate, by SoC % and battery temperature
BATTERY_RATE_GRID_MAX = 1.2  # Highest grid value: some systems run a little above their rated rate, a reading above this is noise
BATTERY_RATE_GRID_HALF_LIFE_DAYS = 90  # A segment counts half as much every this many days, so last winter still shapes the cold rows
BATTERY_RATE_GRID_MAX_AGE_DAYS = 365  # Stored segments older than this are dropped
BATTERY_RATE_GRID_STORE_EXPIRY_DAYS = BATTERY_RATE_GRID_MAX_AGE_DAYS + 30  # The evidence is saved with this expiry, past its retention, so a storage backend's default lifetime (72 h on KeyDB) cannot drop it (#6225)
BATTERY_RATE_GRID_MIN_CELLS = 20  # A learned grid needs this many measured SoC x temperature cells ...
BATTERY_RATE_GRID_MIN_DAYS = 3  # ... from at least this many different days, before it replaces the manual curves
BATTERY_RATE_GRID_RUN_MINUTES = 15  # Evidence comes from runs of at least this many consecutive minutes at the full written rate
BATTERY_RATE_GRID_EDGE_MINUTES = 5  # Minutes dropped at each end of a run (ramp up and down)
BATTERY_RATE_GRID_SEGMENT_MINUTES = 5  # The rest of a run is cut into segments of this many minutes, each averaged into one sample
BATTERY_RATE_GRID_FULL_RATE = 0.95  # A minute is at the full written rate when the rate written is at least this fraction of the maximum
BATTERY_RATE_GRID_MIN_POWER = 0.02  # Below this fraction of the maximum the battery did not charge/discharge (or the export did not reach the grid): a failure, not a limit
BATTERY_RATE_GRID_EMPTY_WEIGHT = 1e-3  # Weight of an empty cell's prior in the fit, small enough not to pull on measured cells
BATTERY_RATE_GRID_MAX_ITER = 300  # Fit iteration cap (the same holdout error as running to convergence on the fleet data)
BATTERY_RATE_GRID_TOLERANCE = 1e-4  # Fit stops once no cell moves by more than this
BATTERY_RATE_GRID_TEMP_MIN = -20  # Coldest grid row
BATTERY_RATE_GRID_TEMP_MAX = 40  # Warmest grid row
BATTERY_RATE_GRID_UNKNOWN_TEMP = 20  # An exact 0 reading is treated as missing and uses this row of a learned grid
BATTERY_RATE_GRID_SCAN_MINUTES = 24 * 60  # Gap between history scans for grid evidence
BATTERY_RATE_GRID_RESAVE_MINUTES = 24 * 60  # The evidence is saved at least this often even when unchanged, so its expiry keeps moving (#6225)
BATTERY_RATE_GRID_FIRST_SCAN_DAYS = 28  # battery_rate_grid_history_days default: until a scan has succeeded, read this many days of history (or as many as there are)
BATTERY_RATE_GRID_DAILY_SCAN_DAYS = 2  # battery_rate_grid_scan_days default: later scans read this many - a day since the last plus a day's overlap - widened to cover a longer gap
BATTERY_RATE_GRID_RETRY_MINUTES = 60  # A scan whose history read failed is tried again after this long, rather than a day later
BATTERY_RATE_GRID_LOAD_ATTEMPTS = 3  # A store that never reads back is treated as empty (a new install) after this many cycles of failed reads ...
BATTERY_RATE_GRID_LOAD_WAIT_MINUTES = 10  # ... spanning at least this long, so a storage outage cannot let one scan replace a year of evidence
PV_CALIBRATION_LOWEST = 0.20  # Lowest calibration factor, day or half-hour slot
PV_CALIBRATION_HIGHEST = 4.0  # Highest calibration factor, day or half-hour slot
PV_CALIBRATION_HISTORY_DAYS = 28  # pv_calibration_history_days default: days of evidence kept, and how far the first scan reads back
PV_CALIBRATION_SCAN_DAYS = 2  # pv_calibration_scan_days default: days a daily scan reads, widened to cover a longer gap
PV_CALIBRATION_HALF_LIFE_DAYS = 3.5  # pv_calibration_half_life default: a day's evidence counts half as much every this many days
PV_CALIBRATION_SHRINK = 0.20  # pv_calibration_shrink default: prior strength for the day factor - smaller leaves an already calibrated forecast alone more
PV_CALIBRATION_SHRINK_SLOT = 0.20  # pv_calibration_shrink_slot default: the same for the half-hour shape
PV_CALIBRATION_MIN_DAYS = 3  # Calibration needs this many valid (not down) days of evidence
PV_CALIBRATION_BAND_DAYS = 7  # The P10/P90 band and the observed peak come from this many recent days, as before the evidence store
PV_CALIBRATION_LOG_CLAMP = 1.5  # Per-day log ratios are held within +/- this before their spread is measured, so one wild day cannot dominate
PV_CALIBRATION_MIN_SLOT_KWH = 0.02  # A half-hour slot forecast below this (kWh) is too small to say anything about the shape
PV_CALIBRATION_MIN_SLOT_POINTS = 3  # A slot needs this many days of evidence for its own shape, otherwise it takes the day factor
PV_CALIBRATION_STORE_EXPIRY_DAYS = 60  # The evidence is saved with this expiry, past its 28-day retention
PV_CALIBRATION_SCAN_MINUTES = 24 * 60  # Gap between history scans for calibration evidence
PV_CALIBRATION_RETRY_MINUTES = 60  # A scan whose history read failed is tried again after this long
PV_CALIBRATION_RESAVE_MINUTES = 24 * 60  # The evidence is saved at least this often even when unchanged, so its expiry keeps moving
PV_CALIBRATION_LOAD_ATTEMPTS = 3  # A store that never reads back is treated as empty after this many failed loads ...
PV_CALIBRATION_LOAD_WAIT_MINUTES = 10  # ... spanning at least this long, so a storage outage cannot let one scan replace the evidence
PV_CALIBRATION_STORE_KEY = "pv_calibration_evidence"  # Storage key (namespace "solcast") for the calibration evidence
INVERTER_REST_TIMEOUT = 10  # Seconds to wait for a REST response before giving up (local network call, should be fast)
INVERTER_QUICK_UPDATE_SECONDS = 60  # Minimum seconds between quick inverter data updates, also the balance re-apply interval
BALANCE_CEILING_SHORTFALL_W = 100  # Grid shortfall (W) during a balancing hold that shows the peers are already giving all they can
BALANCE_CEILING_EXPIRY_SECONDS = 30 * 60  # How long a learned balancing rate ceiling is trusted before the configured rate is tried again
INVERTER_LIMIT_DEFAULT_W = 7500.0  # Standing inverter AC limit when the user has not configured inverter_limit
EXPORT_LIMIT_DEFAULT_W = 99999.0  # Standing export limit when the user has not configured export_limit - effectively unlimited
PREDBAT_MAX_CARS = 8  # Matches PK_MAX_CARS in prediction_kernel.cpp and the car_charging_rate/_1../_7 config items - the hard ceiling on num_cars
# A car_charging_now sensor that reports a charging power (in W, after unit conversion) rather than
# on/off counts as charging from this power: above a charger's standby draw (a GivEnergy charger has read 270W while
# suspended), below the smallest charge (about 1.4kW at 6A)
CAR_CHARGING_NOW_POWER_W = 500
# A car_charging_power reading at or below minus this many W is taken as a sensor using the wrong sign
# (negative while charging) and warned about; the 10 W is the same noise floor the power flow diagrams use (#6587)
CAR_CHARGING_POWER_NEGATIVE_W = 10
# Default state words that mean a car is planned to charge / is charging (car_charging_planned_response / car_charging_now_response)
CAR_CHARGING_PLANNED_RESPONSE = ["yes", "on", "enable", "true"]
CAR_CHARGING_NOW_RESPONSE = ["yes", "on", "enable", "true", "charging"]
# Planned Octopus dispatch sources the user asks for by hand - never cheap-rate slots, and, like every planned dispatch, dropped while Smart Control is off (#5339)
OCTOPUS_MANUAL_DISPATCH_SOURCES = ("bump-charge", "BOOST")
# A manually tracked car with no charge recorded keeps counting from up to this long ago, for energy its charger's history records late
CAR_MANUAL_SOC_LATE_MINUTES = 60
# A manually tracked car is only reset once its plugged-in sensor has read unplugged for this long - a charger reconnecting can read unplugged for a few minutes
CAR_MANUAL_SOC_UNPLUG_MINUTES = 10
# A manually tracked car with no car_charging_plugged sensor is reset once it has been idle - nothing charged, entered or written by the plan - for this long
CAR_MANUAL_SOC_IDLE_MINUTES = 12 * 60
# Charger energy counted for a manually tracked car is limited to car_charging_rate times the time elapsed, with this margin, plus a little slack for a coarse counter
CAR_MANUAL_SOC_RATE_MARGIN = 1.1
CAR_MANUAL_SOC_ENERGY_SLACK = 0.1
CAR_CHARGING_LIMIT_UNCAPPED = 9999.0  # Model-facing car charge limit (kWh) that makes predict()'s fill clamp inert - larger than any real car battery (#4967)
# The carbon component polls the Carbon Intensity API about every 4 hours for the 48 hours it publishes, so the
# forecast's reach decays below a 48 hour plan between polls as a matter of course. A fresh fetch reaching less than
# CARBON_FETCH_SHORT_HOURS is a genuine API shortfall and warns once per fetch; the per-cycle replication only warns
# once the forecast covers less than CARBON_WARN_COVERAGE_HOURS of the plan (#5964)
CARBON_FETCH_SHORT_HOURS = 47
CARBON_WARN_COVERAGE_HOURS = 24
DEBUG_ENABLE_MAX_HOURS = 2  # Auto-disable switch.predbat_debug_enable after this long left on, to bound the raw per-cycle debug.yaml disk writes it triggers (and the C++ kernel bypass it forces) if left on by accident - the rotating debug-history buffer covers longer-term history at a coarser interval instead
# How far ahead a manual override may be placed. The two horizons differ on purpose: a manual
# charge/export/freeze/demand slot is bounded by the plan, since Predbat can only act on a slot the
# plan reaches, whereas a rate override is future tariff data that only has to be REMEMBERED until
# the plan reaches it - e.g. an energy supplier announcing a free-electricity hour several days out.
# 7 days is the ceiling the 'Day HH:MM' selection format can express anyway.
MANUAL_TIME_MAX_MINUTES = 48 * 60
MANUAL_RATE_MAX_MINUTES = 7 * 24 * 60

# 240v x 100 amps x 3 phases / 1000 to kW / 60 minutes in an hour is the maximum kWh in a 1 minute period
MAX_INCREMENT = 240 * 100 * 3 / 1000 / 60
MINUTE_WATT = 60 * 1000

# The apps.yaml services that can be sent the charge/discharge rate as {power} - see utils.services_send_power()
POWER_SERVICES = ("charge_start_service", "charge_freeze_service", "discharge_start_service", "discharge_freeze_service")

INVERTER_TEST = False  # Run inverter control self test

# Sentinel values for an export window's target SoC/limit (export_limits_best and friends).
# A real target is any value below EXPORT_LIMIT_FREEZE, expressed as a percentage 0-100
# (see calc_percent_limit) with the fractional part sometimes encoding a low-power export rate.
# prediction_kernel.cpp hardcodes the same two literals independently (it can't import this
# file) - unlike PREDBAT_MAX_CARS/PK_MAX_CARS above, they aren't yet named there too, so a value
# change here needs the matching literals found and updated by hand, in lockstep with a parity
# revision bump and a rebuild of all platform binaries.
EXPORT_LIMIT_FREEZE = 99.0  # Hold SoC, export only genuine PV surplus - no forced discharge
EXPORT_LIMIT_IDLE = 100.0  # Export window disabled entirely

# Export modes - the three states an export window can be in. These name what the packed value
# above already encodes; they are the vocabulary the rest of the code should ask in, rather than
# each caller re-deriving intent by comparing against the two sentinels (which several modules
# currently do, inconsistently). See export_mode_of()/export_target_of()/export_power_of() in
# utils.py for the accessors that read them.
EXPORT_MODE_TARGET = 0  # Force export down to a target SoC percentage, optionally at reduced power
EXPORT_MODE_FREEZE = 1  # Hold SoC, export only genuine PV surplus
EXPORT_MODE_IDLE = 2  # Window disabled entirely

# Curtailment on a negative export price (curtail_on_negative_export_price, issue #3986). The names are the select's
# options; the numbers are what the prediction loop and the C++ kernel (PK_CURTAIL_* in prediction_kernel.cpp) compare
# against, so a change here needs the kernel literals, KERNEL_ABI_VERSION and the parity revision changed with it.
CURTAIL_MODE_OFF = 0  # No curtailment modelled
CURTAIL_MODE_EXCESS = 1  # Negative export rate: grid export blocked, PV still charges the battery and serves the house
CURTAIL_MODE_SOLAR_OFF = 2  # Negative export rate: PV off
CURTAIL_MODE_EXCESS_NEGATIVE_BUY = 3  # As CURTAIL_MODE_EXCESS, and PV off in a charge window (charging or holding) at a negative import rate
CURTAIL_MODE_NAMES = ["off", "curtail_excess", "solar_production_off", "curtail_excess_and_negative_buy"]
# Curtailment control states (PR C prototype): what the plan wants an automation to do with export and with solar this
# slot. Export: "filling" lets PV the battery is still taking pass (AC-coupled sites), "block" holds export at zero.
# Solar: "headroom" limits PV to the DC charge headroom while the grid charges a hybrid, "off_full" turns PV off.
CURTAIL_EXPORT_OFF = "off"
CURTAIL_EXPORT_FILLING = "filling"
CURTAIL_EXPORT_BLOCK = "block"
CURTAIL_SOLAR_OFF = "off"
CURTAIL_SOLAR_HEADROOM = "headroom"
CURTAIL_SOLAR_OFF_FULL = "off_full"
# Plan PV colour for a slot where solar is held back under curtail_on_negative_export_price (lilac; see docs/predbat-plan-card.md)
PV_COLOR_CURTAILED = "#C8A2C8"

# Export status - which kind of export is actually running right now, published as the export_status
# attribute of the exporting binary sensor. These describe what the inverters were told to do this
# cycle (which the planner's window mode above does not, as an export window can be held or
# disabled), and are what the UI reads to tell the two apart at a glance (#5125).
EXPORT_STATUS_NONE = "none"  # Not exporting
EXPORT_STATUS_TARGET = "target"  # Active export - discharging stored capacity to the grid
EXPORT_STATUS_FREEZE = "freeze"  # Freeze export - exporting PV surplus only, stored capacity held

# Full export power - the power level a target window exports at unless the planner has chosen a
# reduced rate. 1.0 = the inverter's configured maximum export rate.
FULL_EXPORT_POWER = 1.0

# Export power levels the planner tries for a low-power target export, as a fraction of full rate.
# These are the powers themselves, not the packed fractions they used to be written as: the
# encoding stores 1 - power, so the old ladder's 0.3/0.5/0.7 meant 70%/50%/30% rate and read
# backwards at the call site.
LOW_EXPORT_POWER_LEVELS = [0.7, 0.5, 0.3]

# Schema version for the debug yaml dump and the persisted plan. Bump when a field's *shape*
# changes, not when one is added or removed - a reader can detect those itself, but it cannot tell
# a new encoding from an old one when both are, say, a list of numbers. Absent means "before
# versioning", which is any dump written before this was introduced; those are still read, so a
# bug report from an older release keeps working (see export_limit_from_stored).
DEBUG_SCHEMA_VERSION = 1

# Create an array of times in the day in 5-minute intervals
BASE_TIME = datetime.strptime("00:00:00", "%H:%M:%S")
OPTIONS_TIME = [((BASE_TIME + timedelta(seconds=minute * 60)).strftime("%H:%M:%S")) for minute in range(0, 24 * 60, 5)]

# Inverter modes
PREDBAT_MODE_OPTIONS = ["Monitor", "Control SOC only", "Control charge", "Control charge & discharge"]
PREDBAT_MODE_MONITOR = 0
PREDBAT_MODE_CONTROL_SOC = 1
PREDBAT_MODE_CONTROL_CHARGE = 2
PREDBAT_MODE_CONTROL_CHARGEDISCHARGE = 3

# The states a run can end in, as execute.py writes them to predbat.status. Each can be followed by its
# qualifiers - ", Hold for car", " (Holiday)", " [Freeze exporting]", " [Alert]". A run that raised a
# warning records its state after it in square brackets ("Warn: ... [Exporting]"), and the History view
# only reads a trailing bracket as the run's state when it starts with one of RUN_STATE_NAMES, as warning
# text can end in brackets of its own. execute.py uses these names rather than literals so the two can't
# drift apart: a state missing from RUN_STATE_NAMES would read as no state in History during a warning.
RUN_STATE_DEMAND = "Demand"
RUN_STATE_CHARGING = "Charging"
RUN_STATE_FREEZE_CHARGING = "Freeze charging"
RUN_STATE_HOLD_CHARGING = "Hold charging"
RUN_STATE_EXPORTING = "Exporting"
RUN_STATE_FREEZE_EXPORTING = "Freeze exporting"
RUN_STATE_HOLD_EXPORTING = "Hold exporting"
RUN_STATE_CROSS_CHARGING = "Cross-charging"
RUN_STATE_HOLD_FOR_CAR = "Hold for car"
RUN_STATE_HOLD_FOR_IBOOST = "Hold for iBoost"
RUN_STATE_READ_ONLY = "Read-Only"
RUN_STATE_CALIBRATION = "Calibration"

# Predbat's core charge/export status strings, ordered most-active-first. Used two ways: execute.py
# resolves one headline status across a multi-inverter fleet (#4446), and output.py breaks a tie when
# a history slot's dominant state is ambiguous - e.g. an even split between two states (#4843). Both
# need the same answer to "which of these two states is the more significant one to show".
CHARGE_STATE_PRECEDENCE = [RUN_STATE_CHARGING, RUN_STATE_FREEZE_CHARGING, RUN_STATE_HOLD_CHARGING]
EXPORT_STATE_PRECEDENCE = [RUN_STATE_EXPORTING, RUN_STATE_FREEZE_EXPORTING, RUN_STATE_HOLD_EXPORTING]

RUN_STATE_NAMES = [RUN_STATE_DEMAND] + CHARGE_STATE_PRECEDENCE + EXPORT_STATE_PRECEDENCE + [RUN_STATE_CROSS_CHARGING, RUN_STATE_HOLD_FOR_CAR, RUN_STATE_HOLD_FOR_IBOOST, RUN_STATE_READ_ONLY, RUN_STATE_CALIBRATION]

# The status a run records when it completed but a component failed. predbat.py writes it and the
# History view (output.split_status_warning) unwraps the run's own status back out of it, so both
# read the wording from here.
COMPONENT_ERROR_STATUS_PREFIX = "Error: Complete run status "
COMPONENT_ERROR_STATUS_SUFFIX = " with component errors: "

# Home Assistant rejects entity states over 255 characters
STATUS_STATE_MAX_LENGTH = 255

# A log text that repeats (an API response, an Intelligent slot list) is logged in full again after this long, so
# the full text is never only in a rotated-out log file; in between it is logged as one short line
REPEAT_FULL_LOG_SECONDS = 3600

# The default mcp_secret. It is published in the source and the docs, so the MCP server refuses to run with it (#5847)
MCP_DEFAULT_SECRET = "predbat_mcp_secret"

# Names of the temperature scales, after temperature_scale() has stripped degree marks and case
TEMPERATURE_SCALES = {"c": "C", "celsius": "C", "f": "F", "fahrenheit": "F", "k": "K", "kelvin": "K"}

# The rate sources fetch_sensor_data() and Compare try, highest priority first: the first group that has a key set in
# apps.yaml (or in a Compare tariff) is used, and the first key of the group names the source. The basic rates_import /
# rates_export lists are not here, they are the fallback when no source gives any rates.
# The Octopus and Kraken components auto-configure metric_octopus_import / metric_octopus_export, so they must leave alone
# any source ranked below that which the user set, see rate_sources_below_octopus() in utils.py
RATE_SOURCES = {
    "import": [
        ("rates_import_octopus_url",),
        ("metric_octopus_import",),
        ("metric_spot_import",),
        ("metric_energidataservice_import",),
        ("metric_stromligning_import_today", "metric_stromligning_import_tomorrow"),
    ],
    "export": [
        ("rates_export_octopus_url",),
        ("metric_octopus_export",),
        ("metric_spot_export",),
        ("metric_energidataservice_export",),
        ("metric_stromligning_export_today", "metric_stromligning_export_tomorrow"),
    ],
}
# A force hold starts this long before a car slot the plan has cancelled for an export, so the charger is stopped before
# whoever drives it (Octopus, say) starts the charge; binary_sensor.predbat_car_charging_cancelled turns on as early
FORCE_HOLD_LEAD_MINUTES = 5
