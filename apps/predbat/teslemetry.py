# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
"""Tesla Powerwall integration via the Teslemetry API.

Teslemetry (https://api.teslemetry.com) proxies the Tesla Fleet API using the
same URI paths, authenticated with a static customer-supplied token (BYOK).
The base URL is configurable so a direct Fleet API connection can be swapped
in later without changing this component.

Data path:  polls live_status (power flows + SOC), site_info (capacity) and
calendar_history (daily energy) and publishes predbat_teslemetry_* sensors.
Control path: exposes fox-style virtual schedule entities (charge/discharge window
time selects, SoC numbers, enable switches, a reserve number and an atomic write
button) that inverter.py programs directly via the TESLA inverter type. Because the
Powerwall has no native scheduler, run() acts as one: each cycle it evaluates the
committed windows against the wall clock and live SOC and asserts the resulting
device tuple (tariff / export rule / grid charging / backup reserve / operation
mode) through deduped write-on-change commands, so unchanged cycles cost no
Teslemetry command credits and failed writes self-retry. All emulator writes are
gated on Predbat's set_read_only configuration.
"""

import argparse
import asyncio
import copy
import json
import os
import sys
from datetime import datetime, timezone

import aiohttp

from bindings import INVERT_SETTINGS, SUMMED_SETTINGS, WRITTEN_TUNING, slot_value
from component_base import ComponentBase, writes
from control_monitor import MODE_DEMAND
from coordinator import inverter_record
from mock_base import MockBase
from oauth_mixin import OAuthMixin

TESLEMETRY_DEFAULT_URL = "https://api.teslemetry.com"
TESLEMETRY_TIMEOUT = 30
TESLEMETRY_RETRIES = 3
LIVE_POLL_SECONDS = 120
# Daily energy totals are polled every 5 minutes: Predbat derives its 5-minute energy buckets from
# the change in these cumulative counters, so they must keep pace with the plan interval. The
# calendar_history response is large (there is no smaller "totals only" endpoint - the library's
# energy_history() just wraps calendar_history), so its payload is truncated in the debug log.
ENERGY_POLL_SECONDS = 300
# How often run() re-asserts the whole device tuple (export rule, grid charging, reserve, mode)
# with force=True, bypassing _apply_command's write-on-change dedupe. A Powerwall can silently stop
# honouring a standing tuple while still reading that tuple back correctly over site_info (GH#5157),
# so no read-back comparison can detect the drift and the transition-based self-heal never fires
# while Predbat legitimately wants the same state for hours (the Demand/idle case). A blind periodic
# re-assert is the only correction available. 2 hours bounds the stall at roughly one solar window
# while costing at most 3 extra commands per fire (~36/day worst case), and is long enough not to
# fight a user who has just changed mode in the Tesla app.
FORCED_ASSERT_SECONDS = 2 * 60 * 60
# site_info is re-read this often for the device's own backup reserve, operation mode, export rule and
# grid charging. When one differs from what Predbat last wrote, the write dedupe is cleared so the same cycle re-sends Predbat's
# value. Without it a reserve changed behind Predbat's back - by the Tesla app or a home automation -
# stands until the next forced re-assert, up to FORCED_ASSERT_SECONDS later, and a reserve left above the
# live SoC blocks every export until then. The same read refreshes the export permission, so a fix made by
# the installer lifts that restriction too (GH#5710).
SITE_INFO_RECHECK_SECONDS = 60 * 60
# The first re-read comes this soon after the boot read instead. A previous Predbat process can still be
# running while this one starts (a rolling restart) and write the reserve just after this one read it;
# by now that process has stopped, so this read sees what it left behind.
SITE_INFO_BOOT_RECHECK_SECONDS = 5 * 60
# A battery export Predbat did not ask for (GH#6381) is detected by the control-failure monitor as a Demand
# failure, for every inverter type. While the Powerwall is in one, its own settings are read back from
# site_info at once, and again at this interval while it lasts. Evidence only: nothing is re-sent, because
# which write a Powerwall acts on in this state is not established. The monitor judges each 30-minute slot
# afresh, with a grace period at its start, so the episode only ends once no failure has been reported for
# this long.
UNPLANNED_EXPORT_RECHECK_SECONDS = 30 * 60
UNPLANNED_EXPORT_END_SECONDS = 15 * 60
# A charge window the Powerwall is not acting on. A Powerwall 3 has been seen to accept the charge tuple and
# report it back correctly over site_info, yet stay idle for hours, most often on returning to a charge after an
# export slot; re-sending the same tuple got it charging again. Without this the only re-send is the
# FORCED_ASSERT_SECONDS one, up to two hours later. So while a charge is wanted and live_status shows the battery
# charging at less than CHARGE_STALL_W, the full tuple and tariff are re-sent with the dedupe bypassed after
# CHARGE_STALL_SECONDS, and again every CHARGE_STALL_RETRY_SECONDS for as long as it stays idle.
CHARGE_STALL_W = 200
CHARGE_STALL_SECONDS = 10 * 60
CHARGE_STALL_RETRY_SECONDS = 30 * 60
# The write-dedupe cache keys a stall re-send clears so every write goes out again. Each is refilled only by its
# own successful write, so one that fails is retried alone on the next cycle rather than the whole tuple.
CHARGE_STALL_RESEND_KEYS = ("operation_mode", "backup_reserve", "export_rule", "grid_charging", "tariff")
# components.net_meter_mode value of a site whose installer-level export permission (Tesla One >
# Import & Export Limits) allows battery export. Any other value, or the key missing, means solar only.
NET_METER_MODE_BATTERY_OK = "battery_ok"
# Approximate usable capacity per Powerwall unit (kWh), used only to ESTIMATE soc_max when the API
# exposes no capacity field at all (observed on some Powerwall 3 firmware, whose site_info and
# live_status omit total_pack_energy/nameplate_energy/energy_left). Users can override soc_max in apps.yaml.
# Powerwall 1 (6.4 kWh) is told apart from Powerwall 2/3 (13.5 kWh) by its much lower inverter power
# (~3.3 kW vs ~5 kW / ~11.5 kW), since nameplate_power is exposed even when capacity is not.
POWERWALL_PACK_KWH = 13.5
POWERWALL_1_PACK_KWH = 6.4
POWERWALL_1_MAX_POWER = 3500  # Per-unit nameplate power at/below this is treated as a Powerwall 1.
# Charge rate per battery unit (expansion packs count), capped at nameplate_power. Tesla reports no usable
# charge rating: a Powerwall 3's batteries[] lists only expansion packs, every rating zero, and a Powerwall
# 2's 5.5 kW nameplate_max_charge_power overstates it. Fleet data (GH#5275): 5.0 kW on every single Powerwall 3
# whatever its nameplate, ~9.8 kW with one expansion, the 11 kW nameplate with two, ~5.04 kW per Powerwall 2
# unit - and solar charging stops at the same figure.
POWERWALL_CHARGE_PER_UNIT_W = 5000
# Lowest backup reserve a Powerwall accepts, on the same basis as live_status percentage_charged (the app's
# percentage, which already hides the buffer Tesla keeps below 0%). Bound as battery_min_soc.
TESLA_MIN_RESERVE = 0
# Settings whose apps.yaml value wins over the Powerwall's, as the previous automatic configuration bound them with
# set_arg_auto(overwrite=False) (GH#5275). inverter_limit_charge was bound that way too, but is reported tuning
# (bindings.WRITTEN_TUNING), whose user value the coordinator keeps already.
TESLEMETRY_KEEP_USER_SETTINGS = ("soc_max", "battery_rate_max", "inverter_limit", "export_limit", "battery_min_soc")
# The limits bound only when fetch_site_info() published their sensor
TESLEMETRY_LIMIT_SETTINGS = ("battery_rate_max", "inverter_limit", "inverter_limit_charge", "export_limit")
# inverter_type values (lowercased) of a slot written by hand for a Powerwall: the HA Tesla templates use TESLA
TESLEMETRY_INVERTER_TYPES = ("tesla",)

# The TESLA INVERTER_DEF row's behaviour, stated in every discovery record so the record alone rebuilds
# the row (coordinator.inverter_definition()). A reserve set above the live SoC is met from the grid,
# hence reserve_above_soc_charges_from_grid; and no reserve between 80 and 100 is honoured, hence
# reserve_full_only_above_80 (GH#6046).
TESLA_CAPABILITIES = {
    "support_charge_freeze": True,
    "support_discharge_freeze": False,
    "support_feedin_first": False,
    "can_span_midnight": False,
    "charge_discharge_with_rate": False,
    "charge_control_immediate": False,
    "target_soc_used_for_discharge": True,
    "reserve_above_soc_charges_from_grid": True,
    "reserve_full_only_above_80": True,
    # No export window shorter than this, as the device takes a couple of minutes to act on one (GH#6434)
    "min_export_minutes": 10,
}
# max/min_site_meter_power_ac report "no limit" as +/-1e9
SITE_METER_UNLIMITED = 1_000_000

OPERATION_MODES = ["self_consumption", "autonomous", "backup"]
EXPORT_RULES = ["never", "pv_only", "battery_ok"]
# Large nested tariff structures that are never worth republishing - hidden from both the debug log
# summary and the site_info review entity.
TARIFF_BLOB_KEYS = ("tariff_content", "tariff_content_v2")
# tou_settings.optimization_strategy: the OTHER dial the Fleet API exposes alongside the tariff itself,
# deciding whether Time-Based Control actually acts on price. "balanced" (the device default, and what
# is left in place if this is never sent) only discharges to offset house load and never exports stored
# energy for price, no matter how attractive the pushed sell rate is; "economics" is the strategy that
# exports for price. See GH#4600.
TARIFF_OPTIMIZATION_STRATEGY = "economics"

REAL_TIERS = ["SUPER_OFF_PEAK", "OFF_PEAK", "PARTIAL_PEAK"]
BOOST_TIER = "ON_PEAK"
SLOTS_PER_DAY = 48
SLOT_MINUTES = 30

# Signal-tariff control mode (GH#4892). In this mode the pushed tariff stops describing real prices
# and becomes a control signal saying when Predbat wants energy moved, so Tesla's own optimiser runs
# the charge and reaches the full rate that reserve-driven charging cannot. Three fixed bands,
# written identically to every day of the week, so there is no day-of-week arithmetic and no re-push at
# midnight. The tariff is a function of the committed windows and, while an export runs, of the clock:
# the export band reaches at most 30 minutes ahead and steps forward every 20 minutes (GH#4887).
SIGNAL_CHEAP_TIER = "SUPER_OFF_PEAK"
SIGNAL_BASE_TIER = "PARTIAL_PEAK"
SIGNAL_PEAK_TIER = BOOST_TIER
# GBP/kWh. Buy and sell match inside each window so the optimiser can never profit by charging to
# re-export within the same band (the same invariant the real-rate path keeps by mirroring the boost
# onto the buy side). The 0p sell floor outside both windows means deferring an export past its
# window end earns nothing at all, rather than merely less.
SIGNAL_BUY_PRICES = {SIGNAL_CHEAP_TIER: 0.0, SIGNAL_BASE_TIER: 0.5, SIGNAL_PEAK_TIER: 1.0}
SIGNAL_SELL_PRICES = {SIGNAL_CHEAP_TIER: 0.0, SIGNAL_BASE_TIER: 0.0, SIGNAL_PEAK_TIER: 1.0}
# A running export window goes into the signal tariff at most this far ahead (GH#4887). Given a long
# flat band, Tesla's optimiser can cover the house first and leave the export until the end, losing
# part of it; it does not do that within a short one.
EXPORT_BAND_LOOKAHEAD_MINUTES = 30
# The band end moves forward this much at a time, i.e. once only LOOKAHEAD - STEP (10) minutes are left.
EXPORT_BAND_STEP_MINUTES = 20
# Every export band edge sits on a boundary of this many minutes.
BAND_ALIGN_MINUTES = 5
# Percent below the charge target that still counts as being at it. A freeze charge arrives as a
# charge window whose target is the SOC at the moment execute.py wrote it, so house load can drop SOC
# a fraction below that before the next cycle - without a deadband the state would flip out of hold
# and import against the 0p band.
SIGNAL_HOLD_DEADBAND_PERCENT = 1
# The only reserve above 80 that Tesla still accepts: since firmware 25.18.4, 81-99 snap to 80.
SIGNAL_HOLD_RESERVE = 100
# Highest reserve below the snap band. A hold or reserve request in 81-99 goes through _settable_reserve(),
# which sends 80 or 100 instead, so for those the device's snap direction does not matter. The real-rate
# (teslemetry_tbc_control off) charge window is the exception: it sends its charge target as asked, so a
# target in 81-99 still reaches the device and is snapped there - which way is not settled (see
# set_backup_reserve). Either way what Predbat models and what the battery honours must agree, which is the
# divergence GH#4953/#4956 fixed for the reserve floor generally.
SIGNAL_MAX_SETTABLE_RESERVE = 80
# A hold request at or above this is sent as SIGNAL_HOLD_RESERVE: the battery is close to full, so the
# top-up a 100% reserve makes from the grid is the smaller deviation from the plan (GH#6046).
SIGNAL_HOLD_ROUND_UP_PERCENT = 97
# A hold request in the band below that is held at SIGNAL_MAX_SETTABLE_RESERVE, letting the battery cover
# the house, and topped back up to the hold level with SIGNAL_HOLD_RESERVE once the SOC falls more than
# this many percent below it (GH#6046).
SIGNAL_HOLD_TOP_UP_PERCENT = 3
# The hold _settable_reserve() is keeping is saved so a restart keeps it, re-saved this often while a hold
# runs, and trusted after a restart only if it is younger than HOLD_STATE_MAX_AGE_SECONDS.
HOLD_STATE_REFRESH_SECONDS = 5 * 60
HOLD_STATE_MAX_AGE_SECONDS = 30 * 60
# Tesla's cloud refreshes live_status percentage_charged only about every 5 minutes, while battery_power changes on
# every poll and the response timestamp is only the time of the request. During a 6 kW export that left the reading
# about 4% behind, so a target-based stop overshot. A changed reading is taken as fresh and battery_power integrated
# from there, downwards only (see soc_estimate); past this many seconds without a fresh reading the estimate stops projecting, so a feed that has
# stopped updating cannot run it away.
SOC_ESTIMATE_HORIZON_SECONDS = 10 * 60
# Predbat's commits and reserve writes are asserted only once none has arrived for this long, so a state that is
# replaced a second or two later never reaches the device. Predbat disables a charge window before it moves it, and
# on the first cycle after a restart; sent as they came, those were a self_consumption mode write with an autonomous
# one 1-2 seconds behind it, and the Powerwall sometimes kept the first and discharged into the car (GH#6925).
COMMIT_SETTLE_SECONDS = 5
# site_info is re-read this long after a mode change, to catch a Powerwall that accepted the write and did not act on it
MODE_READBACK_SECONDS = 60
# A hold that starts just after a charge is asked for at the last percentage_charged, which can be several minutes of
# charging behind. The reserve is raised once for what the battery took in since (_update_hold_lift), but only for a
# request within this many percent of the level worked out: any further below it is a reserve setting, not a hold.
HOLD_LIFT_MAX_PERCENT = 5
# The raised reserve is dropped after this long if Predbat has not written its own from a newer reading by then
HOLD_LIFT_SECONDS = 15 * 60

OPTIONS_TIME_FULL = ["{:02d}:{:02d}:00".format(hour, minute) for hour in range(24) for minute in range(60)]

DEFAULT_SCHEDULE = {
    "reserve": 20,
    "charge": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "enable": 0},
    "discharge": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 10, "enable": 0},
}


class TeslemetryAPI(ComponentBase, OAuthMixin):
    """Tesla Powerwall component using the Teslemetry (or Fleet) REST API."""

    automatic_unavailable_warned = False  # Warned that there is no coordinator to configure the Powerwall
    automatic_check_logged = frozenset()  # The checker's lines already logged, replaced (never mutated) as lines are added
    EXPORT_SELL_RATE = 0.50  # GBP/kWh synthetic high sell price to force export now.
    DEFAULT_IMPORT_RATE = 0.28
    DEFAULT_EXPORT_RATE = 0.15
    # Single source of truth for teslemetry_tbc_control's default (GH#5186), used by initialize() and by
    # the defensive getattr() fallbacks in evaluate_schedule/sync_tariff so they cannot drift apart and
    # silently select the non-default path. COMPONENT_LIST's "default" must match; the registry keeps a
    # literal because components.py imports component modules lazily, and a test pins the two together.
    DEFAULT_TBC_CONTROL = True

    def initialize(self, key="", site_id="", base_url=TESLEMETRY_DEFAULT_URL, automatic=False, tbc_control=DEFAULT_TBC_CONTROL, hybrid=None, battery_export=None, auth_method=None, token_expires_at=None, token_hash=None, **kwargs):
        """Initialise the Teslemetry component from configuration.

        Args:
            key: Bearer token. In the default api_key mode this is the static Teslemetry token; in oauth
                mode (direct Tesla Fleet API) it is the OAuth access token, refreshed via OAuthMixin.
            site_id: Optional Tesla energy site id, or list of ids, used to FILTER the sites discovered
                from /api/1/products. Empty means "use whatever the account returns". The active site is
                resolved by discovery in run(); for now only the first matching site is used.
            base_url: REST API base URL (Teslemetry by default, swappable for a direct Fleet API connection;
                in oauth mode set this to the regional Fleet endpoint).
            automatic: Automatically configure Predbat's inverter args to use this component (fox-style).
            tbc_control: teslemetry_tbc_control, on by default (GH#5186). When set, evaluate_schedule and
                sync_tariff take the signal-tariff / Time-Based Control path - see GH#4892; False opts
                back into the real-rate tariff and reserve-driven charging.
            hybrid: teslemetry_hybrid - True/False forces the discovery record's hybrid value, from which discovery
                sets Predbat's inverter_hybrid; unset (None) decides from the Powerwall model (on for a Powerwall 3,
                off otherwise) - see _discovery_hybrid().
            battery_export: teslemetry_battery_export - True/False forces whether the Powerwall is treated as
                permitted to export battery energy; unset (None) decides from site_info's net_meter_mode.
            auth_method: "api_key" (default, static Teslemetry token) or "oauth" (direct Fleet API; token
                refresh is driven externally by predbat.com via OAuthMixin's oauth-refresh edge function).
            token_expires_at: OAuth access-token expiry (ISO string or epoch); only used in oauth mode.
            token_hash: Server-computed token hash echoed back to the oauth-refresh function for dedup.
            kwargs: Reserved for future control-path configuration (accepted and ignored here).
        """
        self.api_key = key
        # OAuth support (mirrors Fox/Kraken/Solis): in oauth mode the refresh chain is owned by
        # predbat.com's oauth-refresh edge function - this component only holds/refreshes the access token.
        self._init_oauth(auth_method, key, token_expires_at, "tesla")
        if token_hash:
            self.token_hash = token_hash
        # site_id acts as a filter over the sites discovered from /api/1/products (see discover_site),
        # not a hardcoded target. It may be a single id, a list of ids, or empty (use all account sites).
        if isinstance(site_id, (list, tuple)):
            self.site_filter = [str(entry) for entry in site_id if entry not in (None, "")]
        elif site_id:
            self.site_filter = [str(site_id)]
        else:
            self.site_filter = []
        self.site_id = ""  # Resolved from discover_site() in run().
        self.base_url = base_url
        self.api_auth_failed = False
        self.last_live_poll = 0
        self.last_energy_poll = 0
        # Seeded to 0 (run()'s `seconds` clock also starts at 0 at process start) so the first forced
        # re-assert lands FORCED_ASSERT_SECONDS after startup rather than on the boot cycle, leaving
        # the dedupe cache fetch_site_info seeds from the device to do its job on that first assert.
        self._last_forced_assert = 0
        # Charge-stall re-send (CHARGE_STALL_SECONDS): the last live battery power, when the stall began and when it was last re-sent
        self._live_battery_power = None
        self._charge_stall_since = None
        self._charge_stall_resent_at = None
        self.site_info_done = False
        self.last_soc = None
        self.last_live_status = {}  # The last live_status response, for check_unplanned_export()
        # An unplanned battery export (GH#6381), while the control-failure monitor has the Powerwall in a Demand
        # failure: the run() seconds it was first seen, when the device settings were last read back (None outside
        # one), when the monitor last stopped reporting it (None while it does), and its peak
        self._unplanned_export_since = None
        self._unplanned_export_clear_since = None
        self._unplanned_export_checked = None
        self._unplanned_export_peak_w = 0
        self.soc_max_real = False  # True once soc_max is published from a real device value (not the estimate).
        self.reset_soc_estimate()
        self._last_sent = {}
        # Commits waiting to be asserted (_request_assert): a count that says which is the latest, and when it was made
        self._assert_request = 0
        self._assert_requested_at = None
        self._assert_lock = asyncio.Lock()
        self._mode_changed_at = None  # When a new operation mode was last sent, until it has been read back
        # The reserve raised at the start of a hold that follows a charge, as (percent, when), and whether a charge has run since the last hold
        self._hold_lift = None
        self._charged_since_hold = False
        self._device_drift = {}  # Setting -> (Predbat's value, device's value) last seen differing, see _accept_device_value
        self.automatic = automatic
        self.automatic_done = False
        self.tbc_control = tbc_control
        # teslemetry_hybrid is a boolean in APPS_SCHEMA; unset reaches here as None, meaning "decide from the model"
        self.hybrid_override = hybrid if isinstance(hybrid, bool) else None
        # teslemetry_battery_export follows the same convention: unset is None, "decide from site_info"
        self.battery_export_override = battery_export if isinstance(battery_export, bool) else None
        self.battery_export_permitted = True  # Until site_info says otherwise, set by update_battery_export_permitted
        self._battery_export_warned = False
        self._battery_export_reported = None  # The value last logged, so the Info line appears on each change only
        self._hybrid_reported = None  # The hybrid value last logged by _log_hybrid_reason(), for the same reason
        self._last_site_info_check = 0
        self._boot_recheck_done = False  # The first re-read comes SITE_INFO_BOOT_RECHECK_SECONDS after boot
        self.battery_type = None  # components.battery_type from site_info: solar_powerwall (PW3) or ac_powerwall (PW2)
        self.powerwall_3 = False  # battery_type solar_powerwall AND a "Powerwall 3" gateway, set by fetch_site_info
        # Held from site_info for the discovery catalogue only (build_discovery()): the hardware list and
        # the figures the site itself reports. Nothing Teslemetry controls reads them.
        self.site_components = {}
        self.site_ratings = {}
        self.site_version = None
        self._reserve_band_warned = False
        # The hold a band reserve is kept near, and whether a top-up towards it is running (_settable_reserve)
        self._hold_level = None
        self._hold_topping_up = False
        # Which hold set the level ("reserve", or "target:<n>" for a hold at a charge target), whether the state
        # has changed since it was saved, and when it was saved - so a restart can pick the hold up again
        self._hold_kind = None
        self._hold_dirty = False
        self._hold_saved_at = None
        self.schedule = copy.deepcopy(DEFAULT_SCHEDULE)
        self.pending_schedule = copy.deepcopy(DEFAULT_SCHEDULE)
        self.schedule_loaded = False
        self.log("Info: TeslemetryAPI initialising site filter={}".format(self.site_filter or "all account sites"))
        self.log(
            "Info: Teslemetry control drift-correction re-reads the device's reserve, mode, export rule and grid charging {} minutes after start and every {} minutes, backed by a forced re-assert of the full device tuple and tariff every {} minutes".format(
                SITE_INFO_BOOT_RECHECK_SECONDS // 60, SITE_INFO_RECHECK_SECONDS // 60, FORCED_ASSERT_SECONDS // 60
            )
        )
        self.register_control_entities()

    def entity(self, suffix, domain="sensor"):
        """Build a prefixed virtual entity id for this component."""
        return "{}.{}_teslemetry_{}".format(domain, self.prefix, suffix)

    def _bearer_token(self):
        """Return the bearer token: the refreshable OAuth access token in oauth mode, else the static key."""
        return self.access_token if self.auth_method == "oauth" else self.api_key

    async def _request(self, method, path, json_body=None, _retry_after_refresh=False):
        """Make a Teslemetry REST request, returning parsed JSON or None on failure.

        In oauth mode the access token is refreshed before the call (via OAuthMixin, which delegates to
        predbat.com's oauth-refresh edge function) and a single refresh-and-retry is attempted on a 401.
        """
        if self.auth_method == "oauth" and not _retry_after_refresh:
            if not await self.check_and_refresh_oauth_token():
                self.api_auth_failed = True
                self.log("Warn: Teslemetry OAuth token refresh failed on {} - skipping API call".format(path))
                return None
        url = "{}{}".format(self.base_url, path)
        headers = {"Authorization": "Bearer {}".format(self._bearer_token()), "Content-Type": "application/json"}
        timeout = aiohttp.ClientTimeout(total=TESLEMETRY_TIMEOUT)
        for attempt in range(TESLEMETRY_RETRIES):
            try:
                async with self.http_session(timeout=timeout) as session:
                    async with session.request(method, url, headers=headers, json=json_body) as resp:
                        if resp.status == 401 and self.auth_method == "oauth" and not _retry_after_refresh:
                            # Force one token refresh and retry the request with the new access token.
                            if await self.handle_oauth_401():
                                return await self._request(method, path, json_body=json_body, _retry_after_refresh=True)
                        if resp.status in (401, 403):
                            self.api_auth_failed = True
                            if self.auth_method == "oauth":
                                # OAuth mode calls the Tesla Fleet API directly; Teslemetry is not involved
                                self.log("Warn: Tesla Fleet API rejected the OAuth token ({}) on {} - reconnect Tesla if this persists".format(resp.status, path))
                            else:
                                self.log("Warn: Teslemetry auth failed ({}) on {} - token revoked or subscription lapsed".format(resp.status, path))
                            return None
                        if resp.status == 429:
                            self.log("Warn: Teslemetry rate limited on {} attempt {}".format(path, attempt + 1))
                            await asyncio.sleep(2 ** (attempt + 1))
                            continue
                        if resp.status >= 400:
                            body = await resp.text()
                            self.log("Warn: Teslemetry HTTP {} on {}{}: {}".format(resp.status, path, self._body_for_log(json_body), body[:200]))
                            return None
                        self.api_auth_failed = False
                        result = await resp.json()
                        # Log the raw response so live output can be cross-checked against the parsing
                        # here (beta debugging aid), with the bulky history time_series and tariff/rate
                        # blocks summarised so the endpoints stay readable without a wall of data. A
                        # command's body is logged with it, so a log shows what the device was told (GH#6381).
                        self.log("Info: Teslemetry API {} {}{} status {} response: {}".format(method, path, self._body_for_log(json_body), resp.status, json.dumps(self._summarize_for_log(result), default=str)))
                        return result
            except (aiohttp.ClientError, asyncio.TimeoutError) as err:
                self.log("Warn: Teslemetry network error on {} attempt {}: {}".format(path, attempt + 1, err))
                await asyncio.sleep(2**attempt)
        return None

    async def discover_site(self):
        """Resolve the active energy site id from /api/1/products, filtered by the configured site_id(s).

        The account's products are fetched and reduced to energy sites (products carrying an
        `energy_site_id`; vehicles and other products are ignored). If a site_id filter is configured,
        only matching sites are kept. For now a single site is supported, so the first remaining
        candidate is used and any others are logged (full multi-site support is a follow-up).

        Sets self.site_id and returns True on success; returns False (leaving site_id empty) when the
        products read fails or no site matches, so run() retries on a later cycle.
        """
        data = await self._request("GET", "/api/1/products")
        if not data:
            return False
        candidates = []
        for product in data.get("response", []) or []:
            if not isinstance(product, dict):
                continue
            site = product.get("energy_site_id")
            if site is None:
                continue
            site = str(site)
            if self.site_filter and site not in self.site_filter:
                continue
            candidates.append(site)
        if not candidates:
            if self.site_filter:
                self.log("Warn: Teslemetry none of the configured site ids {} were found in the account products".format(self.site_filter))
            else:
                self.log("Warn: Teslemetry no energy sites found on the account")
            return False
        if len(candidates) > 1:
            self.log("Info: Teslemetry {} sites available {} - using the first ({}); multi-site is a follow-up".format(len(candidates), candidates, candidates[0]))
        self.site_id = candidates[0]
        self.log("Info: Teslemetry using energy site id {}".format(self.site_id))
        return True

    @staticmethod
    def _summarize_for_log(data):
        """Return a copy of an API response with bulky fields summarised for logging.

        The calendar_history time_series (and SmartBreakerEnergyLogs) and the site_info tariff blocks
        are huge; replace them with a short placeholder (entry count / tariff code) so the log shows
        which endpoint returned what without dumping ~150 KB of history or a full ToU rate table.
        """
        if not isinstance(data, dict) or not isinstance(data.get("response"), dict):
            return data
        response = dict(data["response"])
        for key in ("time_series", "SmartBreakerEnergyLogs"):
            if isinstance(response.get(key), list):
                response[key] = "[{} entries hidden]".format(len(response[key]))
        for key in TARIFF_BLOB_KEYS:
            if isinstance(response.get(key), dict):
                response[key] = "[hidden, code={}]".format(response[key].get("code"))
        return {"response": response}

    @staticmethod
    def _body_for_log(json_body):
        """Return ' body: <json>' for a request that carries one, else an empty string.

        Command bodies hold only device settings (mode, reserve, export rule, grid charging, the tariff), never a
        credential - those travel in the Authorization header - so nothing in them needs redacting. A pushed
        tariff is reduced to tariff_summary(), its prices and periods, which is what the device acts on.
        """
        if json_body is None:
            return ""
        body = json_body
        tou = json_body.get("tou_settings") if isinstance(json_body, dict) else None
        if isinstance(tou, dict) and "tariff_content_v2" in tou:
            body = {**json_body, "tou_settings": {**tou, "tariff_content_v2": TeslemetryAPI.tariff_summary(tou["tariff_content_v2"])}}
        return " body: {}".format(json.dumps(body, default=str))

    @staticmethod
    def tariff_summary(tariff):
        """Reduce a tariff_content_v2 to its prices and periods: {"buy": [...], "sell": [...]}, or None if it is not one.

        Each entry reads "<tier> <price> days <from>-<to> <HH:MM>-<HH:MM>", sorted, so two tariffs that price the same
        periods the same way summarise identically whatever order or extra fields either carries. That makes it the
        comparison for a tariff read back from the device against the one pushed (check_unplanned_export), as well as
        a readable log form.
        """
        if not isinstance(tariff, dict):
            return None

        def price(value):
            """Normalise a tier price, so 0, 0.0 and "0.0" (however the device serialises it) summarise alike."""
            try:
                return round(float(value), 4)
            except (TypeError, ValueError):
                return value

        def clock(hour, minute):
            """Format an hour and minute from a tariff period as HH:MM, tolerating odd types."""
            try:
                return "{:02d}:{:02d}".format(int(hour or 0), int(minute or 0))
            except (TypeError, ValueError):
                return "{}:{}".format(hour, minute)

        def side(block):
            """Summarise one side (the buy tariff, or sell_tariff) of a tariff."""
            if not isinstance(block, dict):
                return []
            charges = block.get("energy_charges") if isinstance(block.get("energy_charges"), dict) else {}
            seasons = block.get("seasons") if isinstance(block.get("seasons"), dict) else {}
            entries = []
            for season_name, season in seasons.items():
                season_charges = charges.get(season_name) if isinstance(charges.get(season_name), dict) else {}
                rates = season_charges.get("rates") if isinstance(season_charges.get("rates"), dict) else {}
                periods = season.get("tou_periods") if isinstance(season, dict) and isinstance(season.get("tou_periods"), dict) else {}
                for tier, tier_periods in periods.items():
                    period_list = tier_periods.get("periods") if isinstance(tier_periods, dict) else tier_periods
                    for period in period_list if isinstance(period_list, list) else []:
                        if not isinstance(period, dict):
                            continue
                        entries.append(
                            "{} {} days {}-{} {}-{}".format(
                                tier,
                                price(rates.get(tier)),
                                # A missing field reads as 0 throughout, as a serialiser that omits zero values would leave it
                                period.get("fromDayOfWeek") or 0,
                                period.get("toDayOfWeek") or 0,
                                clock(period.get("fromHour"), period.get("fromMinute")),
                                clock(period.get("toHour"), period.get("toMinute")),
                            )
                        )
            return sorted(entries)

        return {"buy": side(tariff), "sell": side(tariff.get("sell_tariff"))}

    def publish_sensor(self, suffix, state, unit=None, state_class="measurement", friendly=None, attributes=None):
        """Publish one virtual sensor via the dashboard, with any extra attributes given."""
        attributes = dict(attributes or {})
        attributes.update({"friendly_name": friendly or suffix.replace("_", " ").title(), "state_class": state_class})
        if unit:
            attributes["unit_of_measurement"] = unit
        self.dashboard_item(self.entity(suffix), state, attributes, app="teslemetry")

    def publish_site_info(self, response):
        """Publish the site_info response as one entity so the device's own view of the site is reviewable.

        Capacity, AC rating, battery coupling and the export rule all come from here and all change how
        Predbat models the site, but none of it was visible outside a debug log line. The whole response
        is published rather than a hand-picked subset, so fields added by future firmware appear without
        a code change - and so nothing is lost to a wrong guess about where a field is nested (batteries,
        customer_preferred_export_rule and net_meter_mode all live under components, not at the top).
        Only the tariff blobs are dropped, the same large nested structures _summarize_for_log hides.
        """
        attributes = {key: value for key, value in response.items() if key not in TARIFF_BLOB_KEYS}
        attributes["friendly_name"] = "Powerwall Site Info"
        attributes["state_class"] = None
        self.dashboard_item(self.entity("site_info"), response.get("site_name") or "unknown", attributes, app="teslemetry")

    def reset_soc_estimate(self):
        """Forget the SoC estimate state: no raw reading, no pack size, nothing integrated."""
        self.soc_raw = None
        self.soc_raw_time = None
        self.soc_poll_time = None
        self.soc_power_w = 0.0
        self.soc_energy_kwh = 0.0
        self.soc_with_charge_energy_kwh = 0.0
        self.soc_max_kwh = None

    def _soc_efficiency(self, name):
        """1 minus the configured loss name (battery_loss, battery_loss_discharge or inverter_loss), as Fetch reads it, or 1.0 when it is not a loss in [0, 1).

        No default is passed, so an unset item falls back to its CONFIG_ITEMS default (a 3-4% loss), as in Fetch.
        """
        loss = self.get_arg(name)
        return 1.0 - loss if isinstance(loss, (int, float)) and 0 <= loss < 1 else 1.0

    def _soc_energy_kwh(self, power_w, start, end):
        """Energy in kWh that power_w moves out of the battery from start to end (epoch seconds), up to the projection horizon.

        battery_power is the power at the AC side, so a discharge takes more out of the battery than it shows and a
        charge puts in less: Predbat's battery and inverter losses are applied in each direction.
        """
        end = min(end, self.soc_raw_time + SOC_ESTIMATE_HORIZON_SECONDS)
        if end <= start:
            return 0.0
        inverter = self._soc_efficiency("inverter_loss")
        if power_w > 0:
            power_w = power_w / (self._soc_efficiency("battery_loss_discharge") * inverter)
        else:
            power_w = power_w * self._soc_efficiency("battery_loss") * inverter
        return power_w * (end - start) / 3600.0 / 1000.0

    def update_soc_estimate(self, raw_percent, battery_power_w, now):
        """Take one live_status poll at epoch seconds now into the SoC estimate.

        A percentage_charged that differs from the last is fresh: Tesla refreshed it some time since the previous
        poll, so it is taken as of half way back to that poll, and this poll's power sample is integrated from there.
        It is the newer sample on purpose: a battery that has just stopped at its reserve reads 0 W, and carrying
        the old draw over that half poll would put the estimate below the level it is held at, so the next hold
        reserve (the SoC rounded down) would drop and the hold would slide 1% at a time. An unchanged reading adds
        the previous sample's energy since the last poll. The first reading has no previous poll, so it is as of now.

        soc_with_charge_energy_kwh is the same sum for soc_with_charge(), taking the sample that leaves less in the battery out of
        the two either side of each interval, so a charge that stopped part way through one is not counted for all of it.
        """
        if raw_percent is None:
            return
        raw_percent = float(raw_percent)
        power_w = float(battery_power_w or 0)
        cautious_power_w = power_w if self.soc_poll_time is None else max(power_w, self.soc_power_w)
        if self.soc_raw is None or raw_percent != self.soc_raw:
            self.soc_raw = raw_percent
            self.soc_raw_time = now if self.soc_poll_time is None else (self.soc_poll_time + now) / 2.0
            self.soc_energy_kwh = self._soc_energy_kwh(power_w, self.soc_raw_time, now)
            self.soc_with_charge_energy_kwh = self._soc_energy_kwh(cautious_power_w, self.soc_raw_time, now)
        else:
            self.soc_energy_kwh += self._soc_energy_kwh(self.soc_power_w, self.soc_poll_time, now)
            self.soc_with_charge_energy_kwh += self._soc_energy_kwh(cautious_power_w, self.soc_poll_time, now)
        self.soc_poll_time = now
        self.soc_power_w = power_w

    def soc_estimate(self, now):
        """The estimated SoC percent at epoch seconds now, or None before any reading.

        The last fresh reading less the net energy battery_power has taken out since (positive power is discharge),
        projected from the last sample to now, and clamped to 0-100. It only ever moves down from the fresh reading:
        an estimate above the real SoC would put a hold's reserve above it, which a Powerwall meets from the grid, and
        that charge would push the estimate and the next reserve higher still (the ratchet PR #5823 fixed). Without a
        known pack size the raw reading is returned.

        Nor does it go below the backup reserve the Powerwall was last sent, when the reading was above it, as that is
        where the battery stops. Projecting the discharge on past it made the next hold reserve lower, the battery
        discharged to that, and a hold with a large load slid 1-2% every cycle (GH#6925).
        """
        if self.soc_raw is None:
            return None
        if not self.soc_max_kwh:
            return round(self.soc_raw, 2)
        energy = max(self.soc_energy_kwh + self._soc_energy_kwh(self.soc_power_w, self.soc_poll_time, now), 0.0)
        lowest = 0.0
        reserve = self._last_sent.get("backup_reserve")
        if reserve is not None and reserve <= min(self.soc_raw, SIGNAL_MAX_SETTABLE_RESERVE):
            lowest = float(reserve)
        return round(max(lowest, min(100.0, self.soc_raw - energy / self.soc_max_kwh * 100.0)), 2)

    def soc_with_charge(self, now):
        """The SoC percent at epoch seconds now with charging since the last fresh reading counted, or None if it cannot be worked out.

        Unlike soc_estimate() it can be above the last reading, so it must never feed a repeated reserve write: that is
        the ratchet described there. It is for the one-off raise at the start of a hold (_update_hold_lift). It leans
        low - charging counts only up to the last poll, as the battery may have stopped at any time since, and
        discharging up to now - but it is an estimate, and can be a fraction of a percent above the real SoC.
        """
        if self.soc_raw is None or not self.soc_max_kwh:
            return None
        energy = self.soc_with_charge_energy_kwh + self._soc_energy_kwh(max(self.soc_power_w, 0.0), self.soc_poll_time, now)
        return max(0.0, min(100.0, self.soc_raw - energy / self.soc_max_kwh * 100.0))

    def refresh_soc(self):
        """Move last_soc and the published soc sensor on to the current estimate, keeping the raw reading as attributes.

        A no-op before the first live reading, so a last_soc set some other way is left alone.
        """
        if self.soc_raw is None:
            return self.last_soc
        now = self._wall_clock().timestamp()
        self.last_soc = self.soc_estimate(now)
        attributes = {
            "raw_percent": round(self.soc_raw, 2),
            "raw_age_seconds": int(round(now - self.soc_raw_time)),
            "battery_power_w": self.soc_power_w,
            "estimated": bool(self.soc_max_kwh),
        }
        self.publish_sensor("soc", self.last_soc, unit="%", friendly="Powerwall SOC", attributes=attributes)
        return self.last_soc

    def publish_soc_max(self, kwh, estimate=False):
        """Publish the battery capacity (soc_max) in kWh, preferring a real device value over an estimate.

        Different Powerwall firmwares expose capacity in different places (total_pack_energy in
        live_status, nameplate_energy in site_info) or nowhere at all - in the last case this is
        estimated from battery_count. A later real value upgrades a previously published estimate,
        but an estimate never overwrites a real value.
        """
        if estimate and self.soc_max_real:
            return
        self.soc_max_kwh = kwh
        self.publish_sensor("soc_max", round(kwh, 2), unit="kWh", state_class=None, friendly="Powerwall Capacity")
        if not estimate:
            self.soc_max_real = True
        self.log("Info: Teslemetry soc_max = {} kWh ({})".format(round(kwh, 2), "estimated from battery_count - set soc_max manually if wrong" if estimate else "from device"))

    def estimate_pack_kwh(self, response):
        """Estimate total usable battery capacity (kWh) from a site_info response with no capacity field.

        Powerwall 1 (6.4 kWh) has a much lower inverter than Powerwall 2/3 (13.5 kWh), so the per-unit
        nameplate power (site nameplate_power / battery_count) tells them apart: at or below
        POWERWALL_1_MAX_POWER it is a Powerwall 1, otherwise a Powerwall 2/3. The gateway part name is
        logged for confirmation. The per-unit figure is multiplied by battery_count for the site total.
        """
        battery_count = response.get("battery_count") or 1
        nameplate_power = response.get("nameplate_power") or 0
        per_unit_power = (nameplate_power / battery_count) if battery_count else nameplate_power
        is_pw1 = 0 < per_unit_power <= POWERWALL_1_MAX_POWER
        per_unit_kwh = POWERWALL_1_PACK_KWH if is_pw1 else POWERWALL_PACK_KWH
        part_names = ", ".join(str(gateway.get("part_name", "")) for gateway in response.get("components", {}).get("gateways", []) or []) or "unknown"
        self.log("Info: Teslemetry capacity estimate: {} x {} kWh ({}, per-unit inverter ~{} W, part={})".format(battery_count, per_unit_kwh, "Powerwall 1" if is_pw1 else "Powerwall 2/3", int(per_unit_power), part_names))
        return battery_count * per_unit_kwh

    def gateway_energy_kwh(self, response):
        """Capacity in kWh from components.gateways[].nameplate_energy_watts, or 0 when no gateway reports it.

        A Powerwall 3 has no top-level nameplate_energy but reports the whole system here, expansion packs
        included (13500 / 27000 / 40500 across the GH#5275 fleet). The entries are summed, but if that comes
        to more than 1.1 x battery_count x POWERWALL_PACK_KWH - every pack is 13.5 kWh - the gateways are
        taken to each repeat the system total, and the largest single entry is used instead.
        """
        gateways = (response.get("components") or {}).get("gateways") or []
        energies_kwh = [(gateway.get("nameplate_energy_watts") or 0) / 1000.0 for gateway in gateways]
        total_kwh = sum(energies_kwh)
        battery_count = response.get("battery_count") or 0
        expected_kwh = battery_count * POWERWALL_PACK_KWH
        if expected_kwh and total_kwh > expected_kwh * 1.1:
            largest_kwh = max(energies_kwh)
            self.log(
                "Info: Teslemetry gateways' nameplate_energy_watts add up to {} kWh, more than {} batteries x {} kWh - each gateway looks to report the system total, so using the largest single entry ({} kWh)".format(
                    round(total_kwh, 2), battery_count, POWERWALL_PACK_KWH, round(largest_kwh, 2)
                )
            )
            return largest_kwh
        return total_kwh

    def site_export_limit_w(self, response):
        """The grid export limit in W from min_site_meter_power_ac, or None when there is none to apply.

        The field is the site's export limit at the meter as negative kW, possibly fractional (-2.32), with
        -1e9 for no limit. 0 is a site that may not export, published as a 0 W limit.
        """
        value = response.get("min_site_meter_power_ac")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= -SITE_METER_UNLIMITED or value > 0:
            return None
        magnitude = abs(value)
        if magnitude < 100:
            # Reported in kW - converted before rounding, so -2.32 is 2320 W rather than 2 kW
            magnitude = magnitude * 1000
        return int(round(magnitude))

    def site_charge_limit_w(self, response):
        """The battery charge limit in W: POWERWALL_CHARGE_PER_UNIT_W per battery unit, capped at nameplate_power.

        None when site_info carries no nameplate_power, as there is then no maximum to cap it at.
        """
        nameplate_power = response.get("nameplate_power") or 0
        if not nameplate_power:
            return None
        return int(round(min(nameplate_power, POWERWALL_CHARGE_PER_UNIT_W * (response.get("battery_count") or 1))))

    async def fetch_live_status(self):
        """Fetch live power flows and SOC, publishing power sensors."""
        data = await self._request("GET", "/api/1/energy_sites/{}/live_status".format(self.site_id))
        if not data:
            return False
        response = data.get("response") or {}
        self.last_live_status = response
        # Capacity first, so the estimate below integrates against this poll's pack size
        # Capacity (soc_max): prefer total_pack_energy (Wh); else derive from energy_left / percentage.
        # Both live in live_status per the HA integration, but some PW3 firmware omits them entirely,
        # in which case site_info's battery_count estimate (below) is the only source.
        total_pack_wh = response.get("total_pack_energy")
        energy_left_wh = response.get("energy_left")
        pct = response.get("percentage_charged")
        if total_pack_wh:
            self.publish_soc_max(total_pack_wh / 1000.0)
        elif energy_left_wh and pct:
            self.publish_soc_max((energy_left_wh / (pct / 100.0)) / 1000.0)
        # The published SoC is estimated between Tesla's slow percentage_charged refreshes (see SOC_ESTIMATE_HORIZON_SECONDS)
        self.update_soc_estimate(response.get("percentage_charged", self.soc_raw), response.get("battery_power", 0), self._wall_clock().timestamp())
        self.refresh_soc()
        self._live_battery_power = response.get("battery_power")
        self.publish_sensor("battery_power", response.get("battery_power", 0), unit="W", friendly="Powerwall Battery Power")
        self.publish_sensor("grid_power", response.get("grid_power", 0), unit="W", friendly="Powerwall Grid Power")
        self.publish_sensor("load_power", response.get("load_power", 0), unit="W", friendly="Powerwall Load Power")
        self.publish_sensor("solar_power", response.get("solar_power", 0), unit="W", friendly="Powerwall Solar Power")
        self.update_success_timestamp()
        return True

    async def fetch_site_info(self):
        """Fetch site info, publishing static config sensors and seeding control entity states.

        Returns True whenever a site_info response was received (regardless of whether soc_max could
        be published), so the run()-level site_info_done latch and automatic_config are not blocked on
        a capacity field this hardware may not expose. soc_max is published here from nameplate_energy
        (Powerwall 2) or the gateway's nameplate_energy_watts (Powerwall 3, expansion packs included),
        and estimated from battery_count only when neither is present. total_pack_energy from live_status
        also upgrades it where the firmware reports that, which Powerwall 3 expansion systems do not.
        """
        data = await self._request("GET", "/api/1/energy_sites/{}/site_info".format(self.site_id))
        if not data:
            return False
        response = data.get("response", {})
        self.publish_site_info(response)
        components = response.get("components") or {}
        self.battery_type = components.get("battery_type")
        # battery_type alone is not trusted to mean a Powerwall 3 - a Powerwall+ might report solar_powerwall too
        self.powerwall_3 = self.battery_type == "solar_powerwall" and any(gateway.get("part_name") == "Powerwall 3" for gateway in components.get("gateways") or [])
        self._log_hybrid_reason()
        self.update_battery_export_permitted(components)
        nameplate_wh = response.get("nameplate_energy", 0)
        gateway_kwh = self.gateway_energy_kwh(response)
        battery_count = response.get("battery_count")
        if nameplate_wh:
            self.publish_soc_max(nameplate_wh / 1000.0)
        elif gateway_kwh:
            self.publish_soc_max(gateway_kwh)
        elif battery_count:
            # No capacity field at all: estimate from battery_count and model. A real value from
            # live_status (total_pack_energy) will upgrade this if/when it appears.
            self.publish_soc_max(self.estimate_pack_kwh(response), estimate=True)
        nameplate_power = response.get("nameplate_power", 0)
        export_limit = self.site_export_limit_w(response)
        self.site_components = components
        self.site_version = response.get("version")
        self.site_ratings = {}
        if nameplate_wh or gateway_kwh:
            self.site_ratings["soc_max"] = round(nameplate_wh / 1000.0, 3) if nameplate_wh else gateway_kwh
        if nameplate_power:
            self.site_ratings["inverter_limit"] = int(round(nameplate_power))
            self.site_ratings["battery_rate_max"] = int(round(nameplate_power))
        if export_limit is not None:
            self.site_ratings["export_limit"] = export_limit
        if nameplate_power:
            self.publish_sensor("battery_rate_max", int(round(nameplate_power)), unit="W", state_class=None, friendly="Powerwall Max Rate")
            # The Powerwall's own AC rating - on a Powerwall 3 the commissioned limit. max_site_meter_power_ac
            # is the site's supply limit at the meter (18.4 kW on an 80 A service), not the inverter's (GH#5275).
            self.publish_sensor("inverter_limit", int(round(nameplate_power)), unit="W", state_class=None, friendly="Powerwall AC Limit")
        if export_limit is not None:
            self.publish_sensor("export_limit", export_limit, unit="W", state_class=None, friendly="Powerwall Export Limit")
        charge_limit = self.site_charge_limit_w(response)
        if charge_limit:
            self.publish_sensor("inverter_limit_charge", charge_limit, unit="W", state_class=None, friendly="Powerwall Charge Limit")
            battery_units = response.get("battery_count") or 1
            if charge_limit < POWERWALL_CHARGE_PER_UNIT_W * battery_units:
                charge_rule = "capped at the {} W nameplate".format(charge_limit)
            else:
                charge_rule = "{} W per battery unit x {}".format(POWERWALL_CHARGE_PER_UNIT_W, battery_units)
            self.log("Info: Teslemetry inverter_limit_charge = {} W ({} - set inverter_limit_charge manually if wrong)".format(charge_limit, charge_rule))
        self.refresh_device_settings(response)
        return True

    def refresh_device_settings(self, response):
        """Take the device's backup reserve, operation mode, export rule and grid charging from a site_info response.

        The reserve and mode control entities show the device's values, and the write dedupe cache is set to all four
        (the export rule and grid charging are under components, as customer_preferred_export_rule and
        disallow_charge_from_grid_with_solar_installed - the same fields set_grid_import_export writes). If a value
        matches what Predbat last sent, the cache is unchanged and nothing is re-sent. If it was changed outside
        this process (the Tesla app, a home automation, or a previous Predbat process still running while this
        one started), the cache now holds the device's value, so the next assert of Predbat's own value finds a
        mismatch and sends it instead of skipping it as unchanged. run() calls this at boot through
        fetch_site_info and every SITE_INFO_RECHECK_SECONDS after, so such a change lasts one recheck at most
        instead of waiting for the FORCED_ASSERT_SECONDS re-assert (GH#5157).

        A change is logged only when Predbat had already sent a value, so the boot read is silent.
        """
        default_mode = response.get("default_real_mode")
        if default_mode in OPERATION_MODES:
            self.publish_control(self.entity("operation_mode", domain="select"), default_mode)
            if self._accept_device_value("operation_mode", "operation mode", default_mode):
                self._last_sent["operation_mode"] = default_mode
        backup_reserve = response.get("backup_reserve_percent")
        if isinstance(backup_reserve, (int, float)):
            self.publish_control(self.entity("backup_reserve", domain="number"), backup_reserve)
            if self._accept_device_value("backup_reserve", "backup reserve", int(backup_reserve)):
                self._last_sent["backup_reserve"] = int(backup_reserve)
        components = response.get("components") or {}
        export_rule = components.get("customer_preferred_export_rule")
        if export_rule in EXPORT_RULES:
            if self._accept_device_value("export_rule", "export rule", export_rule):
                self._last_sent["export_rule"] = export_rule
        disallow_grid_charging = components.get("disallow_charge_from_grid_with_solar_installed")
        if isinstance(disallow_grid_charging, bool):
            if self._accept_device_value("grid_charging", "grid charging allowed", not disallow_grid_charging):
                self._last_sent["grid_charging"] = not disallow_grid_charging

    def _accept_device_value(self, key, label, device_value):
        """Decide whether the dedupe cache takes the device's value for this setting, logging a change.

        Returns False only when the device shows the same different value it showed at the previous recheck,
        after Predbat has sent its own value again in between. The device is then not taking that value (it
        clamps or rounds it) or something keeps changing it back, so the cache keeps Predbat's value and the
        command is not re-sent every recheck. The forced re-assert still sends it every FORCED_ASSERT_SECONDS.
        """
        sent = self._last_sent.get(key)
        if sent is None or sent == device_value:
            self._device_drift.pop(key, None)
            return True
        if self._device_drift.get(key) == (sent, device_value):
            return False
        self._device_drift[key] = (sent, device_value)
        self.log("Warn: Teslemetry {} on the Powerwall is {} but Predbat last set {} - it was changed outside Predbat, or the Powerwall did not take that value, so Predbat will set it again".format(label, device_value, sent))
        return True

    def update_battery_export_permitted(self, components):
        """Decide from site_info's components whether the Powerwall may export battery energy, and publish it.

        Tesla's installer-level export permission (Tesla One > Import & Export Limits) defaults to Solar Only,
        sits above the customer_preferred_export_rule Predbat writes, and cannot be changed over the API. A
        site left at Solar Only accepts every export command and then only covers the house load (GH#5710).
        net_meter_mode reads battery_ok on sites that export and is missing on those that do not. Tesla does
        not document the field, so teslemetry_battery_export can override the result either way.

        The binary sensor is what Predbat plans from, through the battery_export_permitted inverter arg.
        """
        net_meter_mode = components.get("net_meter_mode")
        if self.battery_export_override is not None:
            permitted, reason = self.battery_export_override, "teslemetry_battery_export in apps.yaml"
        else:
            permitted, reason = net_meter_mode == NET_METER_MODE_BATTERY_OK, "auto: net_meter_mode {}".format(net_meter_mode or "not set")
        if not permitted and self.battery_export_override is None and not self._battery_export_warned:
            self.log(
                'Warn: Teslemetry: site export permission is {} - this Powerwall is not permitted to export battery energy, so Predbat will not plan battery exports. Ask your installer to set Import & Export Limits to "Solar and Battery" in Tesla One, or contact Tesla support. Set teslemetry_battery_export: true if the site does export'.format(
                    net_meter_mode or "not set"
                )
            )
            self._battery_export_warned = True
        if permitted != self._battery_export_reported:
            self.log("Info: Teslemetry battery export {} ({})".format("permitted" if permitted else "not permitted", reason))
            self._battery_export_reported = permitted
        self.battery_export_permitted = permitted
        attributes = {"friendly_name": "Powerwall Battery Export Permitted", "net_meter_mode": net_meter_mode, "reason": reason}
        self.dashboard_item(self.entity("battery_export_permitted", domain="binary_sensor"), "on" if permitted else "off", attributes, app="teslemetry")

    async def recheck_site_info(self):
        """Re-read site_info for the settings that can change while Predbat runs.

        Refreshes the export permission, so a fix made by the installer lifts the restriction (GH#5710), and
        the device's backup reserve, operation mode, export rule and grid charging (refresh_device_settings). The static ratings and
        capacity stay as fetch_site_info read them at boot. Returns True when a response was read.
        """
        data = await self._request("GET", "/api/1/energy_sites/{}/site_info".format(self.site_id))
        if not data:
            return False
        response = data.get("response", {})
        self.publish_site_info(response)
        self.update_battery_export_permitted(response.get("components") or {})
        self.refresh_device_settings(response)
        return True

    @staticmethod
    def battery_export_w(response):
        """Watts the battery is sending to the grid beyond what surplus solar explains, from a live_status response.

        Tesla's signs: battery_power is positive while discharging, grid_power negative while exporting. Solar
        beyond the house load may be exported under pv_only, so only the export above that surplus, and no
        more than the battery is discharging, counts as the battery's.
        """

        def watts(key):
            """Read one live_status power figure as a float, treating a missing or odd value as 0."""
            try:
                return float(response.get(key) or 0)
            except (TypeError, ValueError):
                return 0.0

        if not isinstance(response, dict):
            return 0.0
        solar_surplus = max(0.0, watts("solar_power") - watts("load_power"))
        return max(0.0, min(watts("battery_power"), -watts("grid_power") - solar_surplus))

    async def check_unplanned_export(self, seconds):
        """Read the device's own settings back while the control-failure monitor has the Powerwall in a Demand failure (GH#6381).

        Called after each live poll. The monitor (control_monitor.py) flags a battery sending power to the grid
        while Predbat has it in Demand, where pv_only is the export rule sent, so no export was planned. The
        predbat_teslemetry_* control entities mirror what Predbat sent, not what the device holds, so the only way
        to see what the device had loaded is to read site_info back (log_device_settings): at once, then every
        UNPLANNED_EXPORT_RECHECK_SECONDS while the failure lasts. It ends once the monitor has reported none for
        UNPLANNED_EXPORT_END_SECONDS, as the monitor's grace period at the start of each slot would otherwise split
        it, and its end is logged with its length and peak.
        Nothing is re-sent: a re-send of the same settings is not known to stop it. A failure in the read-back is
        logged and never stops run() going on to assert the device state.
        """
        monitor = getattr(self.base, "control_monitor", None)
        event = monitor.failing_event(0, self._wall_clock().timestamp()) if monitor is not None else None
        export_w = self.battery_export_w(self.last_live_status)
        declared = self._unplanned_export_checked is not None
        if event is None or event.get("mode") != MODE_DEMAND:
            if declared:
                if self._unplanned_export_clear_since is None:
                    self._unplanned_export_clear_since = seconds
                if seconds - self._unplanned_export_clear_since < UNPLANNED_EXPORT_END_SECONDS:
                    return
                self.log(
                    "Info: Teslemetry unplanned battery export episode ended after {} minutes (peak {} W); battery now sending {} W to the grid, export rule last sent {}".format(
                        round((self._unplanned_export_clear_since - self._unplanned_export_since) / 60), int(self._unplanned_export_peak_w), int(export_w), self._last_sent.get("export_rule")
                    )
                )
            self._reset_unplanned_export()
            return
        self._unplanned_export_clear_since = None
        self._unplanned_export_peak_w = max(self._unplanned_export_peak_w, export_w)
        if not declared:
            self._unplanned_export_since = seconds
            self.log(
                "Warn: Teslemetry battery is sending {} W to the grid in Demand, export rule Predbat last sent {} (mode {}, reserve {}%) - a Powerwall calibration cycle, a Tesla grid-services event, or the Powerwall not following its settings; reading them back".format(
                    int(export_w), self._last_sent.get("export_rule"), self._last_sent.get("operation_mode"), self._last_sent.get("backup_reserve")
                )
            )
        elif seconds - self._unplanned_export_checked < UNPLANNED_EXPORT_RECHECK_SECONDS:
            return
        else:
            self.log("Warn: Teslemetry unplanned battery export still running after {} minutes ({} W now); reading the device settings back again".format(round((seconds - self._unplanned_export_since) / 60), int(export_w)))
        self._unplanned_export_checked = seconds
        try:
            await self.log_device_settings()
        except Exception as error:  # Evidence only: a failure here must not stop run() asserting the device state
            self.log("Warn: Teslemetry could not log the device settings read back: {}".format(error))

    def _reset_unplanned_export(self):
        """Clear the unplanned-export episode state (see check_unplanned_export)."""
        self._unplanned_export_since = None
        self._unplanned_export_clear_since = None
        self._unplanned_export_checked = None
        self._unplanned_export_peak_w = 0

    async def log_device_settings(self):
        """Read site_info back and log the settings the device holds against those Predbat last sent.

        Deliberately not fetch_site_info, which also re-seeds the control entities and the dedupe cache. The
        tariff is compared through tariff_summary(), so a tariff the device stores in another order or with
        extra fields still matches the one pushed when it prices the same periods the same way. Returns True
        when a response was read.
        """
        data = await self._request("GET", "/api/1/energy_sites/{}/site_info".format(self.site_id))
        if not data:
            self.log("Warn: Teslemetry could not read site_info back to check the device settings")
            return False
        response = data.get("response") if isinstance(data, dict) else None
        if not isinstance(response, dict):
            self.log("Warn: Teslemetry site_info read back had no settings to check: {}".format(str(data)[:200]))
            return False
        self.publish_site_info(response)
        components = response.get("components") if isinstance(response.get("components"), dict) else {}
        self.update_battery_export_permitted(components)
        disallow = components.get("disallow_charge_from_grid_with_solar_installed", response.get("disallow_charge_from_grid_with_solar_installed"))
        device = {
            "mode": response.get("default_real_mode"),
            "reserve": response.get("backup_reserve_percent"),
            "export_rule": components.get("customer_preferred_export_rule", response.get("customer_preferred_export_rule")),
            "grid_charging": (not disallow) if isinstance(disallow, bool) else None,
        }
        sent = {
            "mode": self._last_sent.get("operation_mode"),
            "reserve": self._last_sent.get("backup_reserve"),
            "export_rule": self._last_sent.get("export_rule"),
            "grid_charging": self._last_sent.get("grid_charging"),
        }
        differs = [key for key, value in device.items() if value is not None and sent[key] is not None and value != sent[key]]
        pushed = None
        if self._last_sent.get("tariff"):
            try:
                pushed = self.tariff_summary(json.loads(self._last_sent["tariff"]).get("tariff_content_v2"))
            except (TypeError, ValueError, AttributeError):
                pushed = None
        held = self.tariff_summary(response.get("tariff_content_v2"))
        if held is None:
            tariff_note = "the device reported no tariff"
        elif pushed is None:
            tariff_note = "no tariff pushed yet; device holds {}".format(json.dumps(held))
        elif held == pushed:
            tariff_note = "the device tariff matches the one last pushed"
        else:
            tariff_note = "the device tariff DIFFERS from the one last pushed; device holds {}, last pushed {}".format(json.dumps(held), json.dumps(pushed))
        self.log("Warn: Teslemetry device reports {}; Predbat last sent {}; {}; {}".format(json.dumps(device), json.dumps(sent), "differs in {}".format(", ".join(differs)) if differs else "no setting differs", tariff_note))
        return True

    async def fetch_energy_today(self):
        """Fetch today's cumulative energy, publishing daily kWh sensors.

        The Fleet/Teslemetry calendar_history endpoint requires a "kind" and a "period" query
        parameter; without them it does not reliably return the daily energy time_series.
        """
        data = await self._request("GET", "/api/1/energy_sites/{}/calendar_history?kind=energy&period=day".format(self.site_id))
        if not data:
            return False
        series = data.get("response", {}).get("time_series", [])
        solar = grid_import = grid_export = load = 0.0
        for entry in series:
            solar += entry.get("solar_energy_exported", 0)
            grid_import += entry.get("grid_energy_imported", 0)
            grid_export += entry.get("grid_energy_exported_from_solar", 0) + entry.get("grid_energy_exported_from_battery", 0) + entry.get("grid_energy_exported_from_generator", 0)
            load += entry.get("consumer_energy_imported_from_grid", 0) + entry.get("consumer_energy_imported_from_solar", 0) + entry.get("consumer_energy_imported_from_battery", 0) + entry.get("consumer_energy_imported_from_generator", 0)
        self.publish_sensor("solar_today", round(solar / 1000.0, 3), unit="kWh", state_class="total_increasing", friendly="Powerwall Solar Today")
        self.publish_sensor("import_today", round(grid_import / 1000.0, 3), unit="kWh", state_class="total_increasing", friendly="Powerwall Import Today")
        self.publish_sensor("export_today", round(grid_export / 1000.0, 3), unit="kWh", state_class="total_increasing", friendly="Powerwall Export Today")
        self.publish_sensor("load_today", round(load / 1000.0, 3), unit="kWh", state_class="total_increasing", friendly="Powerwall Load Today")
        return True

    async def run(self, seconds=0, first=False):
        """Main component loop: poll data at the configured cadences.

        Returns True on a successful (or gated no-op) cycle and False on failure —
        ComponentBase.start() uses this to set api_started, clear the startup flag
        and drive its retry backoff, so a failing cycle must return False.

        Crash recovery is handled by continuing from the persisted schedule (see load_schedule)
        rather than by reading back the device's actual tariff at boot, so the first healthy cycle
        can assert device state directly once the schedule has loaded and a live SOC is known.
        """
        if not self.api_key:
            self.log("Warn: Teslemetry key not configured, skipping run")
            return False
        if self.api_auth_failed:
            # Do not hammer the API with a dead token; only one probe per cycle checks recovery.
            # A successful probe clears the flag in _request; a failed one returns False so
            # ComponentBase keeps backing off. Until a site is resolved the probe is discovery
            # itself (which also needs a valid token), otherwise a live_status poll.
            if seconds - self.last_live_poll >= LIVE_POLL_SECONDS:
                self.last_live_poll = seconds
                if not self.site_id:
                    return await self.discover_site()
                return await self.fetch_live_status()
            return False
        # Resolve the active site from /api/1/products (site_id filters the result); retry until it resolves.
        if not self.site_id and not await self.discover_site():
            return False
        success = True
        if not self.site_info_done:
            self.site_info_done = await self.fetch_site_info()
            self._last_site_info_check = seconds
        elif (seconds - self._last_site_info_check) >= (SITE_INFO_RECHECK_SECONDS if self._boot_recheck_done else SITE_INFO_BOOT_RECHECK_SECONDS):
            # Before this cycle's assert, so a reserve or mode changed outside Predbat is re-sent at once.
            # The timer moves on whether or not the read succeeds: a failing read is retried at the next
            # recheck rather than every cycle, and the forced re-assert still bounds any drift.
            self._last_site_info_check = seconds
            self._boot_recheck_done = True
            self._mode_changed_at = None
            await self.recheck_site_info()
        elif self._mode_changed_at is not None and not 0 <= self._wall_clock().timestamp() - self._mode_changed_at < MODE_READBACK_SECONDS:
            # A mode the Powerwall did not take is re-sent by this cycle's assert, not up to an hour later (GH#6925)
            self._mode_changed_at = None
            await self.recheck_site_info()
        if not self.schedule_loaded:
            await self.load_schedule()
            self.schedule_loaded = True
            self.publish_schedule_entities()
        if first or (seconds - self.last_live_poll >= LIVE_POLL_SECONDS):
            self.last_live_poll = seconds
            success = await self.fetch_live_status()
            if success:
                await self.check_unplanned_export(seconds)
        if first or (seconds - self.last_energy_poll >= ENERGY_POLL_SECONDS):
            self.last_energy_poll = seconds
            await self.fetch_energy_today()
        # Filed every cycle that resolved a site, after this cycle's publishes and before the auto-config
        # gate, which waits on a soc_max sensor some hardware is slow to produce. refresh_discovery()
        # owns the compare/retry/guard loop and never raises.
        self.refresh_discovery()
        # Auto-config once site info is read AND a battery-capacity sensor (soc_max) exists. soc_max may
        # come from live_status (total_pack_energy) rather than site_info on some hardware (e.g. PW3), so
        # this is gated on the published sensor and runs after the live poll rather than on site_info alone.
        # Asked every cycle past the gate until it has opted in to the discovery coordinator.
        if self.automatic and not self.automatic_done and self.site_info_done and self.get_state_wrapper(self.entity("soc_max")) is not None:
            self.automatic_done = bool(await self.automatic_config())
        # The estimate moves on every cycle, not only on a live poll, so the scheduler and Predbat see it change each minute
        self.refresh_soc()
        if self.schedule_loaded and self.last_soc is not None and not self._is_read_only() and not self._commit_settling():
            # Scheduler emulator: the Powerwall has no native scheduler, so translate the committed
            # windows into device commands each cycle. Failures are logged and self-retry via the
            # dedupe cache; they do not fail the run() data path.
            #
            # Every FORCED_ASSERT_SECONDS the tuple is re-asserted with the dedupe bypassed, so a device
            # that has silently stopped honouring an unchanged standing state recovers without a restart
            # (GH#5157). The timer advances only on a fully successful forced assert, which keeps
            # _apply_command's failure-retry invariant: a forced assert that failed is retried on the next
            # cycle instead of waiting another two hours.
            # The tariff is re-sent with the tuple: under signal-tariff control it is what steers Tesla's
            # optimiser, so a dropped tariff is the same stall as a dropped reserve (GH#6020).
            # A charge the Powerwall is sitting idle through is re-sent well before the forced re-assert is due
            # (CHARGE_STALL_SECONDS). It clears the dedupe cache rather than forcing, so a write that fails stays
            # uncached and only it is retried next cycle; the attempt is recorded whatever the outcome, so the
            # whole tuple goes out again only after CHARGE_STALL_RETRY_SECONDS.
            #
            # A cycle that lands while Predbat is part way through its commits asserts nothing: _assert_when_settled()
            # does so within seconds.
            minutes_now = self.get_minutes_now()
            force = (seconds - self._last_forced_assert) >= FORCED_ASSERT_SECONDS
            stalled = self.charge_stalled(minutes_now, self.last_soc, seconds)
            if stalled and not force:
                for key in CHARGE_STALL_RESEND_KEYS:
                    self._last_sent.pop(key, None)
            asserted = await self._assert_schedule(force=force)
            if force and asserted:
                self._last_forced_assert = seconds
            if self._charge_stall_since is not None and (stalled or (force and asserted)):
                self._charge_stall_resent_at = seconds
        return success

    def charge_stalled(self, minutes_now, soc, seconds):
        """Track a charge the Powerwall is not acting on, and say whether the tuple is due to be re-sent.

        A charge is wanted while the committed charge window is open and the SoC is below its target, by the
        same deadband evaluate_schedule_tbc holds at. The battery counts as idle while the last live_status
        reading shows it charging at less than CHARGE_STALL_W (Tesla's battery_power is negative when charging).
        The stall is timed from the first idle cycle; the first re-send is due CHARGE_STALL_SECONDS later and each
        one after that CHARGE_STALL_RETRY_SECONDS after the last attempt, which run() records whether or not every
        write succeeded (a failed write is retried on its own through the dedupe cache). Any cycle where no charge
        is wanted, or the battery is charging, ends the stall.

        Args:
            minutes_now (int): minutes since local midnight
            soc (float): live SoC percent
            seconds (int): run()'s clock

        Returns:
            True when a re-send is due this cycle
        """
        charge = self.schedule.get("charge", {})
        power = self._live_battery_power
        wanted = soc is not None and self.in_window(minutes_now, charge) and soc < int(charge.get("soc", 100)) - SIGNAL_HOLD_DEADBAND_PERCENT
        if not wanted or not isinstance(power, (int, float)) or power <= -CHARGE_STALL_W:
            self._charge_stall_since = None
            self._charge_stall_resent_at = None
            return False
        if self._charge_stall_since is None:
            self._charge_stall_since = seconds
            return False
        if self._charge_stall_resent_at is None:
            due = seconds - self._charge_stall_since >= CHARGE_STALL_SECONDS
        else:
            due = seconds - self._charge_stall_resent_at >= CHARGE_STALL_RETRY_SECONDS
        if due:
            self.log(
                "Warn: Teslemetry charge window {}-{} wants {}% but the Powerwall has not charged for {} minutes (SoC {}%, battery {} W) - re-sending the full control state and tariff".format(
                    charge.get("start_time"), charge.get("end_time"), charge.get("soc", 100), int((seconds - self._charge_stall_since) // 60), round(soc, 1), int(power)
                )
            )
        return due

    def register_control_entities(self):
        """Publish the virtual control entities with their initial states.

        Also records each entity's display attributes (options/min/max/friendly_name) in
        self.control_attrs, so publish_control can re-apply them on every subsequent write instead
        of a bare value-only write silently replacing them with an empty attributes dict.
        """
        controls = (
            ("operation_mode", "select", "self_consumption", {"friendly_name": "Powerwall Operation Mode", "options": OPERATION_MODES}),
            ("backup_reserve", "number", 0, {"friendly_name": "Powerwall Backup Reserve", "min": 0, "max": 100, "step": 1, "unit_of_measurement": "%"}),
            ("allow_charging_from_grid", "switch", "on", {"friendly_name": "Powerwall Allow Grid Charging"}),
            ("allow_export", "select", "never", {"friendly_name": "Powerwall Allow Export", "options": EXPORT_RULES}),
        )
        self.control_attrs = {}
        for suffix, domain, initial_state, attributes in controls:
            entity_id = self.entity(suffix, domain=domain)
            self.control_attrs[entity_id] = attributes
            self.dashboard_item(entity_id, initial_state, attributes, app="teslemetry")
        self.publish_schedule_entities()

    def publish_control(self, entity_id, value):
        """Write a control entity's new state, re-applying the attributes register_control_entities
        recorded for it at init (options/min/max/friendly_name).

        A bare set_state_wrapper(entity, value) write defaults attributes to {}, which silently
        replaces the options/min/max/friendly_name published once at startup and never resent, so
        every select/number/switch write - and the site_info writes that mirror device
        state into these same entities - must route through here instead of calling
        set_state_wrapper directly.
        """
        attrs = getattr(self, "control_attrs", {}).get(entity_id, {})
        self.dashboard_item(entity_id, value, attrs, app="teslemetry")

    @staticmethod
    def time_to_minutes(value):
        """Convert an HH:MM[:SS] time string to minutes since midnight, or 0 on garbage."""
        try:
            parts = str(value).split(":")
            return int(parts[0]) * 60 + int(parts[1])
        except (ValueError, IndexError):
            return 0

    @staticmethod
    def in_window(minutes_now, window):
        """Return True if minutes_now falls inside an enabled schedule window (inclusive start, exclusive end, midnight wrap supported; start == end means disabled)."""
        if not window.get("enable"):
            return False
        start = TeslemetryAPI.time_to_minutes(window.get("start_time", "00:00:00"))
        end = TeslemetryAPI.time_to_minutes(window.get("end_time", "00:00:00"))
        if start == end:
            return False
        if end > start:
            return start <= minutes_now < end
        return minutes_now >= start or minutes_now < end

    def evaluate_schedule(self, minutes_now, soc):
        """Map the committed schedule + wall clock + live SOC to the desired device tuple.

        Returns a dict with keys export_rule, grid_charging, reserve and mode. Charge wins over an
        overlapping discharge (matches execute.py). Export uses autonomous + battery_ok, which the
        ON_PEAK boost over the committed discharge window (in the tariff) makes favourable; the tariff
        is no longer part of this per-cycle tuple. Every non-export state allows pv_only export so
        surplus solar is never curtailed.

        With teslemetry_tbc_control set this delegates to evaluate_schedule_tbc, which drives Tesla's
        own optimiser through the tariff instead of asserting a charge directly - see GH#4892.
        """
        if getattr(self, "tbc_control", self.DEFAULT_TBC_CONTROL):
            return self.evaluate_schedule_tbc(minutes_now, soc)
        charge = self.schedule.get("charge", {})
        discharge = self.schedule.get("discharge", {})
        if self.in_window(minutes_now, charge):
            # The charge target is a charge, not a hold, so it is sent as asked rather than through _settable_reserve,
            # and the state change ends any hold
            self._end_hold()
            target = int(charge.get("soc", 100))
            grid = soc < target
            self._charged_since_hold = self._charged_since_hold or grid
            return {"export_rule": "pv_only", "grid_charging": grid, "reserve": target, "mode": "backup"}
        if self.in_window(minutes_now, discharge):
            self._end_hold()
            target = int(discharge.get("soc", 10))
            if soc > target:
                return {"export_rule": "battery_ok", "grid_charging": False, "reserve": target, "mode": "autonomous"}
            return {"export_rule": "pv_only", "grid_charging": False, "reserve": target, "mode": "self_consumption"}
        reserve, band_grid = self._settable_reserve(self._idle_reserve(), soc, kind="idle")
        return {"export_rule": "pv_only", "grid_charging": True if band_grid is None else band_grid, "reserve": reserve, "mode": "self_consumption"}

    def _settable_reserve(self, percent, soc, kind):
        """Map a requested reserve onto one the Powerwall will honour, as (reserve, grid_charging).

        Since firmware 25.18.4 only 0-80 and exactly 100 are honoured; 81-99 are snapped. A request in that
        band is Predbat asking to hold above 80 - a freeze charge (execute.py writes the live SOC rounded
        down under set_reserve_hold), a hold at a charge target, or a set_reserve_min up there. 100 is no
        hold: a Powerwall meets a reserve above its SOC from the grid whatever the grid-charging flag says,
        so it fills to full (GH#6046). So:

        - SIGNAL_HOLD_ROUND_UP_PERCENT or more: SIGNAL_HOLD_RESERVE with grid charging on, as the top-up to
          full is a few percent at most.
        - Otherwise SIGNAL_MAX_SETTABLE_RESERVE with grid charging off, letting the battery cover the house,
          until the SOC falls more than SIGNAL_HOLD_TOP_UP_PERCENT below the hold level. Then
          SIGNAL_HOLD_RESERVE with grid charging on tops it up, until the SOC is back at the hold level.

        The hold level is the highest request since the hold began, because execute rewrites a freeze's
        reserve as the live SOC each cycle and the request falls with the battery - judged against the
        request itself, the top-up would never come. A request of 80 or below, or at the round-up level,
        ends the hold, and so does a change of kind - the control state the request came from ("idle",
        "export", "charging") or a hold at a charge target ("target:<n>") - so one hold's level never carries
        into another, even when execute's reset leaves the request in the band (a set_reserve_min up there). The state is saved by
        save_hold_state() so a restart keeps it. grid_charging is None for a request passed through
        unchanged, leaving it to the caller.

        A request moved off what was asked is logged once per instance rather than every cycle, since it
        is usually a standing condition; exactly 100 is honoured as asked and logs nothing, so it cannot
        burn the one-shot flag before the case the diagnostic exists for.
        """
        percent = int(percent)
        if percent <= SIGNAL_MAX_SETTABLE_RESERVE or percent >= SIGNAL_HOLD_ROUND_UP_PERCENT:
            self._end_hold()
            if percent <= SIGNAL_MAX_SETTABLE_RESERVE:
                return percent, None
            if percent < SIGNAL_HOLD_RESERVE and not self._reserve_band_warned:
                self._reserve_band_warned = True
                self.log("Warn: Teslemetry reserve request of {}% is in the 81-99 band Tesla rejects - using 100% instead, as the battery is nearly full".format(percent))
            return SIGNAL_HOLD_RESERVE, True
        if not self._reserve_band_warned:
            self._reserve_band_warned = True
            self.log(
                "Warn: Teslemetry reserve request of {}% is in the 81-99 band Tesla rejects - holding at {}% instead, and topping up from the grid with a 100% reserve whenever the battery falls more than {}% below {}%".format(
                    percent, SIGNAL_MAX_SETTABLE_RESERVE, SIGNAL_HOLD_TOP_UP_PERCENT, percent
                )
            )
        if kind != self._hold_kind:
            self._end_hold()
        before = (self._hold_kind, self._hold_level, self._hold_topping_up)
        self._hold_kind = kind
        self._hold_level = max(self._hold_level or 0, percent)
        soc = float(soc or 0)
        if self._hold_topping_up:
            if soc >= self._hold_level:
                self._hold_topping_up = False
        elif soc < self._hold_level - SIGNAL_HOLD_TOP_UP_PERCENT:
            self._hold_topping_up = True
        if (self._hold_kind, self._hold_level, self._hold_topping_up) != before:
            self._hold_dirty = True
        if self._hold_topping_up:
            return SIGNAL_HOLD_RESERVE, True
        return SIGNAL_MAX_SETTABLE_RESERVE, False

    def _update_hold_lift(self, previous, reserve):
        """On a reserve write, raise the reserve asked of the device if it starts a hold just after a charge (GH#6925).

        Predbat holds at the published SoC rounded down, and that never moves above the last percentage_charged. After
        a charge it can be about 3% behind, and the battery would discharge that much, into the car, before the reserve
        stopped it. So the first hold after a charge uses soc_with_charge(), rounded down, where that is higher.

        Only the first: any later write clears the raise and cannot make another until a charge has run, so energy a
        Powerwall draws from the grid to meet a reserve can never push the reserve up (the ratchet PR #5823 fixed).
        Not above SIGNAL_MAX_SETTABLE_RESERVE, where _settable_reserve() works out the hold. The schedule entity keeps
        the value Predbat wrote, which is what it checks its write against.
        """
        self._hold_lift = None
        now = self._wall_clock().timestamp()
        soc = self.soc_with_charge(now)
        if not self._charged_since_hold or soc is None or reserve <= previous or reserve < int(soc) - HOLD_LIFT_MAX_PERCENT:
            return
        self._charged_since_hold = False
        lifted = min(int(soc), SIGNAL_MAX_SETTABLE_RESERVE)
        if lifted > reserve:
            self._hold_lift = (lifted, now)
            self.log("Info: Teslemetry holding at {}% rather than the {}% asked for, as the battery has charged since Tesla last reported {}%".format(lifted, reserve, round(self.soc_raw, 1)))

    def _idle_reserve(self):
        """The reserve for the idle state: the one Predbat asked for, or the raised one while _update_hold_lift()'s applies."""
        reserve = int(self.schedule.get("reserve", 20))
        if self._hold_lift is not None:
            lifted, since = self._hold_lift
            if 0 <= self._wall_clock().timestamp() - since < HOLD_LIFT_SECONDS:
                return max(reserve, lifted)
            self._hold_lift = None
        return reserve

    def _end_hold(self):
        """Forget the hold _settable_reserve() was keeping, marking the saved copy for clearing if there was one."""
        if self._hold_kind is not None or self._hold_level is not None:
            self._hold_dirty = True
        self._hold_kind = None
        self._hold_level = None
        self._hold_topping_up = False

    def _wall_clock(self):
        """The current time, in UTC; the hold state's save stamps are taken from it."""
        return datetime.now(timezone.utc)

    async def save_hold_state(self):
        """Save the hold _settable_reserve() is keeping, so a restart can pick it up (GH#6046).

        Written when the state changed, and every HOLD_STATE_REFRESH_SECONDS while a hold runs so that the stamp
        stays fresh through a long steady hold; an ended hold is saved as empty, so a restart cannot bring the old
        level back. No-op without storage.
        """
        storage = self.storage
        if not storage:
            return
        now = self._wall_clock().timestamp()
        active = self._hold_kind is not None
        refresh_due = active and (self._hold_saved_at is None or now - self._hold_saved_at >= HOLD_STATE_REFRESH_SECONDS)
        if not self._hold_dirty and not refresh_due:
            return
        data = {"kind": self._hold_kind, "level": self._hold_level, "topping_up": self._hold_topping_up, "saved_at": now} if active else {}
        await storage.save("teslemetry", "hold", data, format="json")
        self._hold_dirty = False
        self._hold_saved_at = now if active else None

    async def load_hold_state(self):
        """Restore a saved hold younger than HOLD_STATE_MAX_AGE_SECONDS; anything older, or missing, starts afresh.

        The restored hold only applies while the requests after the restart are of the same kind, since
        _settable_reserve() ends a hold on a change of kind.
        """
        storage = self.storage
        data = await storage.load("teslemetry", "hold") if storage else None
        if not isinstance(data, dict) or not data.get("kind") or not isinstance(data.get("level"), (int, float)) or not isinstance(data.get("saved_at"), (int, float)):
            return
        age = self._wall_clock().timestamp() - data["saved_at"]
        if not 0 <= age <= HOLD_STATE_MAX_AGE_SECONDS:
            self.log("Info: Teslemetry not restoring the saved reserve hold at {}%, as it was saved {} minutes ago".format(data["level"], int(age // 60)))
            return
        self._hold_kind = data["kind"]
        self._hold_level = int(data["level"])
        self._hold_topping_up = bool(data.get("topping_up"))
        self._hold_saved_at = data["saved_at"]
        self._hold_dirty = False
        self.log("Info: Teslemetry restored the reserve hold at {}% ({}{})".format(self._hold_level, self._hold_kind, ", topping up" if self._hold_topping_up else ""))

    def evaluate_schedule_tbc(self, minutes_now, soc):
        """Map the committed schedule to the device tuple under signal-tariff control (GH#4892).

        Mode is autonomous whenever the signal tariff has a band in it, because Tesla's optimiser only
        acts on the pushed tariff under Time-Based Control - the tariff, not this tuple, is what asks
        for the charge or the export. When neither window is in the tariff it is one flat band, which
        gives the optimiser no price reason to cover house load, so it can leave small loads on the
        grid with the reserve already released (GH#6020). That state uses self_consumption instead,
        which covers house load down to the reserve whatever the tariff says, as the real-rate path
        does. The test is the same windows sync_tariff builds the tariff from, so a charge window
        committed ahead of its start already switches to autonomous, and the export band and
        autonomous arrive together once the export starts (GH#5960). The export state itself follows
        the pushed band rather than the raw window, so on the last minutes of a clock-skewed window,
        which rounding takes out of the band (GH#4887), it is idle rather than autonomous over a flat
        tariff.

        Reserve stops being an overloaded charge signal and is simply the reserve
        Predbat asked for, in every state; the charge and export target percentages are advisory
        under this mode, since Tesla decides how much energy actually moves, and window length rather
        than a reserve floor is the lever for them.

        Grid charging is enabled only while a charge is actually wanted, or while _settable_reserve is
        topping a hold in the snap band back up with a 100% reserve, so no other state can import
        unexpectedly whatever the optimiser decides.
        """
        charge = self.schedule.get("charge", {})
        discharge = self.schedule.get("discharge", {})
        charge_window, export_band = self._signal_windows(minutes_now)
        if self.in_window(minutes_now, charge):
            target = int(charge.get("soc", 100))
            if soc >= target - SIGNAL_HOLD_DEADBAND_PERCENT:
                # At (or effectively at) target: hold on the reserve with grid charging off; solar may still
                # charge, which is what a freeze charge wants. A target in the snap band is held by the same
                # rule as a reserve request, as 100 would fill the battery from the grid (GH#6046).
                hold = target if target > SIGNAL_MAX_SETTABLE_RESERVE else min(target, int(soc))
                reserve, band_grid = self._settable_reserve(hold, soc, kind="target:{}".format(target))
                return {"export_rule": "pv_only", "grid_charging": bool(band_grid), "reserve": reserve, "mode": "autonomous"}
            # Charging: grid charging on for the tariff's cheap band to act on, at the reserve Predbat asked for
            self._charged_since_hold = True
            reserve, _ = self._settable_reserve(self.schedule.get("reserve", 20), soc, kind="charging")
            return {"export_rule": "pv_only", "grid_charging": True, "reserve": reserve, "mode": "autonomous"}
        if export_band:
            reserve, band_grid = self._settable_reserve(self.schedule.get("reserve", 20), soc, kind="export")
            target = int(discharge.get("soc", 10))
            return {"export_rule": "battery_ok" if soc > target else "pv_only", "grid_charging": bool(band_grid), "reserve": reserve, "mode": "autonomous"}
        reserve, band_grid = self._settable_reserve(self._idle_reserve(), soc, kind="idle")
        grid_charging = bool(band_grid)
        mode = "autonomous" if charge_window else "self_consumption"
        return {"export_rule": "pv_only", "grid_charging": grid_charging, "reserve": reserve, "mode": mode}

    def publish_schedule_entities(self):
        """Publish the schedule entities from the pending schedule (pending == committed after boot/apply).

        Entity states must track pending edits immediately so inverter.py's write-and-poll
        verification sees its own writes reflected back.
        """
        sched = self.pending_schedule
        self.dashboard_item(
            self.entity("schedule_reserve", domain="number"),
            sched.get("reserve", 20),
            {"friendly_name": "Powerwall Schedule Reserve", "min": 0, "max": 100, "step": 1, "unit_of_measurement": "%", "icon": "mdi:gauge"},
            app="teslemetry",
        )
        for direction in ["charge", "discharge"]:
            window = sched.get(direction, {})
            for attribute in ["start_time", "end_time"]:
                self.dashboard_item(
                    self.entity("schedule_{}_{}".format(direction, attribute), domain="select"),
                    window.get(attribute, "00:00:00"),
                    {"options": OPTIONS_TIME_FULL, "friendly_name": "Powerwall Schedule {} {}".format(direction.capitalize(), attribute.replace("_", " ").capitalize()), "icon": "mdi:clock-outline"},
                    app="teslemetry",
                )
            self.dashboard_item(
                self.entity("schedule_{}_soc".format(direction), domain="number"),
                window.get("soc", 100 if direction == "charge" else 10),
                {"friendly_name": "Powerwall Schedule {} Soc".format(direction.capitalize()), "min": 0, "max": 100, "step": 1, "unit_of_measurement": "%", "icon": "mdi:gauge"},
                app="teslemetry",
            )
            self.dashboard_item(
                self.entity("schedule_{}_enable".format(direction), domain="switch"),
                "on" if window.get("enable") else "off",
                {"friendly_name": "Powerwall Schedule {} Enable".format(direction.capitalize()), "icon": "mdi:check-circle-outline"},
                app="teslemetry",
            )
        self.dashboard_item(self.entity("schedule_write", domain="switch"), "off", {"friendly_name": "Powerwall Schedule Write", "icon": "mdi:content-save-outline"}, app="teslemetry")

    @writes
    async def apply_schedule(self):
        """Commit the pending schedule atomically, persist it, and have the device state asserted once Predbat's commits settle, rather than up to 60s later on the next run cycle."""
        self.schedule = copy.deepcopy(self.pending_schedule)
        await self.save_schedule()
        self.publish_schedule_entities()
        self._request_assert()

    def _request_assert(self):
        """Ask for the schedule to be asserted COMMIT_SETTLE_SECONDS from now, unless another commit replaces it first.

        The wait runs on the component's own loop: a commit arrives on the thread that pressed the button, which must
        not be held up, and whose loop may not outlive the call. With no loop running the next run() cycle asserts it.
        """
        self._assert_request += 1
        self._assert_requested_at = self._wall_clock().timestamp()
        loop = self.component_loop
        if loop is not None and loop.is_running():
            asyncio.run_coroutine_threadsafe(self._assert_when_settled(self._assert_request), loop)

    def _commit_settling(self):
        """Whether a commit was made so recently that another may be about to replace it."""
        return self._assert_requested_at is not None and 0 <= self._wall_clock().timestamp() - self._assert_requested_at < COMMIT_SETTLE_SECONDS

    @writes
    async def _assert_when_settled(self, request):
        """Assert the committed schedule after COMMIT_SETTLE_SECONDS, if request is still the latest one.

        Nothing awaits this, so a failure is logged here; the next run() cycle asserts the same state again.
        """
        await self.sleep(COMMIT_SETTLE_SECONDS)
        if request != self._assert_request or self.api_stop:
            return
        self._assert_requested_at = None
        try:
            self.refresh_soc()
            if self.last_soc is not None and not self._is_read_only():
                await self._assert_schedule()
        except Exception as e:
            self.log("Warn: Teslemetry failed to assert the committed schedule, will retry on the next cycle: {}".format(e))

    @writes
    async def _assert_schedule(self, force=False):
        """Send the tariff and device tuple for the committed schedule now, returning True if every write succeeded.

        Both are worked out before the first request goes out, so a commit that arrives during one is left to its own
        assert. The lock keeps run()'s assert and a settled commit's from interleaving their writes.
        """
        async with self._assert_lock:
            desired = self.evaluate_schedule(self.get_minutes_now(), self.last_soc)
            tariff_ok = await self.sync_tariff(force=force)
            asserted = await self.assert_device_state(desired, force=force)
            await self.save_hold_state()
        return asserted and tariff_ok

    async def save_schedule(self):
        """Persist the committed schedule via the Storage component (no-op when storage is unavailable)."""
        storage = self.storage
        if storage:
            await storage.save("teslemetry", "schedule", self.schedule, format="json")

    async def load_schedule(self):
        """Restore the committed schedule from storage at boot; keep safe defaults when absent.

        The Powerwall has no native scheduler to read the plan back from (unlike Fox Cloud),
        so persistence is what makes a schedule survive a restart mid-plan.
        """
        storage = self.storage
        data = await storage.load("teslemetry", "schedule") if storage else None
        if isinstance(data, dict) and "charge" in data and "discharge" in data:
            self.schedule = data
        self.pending_schedule = copy.deepcopy(self.schedule)
        await self.load_hold_state()

    def get_minutes_now(self):
        """Return minutes since local midnight from the live wall clock in the site's local timezone.

        Deliberately not base.minutes_now: that value is only refreshed on Predbat's 5-minute
        update cycles, which would freeze the emulator's clock between cycles (and indefinitely
        if the main loop stalls), enforcing window boundaries late or never.
        """
        now = datetime.now(timezone.utc).astimezone(getattr(self, "local_tz", None) or timezone.utc)
        return now.hour * 60 + now.minute

    @writes
    async def assert_device_state(self, desired, force=False):
        """Assert the desired device tuple (export rule, grid charging, reserve, mode); tariff is synced separately.

        The export rule and grid-charging flag are asserted together in ONE grid_import_export write (they
        share that endpoint) so a cycle that changes both - e.g. entering an export window - costs one API
        call, not two. Each write dedupes on write-on-change, so an unchanged assert costs zero commands.
        Successful writes are mirrored into the diagnostic control entities; failures leave both the dedupe
        cache and the entity state untouched so the next cycle retries.

        `force=True` bypasses that dedupe for every write in the tuple, so the full tuple is re-sent even
        when nothing has changed. run() uses this on a FORCED_ASSERT_SECONDS timer to correct a device that
        has silently drifted while still reporting the desired state (GH#5157).
        """
        previous_mode = self._last_sent.get("operation_mode")
        results = {}
        results["grid_import_export"] = await self.set_grid_import_export(desired["export_rule"], desired["grid_charging"], force=force)
        results["reserve"] = await self.set_backup_reserve(desired["reserve"], force=force)
        results["mode"] = await self.set_operation_mode(desired["mode"], force=force)
        if results["grid_import_export"]:
            self.publish_control(self.entity("allow_export", domain="select"), desired["export_rule"])
            self.publish_control(self.entity("allow_charging_from_grid", domain="switch"), "on" if desired["grid_charging"] else "off")
        if results["reserve"]:
            self.publish_control(self.entity("backup_reserve", domain="number"), int(desired["reserve"]))
        if results["mode"]:
            self.publish_control(self.entity("operation_mode", domain="select"), desired["mode"])
            if desired["mode"] != previous_mode:
                self._mode_changed_at = self._wall_clock().timestamp()
        if not all(results.values()):
            self.log("Warn: Teslemetry device-state assert incomplete: {}".format({key: value for key, value in results.items() if not value}))
        return all(results.values())

    def _discovery_entities(self):
        """Every setting the record binds, as discovery entity descriptors - what the previous automatic configuration bound.

        Entity ids come from the same self.entity() calls _legacy_bindings() makes, so the two cannot
        drift; tests/test_teslemetry.py checks they agree both ways. The four limits are bound only when
        their entity exists - the test _legacy_bindings() applies too, since fetch_site_info()
        publishes each only when site_info carried a basis for it. grid_power is published with the
        opposite sign to Predbat's convention, hence invert; battery_power is not inverted.
        """

        def sensor(suffix, unit=None, domain="sensor", **fields):
            """A read-only binding to one of the published sensors."""
            descriptor = {"entity_id": self.entity(suffix, domain=domain), "access": "r", **fields}
            if unit:
                descriptor["unit"] = unit
            return descriptor

        def control(domain, suffix, **fields):
            """A binding to one of the schedule control entities Predbat writes."""
            return {"entity_id": self.entity(suffix, domain=domain), "access": "rw", "domain": domain, **fields}

        entities = {
            "soc_percent": sensor("soc", "%"),
            "soc_max": sensor("soc_max", "kWh"),
            "battery_power": sensor("battery_power", "W"),
            "grid_power": sensor("grid_power", "W", invert=True),
            "load_power": sensor("load_power", "W"),
            "pv_power": sensor("solar_power", "W"),
            "load_today": sensor("load_today", "kWh"),
            "import_today": sensor("import_today", "kWh"),
            "export_today": sensor("export_today", "kWh"),
            "pv_today": sensor("solar_today", "kWh"),
            "reserve": control("number", "schedule_reserve", unit="%"),
            "charge_start_time": control("select", "schedule_charge_start_time", format="HH:MM:SS"),
            "charge_end_time": control("select", "schedule_charge_end_time", format="HH:MM:SS"),
            "charge_limit": control("number", "schedule_charge_soc", unit="%"),
            "scheduled_charge_enable": control("switch", "schedule_charge_enable"),
            "discharge_start_time": control("select", "schedule_discharge_start_time", format="HH:MM:SS"),
            "discharge_end_time": control("select", "schedule_discharge_end_time", format="HH:MM:SS"),
            "discharge_target_soc": control("number", "schedule_discharge_soc", unit="%"),
            "scheduled_discharge_enable": control("switch", "schedule_discharge_enable"),
            "schedule_write_button": control("switch", "schedule_write"),
            "battery_export_permitted": sensor("battery_export_permitted", domain="binary_sensor"),
            # The Powerwall's fixed 0% reserve floor: a constant, not something site_info reports
            "battery_min_soc": {"value": TESLA_MIN_RESERVE, "access": "r"},
        }
        for limit_arg in ("battery_rate_max", "inverter_limit", "inverter_limit_charge", "export_limit"):
            if self.get_state_wrapper(self.entity(limit_arg)) is not None:
                entities[limit_arg] = sensor(limit_arg, "W")
        return entities

    def _discovery_hybrid(self):
        """Whether the site is a hybrid inverter, as the record's hybrid value - always True or False, never unknown.

        A Powerwall 3 (battery_type solar_powerwall with a "Powerwall 3" gateway) is a hybrid inverter: solar on its
        own DC inputs shares the one AC nameplate with the battery, so inverter_limit must cap them combined. Every
        other Powerwall is AC coupled - with hybrid on, get_total_inverted() would fold a separately inverted array
        into the Powerwall's AC rating, inventing clipping and the export windows that "recover" it - so it is False
        there, for solar_powerwall without a Powerwall 3 gateway (a Powerwall+ may report that too, GH#5276), and when
        the model is unknown, as the AC-coupled Powerwall is the common case (GH#5275). teslemetry_hybrid overrides
        either way, e.g. for a Powerwall 3 beside an existing string inverter, which site_info cannot tell apart.
        """
        return self._hybrid_reason()[0]

    def _hybrid_reason(self):
        """Return (hybrid, reason): _discovery_hybrid()'s value and the words that explain it in the log."""
        if self.hybrid_override is not None:
            return self.hybrid_override, "teslemetry_hybrid in apps.yaml"
        if self.powerwall_3:
            return True, "auto: Powerwall 3"
        if self.battery_type == "solar_powerwall":
            return False, "auto: solar_powerwall without a Powerwall 3 gateway"
        return False, "auto: AC-coupled Powerwall" if self.battery_type else "auto: Powerwall model unknown"

    def _log_hybrid_reason(self):
        """Log the record's hybrid value and its reason once, and again only if site_info changes it."""
        hybrid, reason = self._hybrid_reason()
        if hybrid == self._hybrid_reported:
            return
        self._hybrid_reported = hybrid
        self.log("Info: Teslemetry reports inverter_hybrid {} to discovery ({})".format("on" if hybrid else "off", reason))

    def build_discovery(self):
        """
        Describe the Tesla energy site for the discovery catalogue.

        One record for the site, keyed by its Backup Gateway (or, on a Powerwall 3, the Powerwall 3
        itself, which site_info lists as the gateway), with the battery units behind it in serials and
        composition "gateway". A Powerwall 2 is AC coupled - its solar is a separate inverter the
        gateway only meters - so its functions are battery only; a Powerwall 3 is a hybrid inverter with
        its own solar inputs. The energy site id is an account identifier and goes in account_ids,
        published readable like every identifier.

        hybrid is _discovery_hybrid(): teslemetry_hybrid when set, else True for a Powerwall 3 and False otherwise,
        the model unknown included. The discovery coordinator sets inverter_hybrid from it; Teslemetry no longer
        writes that switch itself.

        Ratings are the figures site_info reports (nameplate energy and power, the configured export
        limit). inverter_limit_charge is derived per battery unit and the battery_count capacity
        estimate is a guess, so neither is a rating; both stay bound as entities where _legacy_bindings()
        binds them. battery_min_soc is a fixed constant rather than a reported figure, so it is an entity
        value stand-in, not a rating.

        Never reported: the site name, address, timezone, gateway DINs and device UUIDs.

        Returns None until site_info has been read.
        """
        if not self.site_info_done:
            return None
        components = self.site_components or {}
        gateways = [gateway for gateway in components.get("gateways") or [] if isinstance(gateway, dict)]
        gateway = gateways[0] if gateways else {}
        batteries = [str(battery["serial_number"]) for battery in components.get("batteries") or [] if isinstance(battery, dict) and battery.get("serial_number")]
        serial = gateway.get("serial_number")
        info = {"vendor": "Tesla"}
        if gateway.get("part_name"):
            info["model"] = gateway["part_name"]
        firmware = str(gateway.get("firmware_version") or self.site_version or "")
        if firmware:
            info["firmware"] = firmware
        record = inverter_record(
            "teslemetry:{}".format(serial) if serial else "teslemetry:site:{}".format(self.site_id),
            connection="cloud",
            inverter_type="TESLA",
            composition="gateway" if batteries else "direct",
            serials=batteries,
            functions=["solar", "battery"] if self.powerwall_3 else ["battery"],
            capabilities=dict(TESLA_CAPABILITIES),
            hardware_ids={"serial": str(serial)} if serial else None,
            account_ids={"energy_site_id": str(self.site_id)},
            info=info,
            ratings=dict(self.site_ratings or {}),
            entities=self._discovery_entities(),
            hybrid=self._discovery_hybrid(),
        )
        return {"automatic": self.automatic, "inverters": [record]}

    async def automatic_config(self):
        """Hand the Powerwall to the discovery coordinator, which configures it from build_discovery()'s record.

        Teslemetry writes no inverter binding itself: it opts in keeping the user's apps.yaml value for the settings the
        previous configuration bound with overwrite=False (TESLEMETRY_KEEP_USER_SETTINGS, GH#5275), and the coordinator
        binds what the record names. Inverter slots configured by hand in apps.yaml keep their place - including a TESLA
        slot left over from a template, which check_automatic_config() warns about - except one that binds any of the
        record's own predbat_teslemetry_* entities (match_own_entities): that is the old automatic configuration saved into
        apps.yaml, and is taken over rather than counted twice. No match_account_ids: the energy site id is an account id,
        but the entities are predbat_teslemetry_* and do not carry it.

        run() calls this once site_info is read and soc_max is published. Returns True once opted in, so run() stops
        asking; False with automatic off, or when there is no coordinator (logged once). Never raises.
        """
        if not self.automatic:
            return False
        if self.allow_automatic_config(keep_user_settings=TESLEMETRY_KEEP_USER_SETTINGS, match_own_entities=True):
            self.log("Info: Teslemetry: discovery configures the Powerwall from this component's report")
            # The coordinator configures args when it has this component's report; file it now rather than at the next cycle
            self.refresh_discovery()
            return True
        if not self.automatic_unavailable_warned:
            self.automatic_unavailable_warned = True
            self.log("Warn: Teslemetry: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured")
        return False

    def _legacy_bindings(self):
        """The previous automatic configuration as {setting: value}: what automatic_config() bound, for the one site.

        Pure: it writes nothing. {} until site_info has been read (there is no record either). The four limits are bound
        only when fetch_site_info() published their sensor, as before; TESLEMETRY_KEEP_USER_SETTINGS and
        inverter_limit_charge were bound with overwrite=False, the rest with set_arg.
        """
        if not self.site_info_done:
            return {}
        bindings = {
            "inverter_type": ["TESLA"],
            "num_inverters": 1,
            "soc_percent": [self.entity("soc")],
            "soc_max": [self.entity("soc_max")],
            "battery_power": [self.entity("battery_power")],
            "battery_power_invert": [False],
            "grid_power": [self.entity("grid_power")],
            "grid_power_invert": [True],
            "load_power": [self.entity("load_power")],
            "pv_power": [self.entity("solar_power")],
            "load_today": [self.entity("load_today")],
            "import_today": [self.entity("import_today")],
            "export_today": [self.entity("export_today")],
            "pv_today": [self.entity("solar_today")],
        }
        for limit_arg in TESLEMETRY_LIMIT_SETTINGS:
            if self.get_state_wrapper(self.entity(limit_arg)) is not None:
                bindings[limit_arg] = [self.entity(limit_arg)]
        # A Powerwall's backup reserve goes down to 0% - its displayed SoC already hides the bottom buffer, as
        # teslemetry_local.yaml notes. Left unbound, battery_min_soc defaults to 4% and refresh_config() raises a
        # lower set_reserve_min straight back to 4%, so a user could never plan below it.
        bindings["battery_min_soc"] = [TESLA_MIN_RESERVE]
        bindings["reserve"] = [self.entity("schedule_reserve", domain="number")]
        bindings["charge_start_time"] = [self.entity("schedule_charge_start_time", domain="select")]
        bindings["charge_end_time"] = [self.entity("schedule_charge_end_time", domain="select")]
        bindings["charge_limit"] = [self.entity("schedule_charge_soc", domain="number")]
        bindings["scheduled_charge_enable"] = [self.entity("schedule_charge_enable", domain="switch")]
        bindings["discharge_start_time"] = [self.entity("schedule_discharge_start_time", domain="select")]
        bindings["discharge_end_time"] = [self.entity("schedule_discharge_end_time", domain="select")]
        bindings["discharge_target_soc"] = [self.entity("schedule_discharge_soc", domain="number")]
        bindings["scheduled_discharge_enable"] = [self.entity("schedule_discharge_enable", domain="switch")]
        bindings["schedule_write_button"] = [self.entity("schedule_write", domain="switch")]
        # Read every cycle by the inverter, so a later re-check that lifts the restriction needs no re-wiring (GH#5710)
        bindings["battery_export_permitted"] = [self.entity("battery_export_permitted", domain="binary_sensor")]
        return bindings

    def check_automatic_config(self, slots):
        """Compare _legacy_bindings() with live args at the slot discovery gave the Powerwall; log and return one line per difference.

        Called by the coordinator after a configure pass that wrote this component's slot (slots, the coordinator's
        per-record list, is accepted for the interface and not needed: the slot is found in discovery_slot_map() by the
        record's device_id). A Powerwall with no slot that is not on standby is one Warn line. Settings are compared at
        that slot, the invert flags as bools; num_inverters not at all, as hand-configured slots now keep their place. A
        summed setting is compared by content. Where apps.yaml gives the slot a value for a setting whose user value wins
        (TESLEMETRY_KEEP_USER_SETTINGS and the reported tuning) it is one Info line, not compared. A slot configured by hand
        as TESLA is a Warn (_check_manual_tesla_slots()). With no Warn it logs once that the two match.

        Threading contract, as Solis's: synchronous, no I/O, takes no lock of its own, never calls refresh_discovery()
        or allow_automatic_config(), changes no configuration and no health, and never raises - a failure is one Info
        line and gives []. Each distinct line is logged once per process.
        """
        try:
            return self._check_automatic_config()
        except Exception as e:
            self._log_check_once("Info: Teslemetry: could not compare the discovery configuration with the previous automatic configuration: {}".format(e))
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

    def _check_manual_tesla_slots(self, warnings, discovered, args):
        """Warn about each slot configured by hand as TESLA beside the Powerwall discovery configures.

        No Tesla entity names a serial or account id of the record, so discovery takes over a hand-written slot only when
        it binds one of Teslemetry's own predbat_teslemetry_* entities (match_own_entities, bindings._matches()); such a
        slot is not warned about here. A slot still here names the HA Tesla integration's entities instead (the templates
        templates/tesla_powerwall.yaml, templates/teslemetry_local.yaml). Teslemetry drives one site, so it is almost
        certainly the same Powerwall, counted twice and driven twice until it is removed from apps.yaml. Keep this warning
        when the rest of the checker is retired.
        """
        types = args.get("inverter_type")
        for slot, inverter_type in enumerate(types if isinstance(types, (list, tuple)) else [types]):
            if slot not in discovered and isinstance(inverter_type, str) and inverter_type.strip().lower() in TESLEMETRY_INVERTER_TYPES:
                self._warn_check(
                    warnings,
                    "Warn: Teslemetry: inverter slot {} is configured by hand as {} beside the Powerwall discovery configures - it is almost certainly the same Powerwall, so remove that slot from apps.yaml, or it is counted and driven twice".format(
                        slot, inverter_type
                    ),
                )

    def _user_value(self, setting, slot):
        """The apps.yaml value the coordinator keeps for setting at slot, or None.

        A single value is the user's for every slot for a kept setting, but slot 0's only for reported tuning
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
        device_id = report["inverters"][0]["device_id"]
        slot_of = self.discovery_slot_map()
        args = self.base.args
        warnings = []
        slot = slot_of.get(device_id)
        if slot is None:
            if device_id not in {entry.get("device_id") for entry in self.discovery_standby()}:
                self._warn_check(warnings, "Warn: Teslemetry: discovery gave the Powerwall {} no slot, the previous automatic configuration would configure it".format(device_id))
            return warnings
        self._check_manual_tesla_slots(warnings, set(slot_of.values()), args)

        user_wins = set(TESLEMETRY_KEEP_USER_SETTINGS) | set(WRITTEN_TUNING)
        for setting, value in legacy.items():
            if setting == "num_inverters":
                continue
            live = args.get(setting)
            if setting in SUMMED_SETTINGS:
                live_list = list(live) if isinstance(live, (list, tuple)) else ([] if live is None else [live])
                counted = [entry for entry in value if isinstance(entry, str)]
                missing = [entry for entry in counted if entry not in live_list]
                if missing:
                    self._warn_check(warnings, "Warn: Teslemetry: discovery set {} to {}, the previous automatic configuration would also count {}".format(setting, live_list, missing))
                for entry in sorted({entry for entry in counted if live_list.count(entry) > 1}):
                    self._warn_check(warnings, "Warn: Teslemetry: discovery lists {} {} times in {} - counted twice".format(entry, live_list.count(entry), setting))
                continue
            expected = slot_value(value, 0)
            actual = slot_value(live, slot)
            single = self.apps_yaml_value(setting)
            if setting == "inverter_limit_charge" and single is not None and not isinstance(single, (list, tuple)):
                # Reported tuning bound with overwrite=False: the previous configuration kept a single apps.yaml value whole,
                # where the coordinator gives it to slot 0 only (a kept setting's single value is the user's at every slot)
                expected = single
            if setting in user_wins:
                user = self._user_value(setting, slot)
                if user is not None:
                    if setting in TESLEMETRY_KEEP_USER_SETTINGS or setting == "inverter_limit_charge":
                        self._log_check_once("Info: Teslemetry: {}[{}] keeps your apps.yaml value {}, as the previous automatic configuration did".format(setting, slot, user))
                    else:
                        self._log_check_once("Info: Teslemetry: {}[{}] keeps your apps.yaml value {}, where the previous automatic configuration used {}".format(setting, slot, user, expected))
                    continue
            if setting in INVERT_SETTINGS:
                expected, actual = str(expected).lower() == "true", str(actual).lower() == "true"
            if actual != expected:
                self._warn_check(warnings, "Warn: Teslemetry: discovery set {}[{}] to {}, the previous automatic configuration would set {}".format(setting, slot, actual, expected))

        if not warnings:
            self._log_check_once("Teslemetry: discovery configuration matches the previous automatic configuration")
        return warnings

    @writes
    async def schedule_event(self, entity_id, value):
        """Stage a schedule entity write into pending_schedule; the write switch commits it.

        Reserve needs no write switch (fox parity) since it is not part of window atomicity; like a commit it is asserted
        once Predbat's writes settle.
        Invalid times fall back to 00:00:00 and non-numeric SOC/reserve values are rejected.
        """
        if entity_id.endswith("_schedule_write"):
            if value in ("turn_on", "toggle"):
                await self.apply_schedule()
            self.publish_schedule_entities()
            return
        if entity_id.endswith("_schedule_reserve"):
            try:
                reserve = max(0, min(100, int(float(value))))
            except (ValueError, TypeError):
                self.log("Warn: Teslemetry invalid schedule reserve value {}".format(value))
                return
            self._update_hold_lift(int(self.schedule.get("reserve", 20)), reserve)
            self.pending_schedule["reserve"] = reserve
            self.schedule["reserve"] = reserve
            await self.save_schedule()
            self.publish_schedule_entities()
            self._request_assert()
            return
        direction = None
        if "_schedule_charge_" in entity_id:
            direction = "charge"
        elif "_schedule_discharge_" in entity_id:
            direction = "discharge"
        if not direction:
            self.log("Warn: Teslemetry unhandled schedule event {} = {}".format(entity_id, value))
            return
        window = self.pending_schedule.setdefault(direction, {})
        if entity_id.endswith("_start_time") or entity_id.endswith("_end_time"):
            attribute = "start_time" if entity_id.endswith("_start_time") else "end_time"
            window[attribute] = value if value in OPTIONS_TIME_FULL else "00:00:00"
        elif entity_id.endswith("_soc"):
            try:
                window["soc"] = max(0, min(100, int(float(value))))
            except (ValueError, TypeError):
                self.log("Warn: Teslemetry invalid schedule soc value {}".format(value))
                return
        elif entity_id.endswith("_enable"):
            if value == "turn_on":
                window["enable"] = 1
            elif value == "turn_off":
                window["enable"] = 0
            elif value == "toggle":
                window["enable"] = 0 if window.get("enable") else 1
        else:
            self.log("Warn: Teslemetry unhandled schedule event {} = {}".format(entity_id, value))
            return
        self.publish_schedule_entities()

    @writes
    async def _command(self, path, body):
        """POST a command; return True only if both the transport and the application layer succeeded.

        A 2xx HTTP status with a parsed JSON body is not sufficient on its own: Teslemetry/Fleet API can
        return HTTP 200 carrying an application-level failure, so the body is also checked for a truthy
        "error" key or a numeric "response.code" of 400 or above.
        """
        result = await self._request("POST", "/api/1/energy_sites/{}/{}".format(self.site_id, path), json_body=body)
        if result is None:
            return False
        if isinstance(result, dict):
            if result.get("error"):
                self.log("Warn: Teslemetry command to {} failed (application error): {}".format(path, str(result)[:200]))
                return False
            response = result.get("response")
            if isinstance(response, dict):
                code = response.get("code")
                if isinstance(code, (int, float)) and not isinstance(code, bool) and code >= 400:
                    self.log("Warn: Teslemetry command to {} failed (response code {}): {}".format(path, code, str(result)[:200]))
                    return False
        return True

    async def _apply_command(self, key, signature, sender, force=False):
        """Send a control command only when its value has actually changed, to cut Teslemetry command-credit spend.

        `key` identifies which control this is ("operation_mode", "backup_reserve", "grid_charging",
        "export_rule" or "tariff") and `signature` is a comparable representation of the value being
        asserted (e.g. the mode string, or a canonical JSON serialisation of a built tariff body).
        When `signature` already matches the last confirmed-sent value for `key`, `sender` is not
        called at all - this is the actual command-credit saving, since the TESLA service hooks fire
        their loopback event every cycle regardless of whether anything changed.

        Invariant (failure-retry): the dedupe cache is updated ONLY after a confirmed-successful send
        (a True return from `sender`), never on a skip or a failure. A dropped/failed command therefore
        leaves the cache stale, so the very next cycle's loopback event re-sends the same value instead
        of being silently skipped forever - failure-retry is preserved even though every-cycle sends of
        an unchanged value are deduped away.

        `force=True` bypasses the cache check and always calls `sender`, still refreshing the cache on
        success. This lets a corrective write be sent even when a (present or future) pre-seeded
        cache entry already happens to match what is about to be sent.

        Drift refresh: "operation_mode", "backup_reserve", "export_rule" and "grid_charging" are refreshed from the
        device's actual state at boot and every SITE_INFO_RECHECK_SECONDS (see `refresh_device_settings`), so a value
        changed outside this process is re-sent within one recheck. "tariff" is not: site_info's tariff blobs are not
        compared. Anything a recheck does not correct - including a device that keeps reporting a value it will not
        take - is caught by run()'s FORCED_ASSERT_SECONDS re-assert, which bypasses this cache for the whole tuple
        (GH#5157).
        """
        if not force and self._last_sent.get(key) == signature:
            return True
        ok = await sender()
        if ok:
            self._last_sent[key] = signature
        return ok

    @writes
    async def set_operation_mode(self, mode, force=False):
        """Set the Powerwall operation mode (self_consumption/autonomous/backup), deduped on write-on-change."""
        return await self._apply_command("operation_mode", mode, lambda: self._command("operation", {"default_real_mode": mode}), force=force)

    @writes
    async def set_backup_reserve(self, percent, force=False):
        """Set the backup reserve percentage, deduped on write-on-change.

        The full 0-100 range is forwarded as-is: the /backup endpoint accepts any value in 0-100 (the Home
        Assistant tesla_fleet integration exposes backup_reserve_percent as a 0-100 number over the same
        api.backup call), so a 100% charge target is accepted rather than rejected - there is no persistent
        failure/retry loop. Users report the Powerwall snaps a request above 80% up to 100% (as the Tesla
        app does); the exact device handling of intermediate >80% values is a pilot follow-up.
        """
        percent = int(percent)
        return await self._apply_command("backup_reserve", percent, lambda: self._command("backup", {"backup_reserve_percent": percent}), force=force)

    @writes
    async def set_grid_charging(self, allow, force=False):
        """Allow or disallow charging the battery from the grid, deduped on write-on-change."""
        return await self._apply_command("grid_charging", bool(allow), lambda: self._command("grid_import_export", {"disallow_charge_from_grid_with_solar_installed": not allow}), force=force)

    @writes
    async def set_export_rule(self, rule, force=False):
        """Set the grid export rule (never/pv_only/battery_ok), deduped on write-on-change."""
        return await self._apply_command("export_rule", rule, lambda: self._command("grid_import_export", {"customer_preferred_export_rule": rule}), force=force)

    @writes
    async def set_grid_import_export(self, export_rule, grid_charging, force=False):
        """Assert the export rule and grid-charging flag together in a SINGLE grid_import_export POST.

        The Fleet/Teslemetry grid_import_export endpoint carries both customer_preferred_export_rule and
        disallow_charge_from_grid_with_solar_installed, so writing them together costs one API call instead
        of the two that separate set_export_rule + set_grid_charging make when both change in the same control
        cycle (e.g. entering an export window: pv_only+grid-on -> battery_ok+grid-off). Deduped on the pair
        using the SAME per-field cache keys ("export_rule"/"grid_charging") the individual setters use, so
        manual select/switch overrides stay coherent: a POST fires when either field differs from its last-sent
        value (or force=True), always sends both fields, and refreshes both cache entries on success.
        """
        allow = bool(grid_charging)
        if not force and self._last_sent.get("export_rule") == export_rule and self._last_sent.get("grid_charging") == allow:
            return True
        body = {"customer_preferred_export_rule": export_rule, "disallow_charge_from_grid_with_solar_installed": not allow}
        ok = await self._command("grid_import_export", body)
        if ok:
            self._last_sent["export_rule"] = export_rule
            self._last_sent["grid_charging"] = allow
        return ok

    def current_rates(self):
        """Return (import_rate, export_rate) in GBP/kWh from Predbat's rate data when available.

        Defaults to class constants if rates are unavailable. Rates from the base are in PENCE
        (pence per kWh), so they are divided by 100.0 to convert to GBP.
        """
        import_rate = self.DEFAULT_IMPORT_RATE
        export_rate = self.DEFAULT_EXPORT_RATE
        base = getattr(self, "base", None)
        if base is not None:
            minutes_now = getattr(base, "minutes_now", None)
            rate_import = getattr(base, "rate_import", None)
            rate_export = getattr(base, "rate_export", None)
            if minutes_now is not None and rate_import:
                import_rate = round(rate_import.get(minutes_now, self.DEFAULT_IMPORT_RATE * 100) / 100.0, 4)
            if minutes_now is not None and rate_export:
                export_rate = round(rate_export.get(minutes_now, self.DEFAULT_EXPORT_RATE * 100) / 100.0, 4)
        return import_rate, export_rate

    @staticmethod
    def _quantise_side(rate_dict, default_pence, exclude_ranges=()):
        """Quantise a per-minute pence rate dict into <=3 named GBP tiers over today+tomorrow.

        Samples every 30 minutes for today (minutes 0-1439) and tomorrow (1440-2879), converts to
        GBP clamped at 0 and rounded to whole pence, then either maps <=3 distinct values one-to-one
        onto the real tiers (cheapest -> SUPER_OFF_PEAK) or splits [min,max] into 3 equal-width bands
        priced at each band's mean. Returns (tier_prices, today_tiers, tomorrow_tiers) where the slot
        lists only ever name tiers present in tier_prices (matched sets).

        exclude_ranges is a list of (start_min, end_min) absolute-minute ranges (today 0-1439,
        tomorrow 1440-2879) whose slots are a scheduled export - they are priced via the reserved
        ON_PEAK boost band, not the 3 real bands, so they are kept OUT of the band definition here.
        Otherwise a saving-session/export spike would blow up the [min,max] range and collapse the
        whole normal day into a single tier. Excluded slots are still assigned a real tier (their
        value clamped into the excluded-slot-free range) but that tier is later overwritten by the
        boost, so the choice is immaterial. With no exclude_ranges this is byte-identical to before.
        """

        def slot_price(minute):
            """Convert a per-minute pence rate to GBP, clamped at 0 and rounded to whole pence."""
            pence = rate_dict.get(minute, default_pence)
            return round(max(0.0, pence) / 100.0, 2)

        def is_excluded(minute):
            """True if a sample minute falls in a scheduled-export range (priced via ON_PEAK instead)."""
            return any(start <= minute < end for start, end in exclude_ranges)

        sample_minutes = list(range(0, 2880, SLOT_MINUTES))
        combined = [slot_price(minute) for minute in sample_minutes]
        today = combined[:SLOTS_PER_DAY]
        tomorrow = combined[SLOTS_PER_DAY:]
        # Values that DEFINE the bands exclude scheduled-export slots so a spike cannot dominate.
        band_values = [price for minute, price in zip(sample_minutes, combined) if not is_excluded(minute)]
        if not band_values:
            band_values = list(combined)
        low, high = min(band_values), max(band_values)
        distinct = sorted(set(band_values))

        def clamp(value):
            """Clamp a slot value into the (excluded-slot-free) band range before tier assignment."""
            return min(max(value, low), high)

        if len(distinct) <= len(REAL_TIERS):
            value_to_tier = {value: REAL_TIERS[index] for index, value in enumerate(distinct)}
            tier_prices = {tier: value for value, tier in value_to_tier.items()}

            def band_of(value):
                """Return the tier for a value by nearest non-excluded distinct price.

                An excluded (scheduled-export) slot can carry an in-range price that is not itself one
                of the non-excluded distinct prices, so an exact lookup would KeyError; its tier is
                overwritten by the boost anyway, so mapping to the nearest distinct price is safe.
                """
                target = clamp(value)
                return value_to_tier.get(target) or value_to_tier[min(distinct, key=lambda price: abs(price - target))]

        else:
            width = (high - low) / len(REAL_TIERS)
            buckets = {index: [] for index in range(len(REAL_TIERS))}

            def band_index(value):
                """Return 0..2 for the equal-width band a value falls in (clamped)."""
                if width <= 0:
                    return 0
                return min(len(REAL_TIERS) - 1, int((value - low) / width))

            for price in band_values:
                buckets[band_index(price)].append(price)
            tier_prices = {REAL_TIERS[index]: round(sum(values) / len(values), 2) for index, values in buckets.items() if values}

            def band_of(value):
                """Return the tier name for the band a value falls in (clamped into the band range)."""
                return REAL_TIERS[band_index(clamp(value))]

        today_tiers = [band_of(value) for value in today]
        tomorrow_tiers = [band_of(value) for value in tomorrow]
        return tier_prices, today_tiers, tomorrow_tiers

    @staticmethod
    def _tesla_dow(python_weekday):
        """Return Tesla's fromDayOfWeek for a Python weekday.

        Tesla's tariff_content_v2 fromDayOfWeek/toDayOfWeek use Monday=0..Sunday=6, the same
        convention as datetime.weekday(), so this is the identity mapping (GH#4610 - the previous
        Sunday=0 mapping shifted every boost band one day late). Kept as a named helper so the
        convention is stated in exactly one place.
        """
        return python_weekday

    @staticmethod
    def _coalesce_day(slot_tiers):
        """Coalesce a 48-slot tier list into [(from_min, to_min, tier), ...] partitioning [0,1440)."""
        intervals = []
        index = 0
        while index < SLOTS_PER_DAY:
            tier = slot_tiers[index]
            run_end = index
            while run_end < SLOTS_PER_DAY and slot_tiers[run_end] == tier:
                run_end += 1
            intervals.append((index * SLOT_MINUTES, run_end * SLOT_MINUTES, tier))
            index = run_end
        return intervals

    @staticmethod
    def _side_layout(today_tiers, tomorrow_tiers, today_dow):
        """Place today's coalesced shape on today_dow, tomorrow's on the next day, replicate tomorrow's on the rest."""
        today_intervals = TeslemetryAPI._coalesce_day(today_tiers)
        tomorrow_intervals = TeslemetryAPI._coalesce_day(tomorrow_tiers)
        layout = {}
        for day in range(7):
            if day == today_dow % 7:
                layout[day] = list(today_intervals)
            else:
                layout[day] = list(tomorrow_intervals)
        return layout

    @staticmethod
    def _day_runs(layout):
        """Group days 0-6 sharing an identical interval list into maximal contiguous day-of-week runs.

        _side_layout replicates tomorrow's shape onto every day except today, so 6 of the 7 entries
        are typically byte-identical - grouping first means callers emit one ranged period per run
        instead of one period per individual day. Returns [(from_day, to_day, intervals), ...],
        sorted; runs never wrap past day 6 back to day 0, since a run only ever extends forward.
        """
        by_signature = {}
        for day in range(7):
            by_signature.setdefault(tuple(layout.get(day, [])), []).append(day)

        runs = []
        for intervals, days in by_signature.items():
            days = sorted(days)
            run_start = run_end = days[0]
            for day in days[1:]:
                if day == run_end + 1:
                    run_end = day
                else:
                    runs.append((run_start, run_end, intervals))
                    run_start = run_end = day
            runs.append((run_start, run_end, intervals))
        runs.sort()
        return runs

    @staticmethod
    def _render_side(layout, tier_prices):
        """Render a per-day interval layout into (energy_charges_side, tou_periods), matched tier sets only."""
        periods = {}
        used = set()
        for from_day, to_day, intervals in TeslemetryAPI._day_runs(layout):
            for frm, to, tier in intervals:
                from_hour, from_minute = frm // 60, frm % 60
                if to >= 1440:
                    to_hour, to_minute = 0, 0
                else:
                    to_hour, to_minute = to // 60, to % 60
                periods.setdefault(tier, {"periods": []})["periods"].append({"fromDayOfWeek": from_day, "toDayOfWeek": to_day, "fromHour": from_hour, "fromMinute": from_minute, "toHour": to_hour, "toMinute": to_minute})
                used.add(tier)
        rates = {tier: price for tier, price in tier_prices.items() if tier in used}
        energy_charges_side = {"ALL": {"rates": {"ALL": 0}}, "AllYear": {"rates": rates}}
        return energy_charges_side, periods

    @staticmethod
    def _carve_interval(intervals, start_min, end_min, tier):
        """Remove [start_min, end_min) from a day's partitioning intervals and insert (start, end, tier).

        Removes the time range [start_min, end_min) from a single day's partitioning intervals and inserts
        a new interval (start_min, end_min, tier). The result stays sorted and continues to partition
        [0, 1440) exactly.
        """
        out = []
        for frm, to, existing in intervals:
            if to <= start_min or frm >= end_min:
                out.append((frm, to, existing))
                continue
            if frm < start_min:
                out.append((frm, start_min, existing))
            if to > end_min:
                out.append((end_min, to, existing))
        out.append((start_min, end_min, tier))
        out.sort()
        return out

    @staticmethod
    def _boost_segments(window, now_min):
        """Decide which day(s) the boost lands on for the window's current-or-next occurrence.

        Returns [(day_offset, from_min, to_min)] with day_offset 0=today / 1=tomorrow. A same-day window
        already finished today (end <= now) rolls to tomorrow; otherwise it stays today. A midnight-wrapped
        window splits across today and tomorrow, except when we are already inside its post-midnight tail
        (now < end), where only today's head [0, end) still needs the boost.

        A window ending exactly at midnight has no tomorrow tail at all: [start, 1440) already is the
        whole window. Emitting the empty [0, 0) tail anyway would carve a zero-length interval, which
        _render_side encodes as fromHour/fromMinute/toHour/toMinute all zero - the same encoding it uses
        for a period running to the end of the day - so tomorrow would be priced at the boost rate from
        end to end.
        """
        start_min, end_min = window
        if start_min < end_min:
            offset = 0 if end_min > now_min else 1
            return [(offset, start_min, end_min)]
        if now_min < end_min:
            return [(0, 0, end_min)]
        if end_min == 0:
            return [(0, start_min, 1440)]
        return [(0, start_min, 1440), (1, 0, end_min)]

    @staticmethod
    def _apply_boost(buy_layout, sell_layout, segments, today_dow):
        """Carve BOOST_TIER onto (today_dow + offset) % 7 for each (offset, from, to) segment, both sides.

        Mutates both layouts in place, carving BOOST_TIER onto (today_dow + offset) % 7 for each
        (offset, from, to) segment.
        """
        for layout in (buy_layout, sell_layout):
            for offset, seg_start, seg_end in segments:
                day = (today_dow + offset) % 7
                layout[day] = TeslemetryAPI._carve_interval(layout[day], seg_start, seg_end, BOOST_TIER)

    def _rate_side(self, rate_dict, default_gbp, exclude_ranges=()):
        """Return the 4-tuple (energy_charges_side, tou_periods, tier_prices, layout) for one side.

        layout is None in the flat/fallback branch (no rates), signalling build_tariff to skip the boost;
        otherwise it is the per-DOW interval layout the boost carves into. exclude_ranges names the
        scheduled-export slots to keep out of the real-tier band definition (see _quantise_side).
        """
        if not rate_dict:
            flat = round(max(0.0, default_gbp), 2)
            return {"ALL": {"rates": {"ALL": flat}}}, {}, {"SUPER_OFF_PEAK": flat}, None
        today_dow = self._tesla_dow(self._local_today_weekday())
        tier_prices, today_tiers, tomorrow_tiers = self._quantise_side(rate_dict, default_gbp * 100.0, exclude_ranges)
        layout = self._side_layout(today_tiers, tomorrow_tiers, today_dow)
        return (*self._render_side(layout, tier_prices), tier_prices, layout)

    def _local_today_weekday(self):
        """Return the site-local weekday (0=Mon) from base.now_utc, falling back to the system clock in tests.

        base.now_utc is Predbat's clock in the configured timezone, so this follows clock_skew and a
        test-pinned clock. It replaced base.now, the host timezone's clock, when that second clock
        was removed - taking the weekday from the host would disagree with the configured timezone
        around midnight, and silently ignore a skew.
        """
        base = getattr(self, "base", None)
        now = getattr(base, "now_utc", None) if base is not None else None
        if now is None:
            now = datetime.now(getattr(self, "local_tz", None) or timezone.utc)
        return now.weekday()

    def _committed_window(self, direction):
        """Return (start_min, end_min) for a committed charge/discharge window when enabled, else None."""
        window = self.schedule.get(direction, {})
        if not window.get("enable"):
            return None
        start = self.time_to_minutes(window.get("start_time", "00:00:00"))
        end = self.time_to_minutes(window.get("end_time", "00:00:00"))
        return None if start == end else (start, end)

    def _discharge_window(self):
        """Return (start_min, end_min) for the committed discharge window when enabled, else None."""
        return self._committed_window("discharge")

    @staticmethod
    def _export_band(window, minutes_now):
        """Return the part of a running export window that goes into the signal tariff now, else None.

        Only once the window starts (GH#5960): pushed any earlier, Tesla's optimiser sees an upcoming
        sale worth more than covering house load and holds the battery through the run-up, so the house
        imports while Predbat's plan has the battery serving it.

        Never more than EXPORT_BAND_LOOKAHEAD_MINUTES ahead (GH#4887): a long flat band leaves the
        optimiser free to cover the house first and export at the end, so part of the export is lost.
        The band end moves forward EXPORT_BAND_STEP_MINUTES at a time, counted from the window start,
        which keeps 10-30 minutes ahead and caps at the window end. It is worked out from the window and
        the clock alone, so a restart builds the same band and set_tariff's dedupe pushes once per step.

        Both edges are rounded down to BAND_ALIGN_MINUTES, which matters only when an inverter clock skew
        moves the committed window off a 5-minute boundary; the band then ends at the rounded end. The
        exception is an end of 23:59, which is midnight (see below).
        Midnight wrap is supported (the returned end may be numerically before the start).
        """
        if not window:
            return None
        start, end = window
        if (minutes_now - start) % 1440 >= (end - start) % 1440:
            return None
        band_start = start - start % BAND_ALIGN_MINUTES
        # An end of 23:59 is how execute.py commits a window reaching midnight on an inverter that cannot
        # span it (TESLA), not a skewed edge, so it counts as midnight rather than rounding down to 23:55.
        band_end = 0 if end == 1439 else end - end % BAND_ALIGN_MINUTES
        length = (band_end - band_start) % 1440
        elapsed = (minutes_now - band_start) % 1440
        if elapsed >= length:
            return None
        reach = min(length, EXPORT_BAND_LOOKAHEAD_MINUTES + EXPORT_BAND_STEP_MINUTES * (elapsed // EXPORT_BAND_STEP_MINUTES))
        return (band_start, (band_start + reach) % 1440)

    def _charge_window(self):
        """Return (start_min, end_min) for the committed charge window when enabled, else None."""
        return self._committed_window("charge")

    def _signal_windows(self, minutes_now):
        """Return (charge_window, export_band) as they go into the signal tariff at minutes_now.

        sync_tariff builds the tariff from these and evaluate_schedule_tbc picks the idle mode from
        them, so the mode and the tariff cannot disagree about whether there is a band to act on.
        """
        return self._charge_window(), self._export_band(self._discharge_window(), minutes_now)

    @staticmethod
    def _window_intervals(window):
        """Split a (start, end) minute window into non-wrapping [from, to) ranges inside one day.

        A window whose start is after its end wraps midnight and becomes two ranges - unless it ends
        exactly at midnight (end == 0), in which case the [start, 1440) half already is the whole
        window and a [0, 0) tail must not be emitted (see the comment below). Because the same shape
        is written to every day of the week, that is all a midnight crossing needs here - there is no
        "which day does this land on" question of the kind _boost_segments has to answer on the
        real-rate path.
        """
        if not window:
            return []
        start, end = window
        if start == end:
            return []
        if start < end:
            return [(start, end)]
        # end == 0 means "runs to midnight": the [start, 1440) half is the whole window. A [0, 0)
        # tail renders as fromHour/toHour 0,0 - the same encoding _render_side uses for end-of-day
        # (to >= 1440) - so emitting it would carve the band over the entire day instead of none of it.
        return [(start, 1440)] if end == 0 else [(start, 1440), (0, end)]

    @staticmethod
    def _signal_layout(charge_window, export_window):
        """Return the per-day interval layout for the signal tariff, identical on all seven days.

        Starts from a base band covering the whole day and carves the export then charge windows into
        it. Predbat's optimiser guarantees the two windows never overlap, so the carve order decides
        no minute's band; it is fixed only so the rendered output is deterministic.
        """
        intervals = [(0, 1440, SIGNAL_BASE_TIER)]
        for window, tier in ((export_window, SIGNAL_PEAK_TIER), (charge_window, SIGNAL_CHEAP_TIER)):
            for start, end in TeslemetryAPI._window_intervals(window):
                intervals = TeslemetryAPI._carve_interval(intervals, start, end, tier)
        return {day: list(intervals) for day in range(7)}

    def build_signal_tariff(self, charge_window=None, export_window=None):
        """Build the signal tariff: fixed 0p/50p/100p bands over the committed windows (GH#4892).

        Deliberately reads no clock, no day-of-week and no live SOC itself, so the serialised body
        changes only when a window changes or the caller's export band steps forward (every 20 minutes
        during an export, GH#4887) - which is what makes set_tariff's write-on-change dedupe mean
        something rather than firing once a day on the calendar alone. One layout serves both sides
        and only the price map differs, so the buy and sell periods cannot drift apart.
        """
        layout = self._signal_layout(charge_window, export_window)
        buy_charges, buy_periods = self._render_side(layout, SIGNAL_BUY_PRICES)
        sell_charges, sell_periods = self._render_side(layout, SIGNAL_SELL_PRICES)
        return self._assemble_tariff("PREDBAT", buy_charges, buy_periods, sell_charges, sell_periods)

    @staticmethod
    def _boost_price(*price_maps):
        """Return the synthetic boost price: strictly above every real band and at least the floor."""
        horizon_max = max([value for prices in price_maps for value in prices.values()] + [0.0])
        return max(TeslemetryAPI.EXPORT_SELL_RATE, round(2 * horizon_max, 2))

    def build_tariff(self, discharge_window=None, now_min=None):
        """Build the single PREDBAT tariff: real 3-band buy/sell rates plus an optional ON_PEAK export boost.

        Buy comes from rate_import, sell from rate_export, each quantised over today+tomorrow local days.
        When discharge_window is given, an ON_PEAK band priced above every real band is carved over that
        window on its current-or-next occurrence's real day(s) (today if it still ends now/later, else
        tomorrow; split across today+tomorrow for a midnight wrap), both sides - buy mirrors sell so it
        never grid-charges to re-export. now_min defaults to the live local clock.
        """
        if now_min is None:
            now_min = self.get_minutes_now()
        import_gbp, export_gbp = self.current_rates()
        today_dow = self._tesla_dow(self._local_today_weekday())
        # Compute the boost segments BEFORE quantising so the scheduled-export slots can be kept out of
        # the real-tier band definition - they are priced via the reserved ON_PEAK band, and leaving a
        # saving-session/export spike in would blow up the [min,max] range and flatten the normal day.
        segments = self._boost_segments(discharge_window, now_min) if discharge_window is not None else []
        exclude_ranges = [(offset * 1440 + seg_start, offset * 1440 + seg_end) for offset, seg_start, seg_end in segments]
        buy_charges, buy_periods, buy_prices, buy_layout = self._rate_side(self._side_rates("import"), import_gbp, exclude_ranges)
        sell_charges, sell_periods, sell_prices, sell_layout = self._rate_side(self._side_rates("export"), export_gbp, exclude_ranges)
        code = "PREDBAT"
        # buy_layout/sell_layout are None only in the flat-fallback branch (no rate data, priced via the
        # ALL field) - there are no per-day bands to carve a boost into, and that degenerate zero-rate-data
        # case is not a normal production state, so the boost is intentionally skipped there.
        if segments and buy_layout is not None and sell_layout is not None:
            boost = self._boost_price(buy_prices, sell_prices)
            self._apply_boost(buy_layout, sell_layout, segments, today_dow)
            buy_charges, buy_periods = self._render_side(buy_layout, {**buy_prices, BOOST_TIER: boost})
            sell_charges, sell_periods = self._render_side(sell_layout, {**sell_prices, BOOST_TIER: boost})
        return self._assemble_tariff(code, buy_charges, buy_periods, sell_charges, sell_periods)

    def _side_rates(self, kind):
        """Return the base rate dict for 'import'/'export', or {} when no base is wired (tests/fallback).

        Reads the live reference: fetch publishes rate_import/rate_export atomically (built into a
        local and assigned once), so a reader always sees a complete dict, never a half-built one.
        """
        base = getattr(self, "base", None)
        if base is None:
            return {}
        return getattr(base, "rate_import" if kind == "import" else "rate_export", {}) or {}

    def _assemble_tariff(self, code, buy_charges, buy_periods, sell_charges, sell_periods):
        """Assemble the top-level tariff_content_v2 dict from prebuilt buy/sell charge + period blocks."""
        common = {
            "min_applicable_demand": 0,
            "max_applicable_demand": 0,
            "monthly_minimum_bill": 0,
            "monthly_charges": 0,
            "daily_charges": [{"name": "Charge", "amount": 0}],
            "demand_charges": {"ALL": {"rates": {"ALL": 0}}, "AllYear": {"rates": {}}},
        }
        buy_seasons = {"AllYear": {"fromMonth": 1, "fromDay": 1, "toMonth": 12, "toDay": 31, "tou_periods": buy_periods}}
        sell_seasons = {"AllYear": {"fromMonth": 1, "fromDay": 1, "toMonth": 12, "toDay": 31, "tou_periods": sell_periods}}
        return {
            "version": 1,
            "utility": "Predbat",
            "code": code,
            "name": "Predbat",
            "currency": "GBP",
            "daily_demand_charges": {},
            "energy_charges": buy_charges,
            "seasons": buy_seasons,
            "sell_tariff": {**common, "utility": "Predbat", "energy_charges": sell_charges, "seasons": sell_seasons},
            **common,
        }

    @writes
    async def set_tariff(self, tariff, force=False):
        """Push a prebuilt tariff via time_of_use_settings, deduped on the serialised tou_settings body.

        Also asserts optimization_strategy=TARIFF_OPTIMIZATION_STRATEGY on every push (GH#4600):
        without it, Time-Based Control can silently stay in Balanced mode and never export, and there
        is no read endpoint to detect that drift, so reasserting it alongside the tariff is the only
        available mitigation. It is included in the dedupe signature so any future change to the
        strategy forces a re-push rather than being masked by an unrelated-looking tariff match.

        Prices are rounded to whole pence upstream so per-cycle rate nudges do not change the JSON;
        a re-push therefore fires only on a genuine band, boost-window or day-of-week change.
        """
        body = {"optimization_strategy": TARIFF_OPTIMIZATION_STRATEGY, "tariff_content_v2": tariff}
        signature = json.dumps(body, sort_keys=True)
        return await self._apply_command("tariff", signature, lambda: self._command("time_of_use_settings", {"tou_settings": body}), force=force)

    @writes
    async def sync_tariff(self, force=False):
        """Build the tariff from current rates + committed discharge window and push it (deduped).

        Cheap to call every cycle: set_tariff only reaches the API when the serialised tariff changes,
        i.e. on a genuine rate-band, discharge-window or day-of-week change. Gated on read-only mode.
        `force=True` bypasses that dedupe, for run()'s FORCED_ASSERT_SECONDS re-assert.

        With teslemetry_tbc_control set the signal tariff is pushed instead of the real-rate one. Its
        discharge window only reaches the tariff while it is running, and then at most 30 minutes ahead
        (see _export_band), so it depends on the committed windows and the clock. That costs a push as
        the band appears, one per 20-minute extension of a window longer than 30 minutes, and one as it
        is withdrawn.

        The real-rate path keeps the whole committed window: it also uses it to keep the export slots
        out of the band quantisation, and outside the window the device is in self_consumption, which
        does not act on the tariff, so it has no run-up hold to avoid.
        """
        if self._is_read_only():
            return True
        if getattr(self, "tbc_control", self.DEFAULT_TBC_CONTROL):
            tariff = self.build_signal_tariff(*self._signal_windows(self.get_minutes_now()))
        else:
            tariff = self.build_tariff(self._discharge_window())
        return await self.set_tariff(tariff, force=force)

    def _is_read_only(self):
        """Return True if Predbat is configured read-only, so device-write commands must not be sent.

        Reads the configuration via get_arg rather than the base's set_read_only attribute: the attribute
        defaults to True in the PredBat constructor and is only refreshed from config during the fetch cycle,
        which runs AFTER phase-1 components start - so at component-start time the attribute would always
        read True even for read-write instances. load_user_config(load_config=True) runs before phase-1
        component start, so get_arg returns the real configured value here.
        """
        if getattr(self, "base", None) is None:
            return False
        return bool(self.get_arg("set_read_only", False))

    @writes
    async def select_event(self, entity_id, value):
        """Handle select changes routed from the service-hook loopback."""
        if "_schedule_" in entity_id:
            await self.schedule_event(entity_id, value)
            return
        success = False
        if entity_id.endswith("_operation_mode") and value in OPERATION_MODES:
            success = await self.set_operation_mode(value)
        elif entity_id.endswith("_allow_export") and value in EXPORT_RULES:
            success = await self.set_export_rule(value)
        else:
            self.log("Warn: Teslemetry unhandled select_event {} = {}".format(entity_id, value))
            return
        if success:
            self.publish_control(entity_id, value)
        else:
            self.log("Warn: Teslemetry command failed for {} = {} (state not updated)".format(entity_id, value))

    @writes
    async def number_event(self, entity_id, value):
        """Handle number changes routed from the service-hook loopback.

        Guards the int(float(value)) conversion: a number.increment/decrement service call can
        forward value=None, which would otherwise raise a TypeError out of the dispatch loop.
        """
        if "_schedule_" in entity_id:
            await self.schedule_event(entity_id, value)
            return
        if entity_id.endswith("_backup_reserve"):
            try:
                percent = max(0, min(100, int(float(value))))
            except (ValueError, TypeError):
                self.log("Warn: Teslemetry invalid number_event value for {}: {}".format(entity_id, value))
                return
            if await self.set_backup_reserve(percent):
                self.publish_control(entity_id, percent)
            else:
                self.log("Warn: Teslemetry backup_reserve command failed (state not updated)")
        else:
            self.log("Warn: Teslemetry unhandled number_event {} = {}".format(entity_id, value))

    @writes
    async def switch_event(self, entity_id, service):
        """Handle switch service calls routed from the service-hook loopback."""
        if "_schedule_" in entity_id:
            await self.schedule_event(entity_id, service)
            return
        if entity_id.endswith("_allow_charging_from_grid"):
            allow = service != "turn_off"
            if await self.set_grid_charging(allow):
                self.publish_control(entity_id, "on" if allow else "off")
            else:
                self.log("Warn: Teslemetry grid charging command failed (state not updated)")
        else:
            self.log("Warn: Teslemetry unhandled switch_event {} {}".format(entity_id, service))

    async def final(self):
        """Cleanup on shutdown."""
        self.log("Info: TeslemetryAPI shutdown")


async def test_teslemetry_api(key, site_id=None, base_url=None, control=False, auth_method=None, token_expires_at=None, token_hash=None, user_id=None, supabase_url=None, supabase_key=None, tbc_control=None):
    """Run a standalone test of the Teslemetry component against the live API.

    site_id is optional and acts as a filter over the sites discovered from /api/1/products; when
    omitted the account's first site is used. By default this is READ-ONLY: it polls the Powerwall
    and prints/publishes the entities and status but sends no control commands - the scheduler
    emulator and any crash-recovery writes are suppressed via set_read_only. Pass control=True to
    let the component send commands.

    tbc_control selects which control path a control=True run drives, and defaults to the component's
    own default (on, GH#5186) so the diagnostic matches production. That default means a --control run
    pushes the signal tariff and puts the Powerwall in autonomous mode; pass tbc_control=False to drive
    the real-rate tariff and reserve path instead. It has no effect on a read-only run, which sends
    nothing either way.

    auth_method="oauth" exercises the direct-Fleet-API OAuth path (mirrors Fox/Kraken/Solis) instead
    of the default static api_key mode: key is then the OAuth access token, token_expires_at/token_hash
    seed refresh state, and user_id is written into MockBase.args (as OAuthMixin's _do_refresh reads
    instance_id from self.base.args). A live refresh additionally needs a still-valid refresh token
    held server-side, and SUPABASE_URL/SUPABASE_KEY: supabase_url/supabase_key are exported into
    os.environ here (mirrors fox.py's test_fox_api) because OAuthMixin reads them from the environment
    rather than accepting them as component arguments - passing them straight to TeslemetryAPI would
    silently do nothing.

    Returns True only if the run connected and completed successfully. A failed connection -
    an auth failure (401/403) or an unsuccessful run() - returns False so main() can exit
    non-zero instead of a broken connection looking like a pass.
    """
    if supabase_url:
        os.environ["SUPABASE_URL"] = supabase_url
    if supabase_key:
        os.environ["SUPABASE_KEY"] = supabase_key

    if control:
        # Name the control path as well as the mode: on the default the run pushes the signal tariff and
        # switches the Powerwall to autonomous mode, which is a bigger change than "controls may change".
        path = "signal tariff + autonomous mode" if (TeslemetryAPI.DEFAULT_TBC_CONTROL if tbc_control is None else tbc_control) else "real-rate tariff + reserve"
        mode = "READ-WRITE (controls may change: {})".format(path)
    else:
        mode = "READ-ONLY (status only, no controls changed)"
    print("Testing Teslemetry API for site {} - {} - auth={}".format(site_id or "auto-discover", mode, auth_method or "api_key"))

    mock_base = MockBase()
    # Read-only by default so a bare test run only reports status and never changes the Powerwall.
    mock_base.args["set_read_only"] = not control
    if user_id:
        mock_base.args["user_id"] = user_id

    arg_dict = {"key": key, "site_id": site_id or "", "automatic": True}
    if tbc_control is not None:
        arg_dict["tbc_control"] = tbc_control
    if base_url:
        arg_dict["base_url"] = base_url
    if auth_method:
        arg_dict["auth_method"] = auth_method
    if token_expires_at:
        arg_dict["token_expires_at"] = token_expires_at
    if token_hash:
        arg_dict["token_hash"] = token_hash
    api = TeslemetryAPI(mock_base, **arg_dict)

    print("Calling run() once...")
    result = await api.run(seconds=0, first=True)
    await api.final()

    if api.api_auth_failed:
        print("FAILED: Teslemetry authentication failed (401/403) - check the --key token and --site-id are correct")
        return False
    if not result:
        print("FAILED: Teslemetry run did not complete successfully - see the warnings above")
        return False
    print("SUCCESS: Teslemetry run completed")
    return True


APPS_YAML_ROOT_KEY = "pred_bat"
# Maps a Predbat apps.yaml config item name to the test_teslemetry_api()/main() argument it feeds.
# user_id is deliberately not teslemetry-prefixed: it is the shared predbat.com instance id consulted
# by OAuthMixin's refresh for every OAuth-based component, not a Teslemetry-specific setting.
APPS_YAML_ARG_KEYS = {
    "teslemetry_key": "key",
    "teslemetry_site_id": "site_id",
    "teslemetry_base_url": "base_url",
    "teslemetry_auth_method": "auth_method",
    "teslemetry_token_expires_at": "token_expires_at",
    "teslemetry_token_hash": "token_hash",
    "user_id": "user_id",
    "supabase_url": "supabase_url",
    "supabase_key": "supabase_key",
}


def load_teslemetry_args_from_apps_yaml(path):
    """Load Teslemetry CLI arguments from a Predbat apps.yaml's pred_bat: section.

    Lets the standalone CLI harness be pointed at a real config file (--apps path) instead of every
    value - including a long OAuth access token - being pasted onto the command line and left sitting
    in shell history. Only keys actually present (and non-empty) in the file are returned, so an
    absent item is omitted rather than defaulted to None/empty and overriding a CLI flag or argparse
    default with a null.
    """
    from ruamel.yaml import YAML

    yaml = YAML(typ="safe")
    with open(path, "r") as f:
        data = yaml.load(f) or {}
    section = data.get(APPS_YAML_ROOT_KEY, data) or {}
    return {arg_name: section[config_name] for config_name, arg_name in APPS_YAML_ARG_KEYS.items() if section.get(config_name) not in (None, "")}


def main():  # pragma: no cover
    """Command line entry point to test the Teslemetry component against the live API."""
    parser = argparse.ArgumentParser(description="Test Teslemetry Tesla Powerwall API")
    parser.add_argument("--apps", default=None, help="Path to a Predbat apps.yaml (or an exported copy) to load teslemetry_key/site_id/base_url/auth_method/token_expires_at/token_hash/user_id from; any of --key etc below still override the file's values")
    parser.add_argument("--key", default=None, help="Teslemetry (or Fleet API) bearer token")
    parser.add_argument("--site-id", default=None, help="Optional Tesla energy site id to filter the sites discovered from /api/1/products (default: use the first site on the account)")
    parser.add_argument("--base-url", default=None, help="REST API base URL (default {})".format(TESLEMETRY_DEFAULT_URL))
    parser.add_argument("--control", action="store_true", help="Allow control commands to be sent (default is read-only: report status only, change nothing)")
    parser.add_argument(
        "--tbc-control",
        dest="tbc_control",
        default=None,
        action=argparse.BooleanOptionalAction,
        help="Which control path a --control run drives: --tbc-control pushes the signal tariff and autonomous mode, --no-tbc-control drives the real-rate tariff and reserve (default: the component's own default, currently on)",
    )
    parser.add_argument("--auth-method", default=None, choices=["api_key", "oauth"], help="'api_key' (default) for a static Teslemetry token, or 'oauth' for a direct Fleet API OAuth access token")
    parser.add_argument("--token-expires-at", default=None, help="OAuth access token expiry (ISO timestamp) - oauth mode only")
    parser.add_argument("--token-hash", default=None, help="Server-computed OAuth token hash for refresh dedup - oauth mode only")
    parser.add_argument("--user-id", default=None, help="predbat.com instance/user id, required by OAuthMixin to refresh - oauth mode only")
    parser.add_argument("--supabase-url", default=None, help="Supabase URL for OAuth token refresh - oauth mode only")
    parser.add_argument("--supabase-key", default=None, help="Supabase service key for OAuth token refresh - oauth mode only")

    args = parser.parse_args()
    file_args = load_teslemetry_args_from_apps_yaml(args.apps) if args.apps else {}

    key = args.key or file_args.get("key")
    if not key:
        parser.error("--key is required (directly, or via --apps pointing at a file with teslemetry_key set)")
    site_id = args.site_id or file_args.get("site_id")
    base_url = args.base_url or file_args.get("base_url")
    auth_method = args.auth_method or file_args.get("auth_method")
    token_expires_at = args.token_expires_at or file_args.get("token_expires_at")
    token_hash = args.token_hash or file_args.get("token_hash")
    user_id = args.user_id or file_args.get("user_id")
    supabase_url = args.supabase_url or file_args.get("supabase_url")
    supabase_key = args.supabase_key or file_args.get("supabase_key")

    ok = asyncio.run(
        test_teslemetry_api(
            key,
            site_id,
            base_url=base_url,
            control=args.control,
            auth_method=auth_method,
            token_expires_at=token_expires_at,
            token_hash=token_hash,
            user_id=user_id,
            supabase_url=supabase_url,
            supabase_key=supabase_key,
            tbc_control=args.tbc_control,
        )
    )
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
