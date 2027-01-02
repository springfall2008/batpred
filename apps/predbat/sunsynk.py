# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# Sunsynk Cloud API Library
# -----------------------------------------------------------------------------

"""Sunsynk Connect cloud API integration for Predbat.

Registers each discovered Sunsynk inverter as a ``SunsynkCloud`` Predbat inverter - a
parallel master/slave group as one, driven through its master (see parallel_groups) -
publishing monitoring sensors and DEYE-style schedule control entities. Predbat drives
those entities through the generic Inverter class; this module derives the Sunsynk work
mode internally and applies it by read-modify-write of the System Mode settings group
(the write endpoint silently discards anything larger - see SUNSYNK_SYSTEM_MODE_FIELDS).

Three auth methods: ``password`` (RSA-encrypted login, the default), ``password_legacy``
(the pre-2025 plaintext login, opt-in) and ``oauth`` (token injected by Predbat.com).
The RSA path never downgrades to the plaintext one — see ``fetch_token``.
"""

import argparse
import asyncio
import os
import hashlib
import json
import time
from datetime import datetime
import aiohttp
import yaml
from bindings import INVERT_SETTINGS, SUMMED_SETTINGS, WRITTEN_TUNING, slot_value
from component_base import ComponentBase, writes
from coordinator import inverter_record
from mock_base import MockBase
from oauth_mixin import OAuthMixin
from tou_schedule import TouScheduleMixin, MINUTES_PER_DAY
from sunsynk_const import (
    SUNSYNK_REGIONS,
    SUNSYNK_ENDPOINTS,
    SUNSYNK_TIMEOUT,
    SUNSYNK_RETRIES,
    SUNSYNK_CLIENT_ID,
    SUNSYNK_AUTH_ERROR_MARKERS,
    SUNSYNK_DEBUG_MAX_CHARS,
    SUNSYNK_DEBUG_REDACT_KEYS,
    SUNSYNK_PAGE_SIZE,
    SUNSYNK_MAX_DISCOVERY_PAGES,
    SUNSYNK_TELEMETRY,
    SUNSYNK_ENERGY,
    SUNSYNK_TELEMETRY_NEGATE,
    SUNSYNK_GRID_POWER_CT_FIELD,
    SUNSYNK_GRID_POWER_FALLBACK_FIELD,
    SUNSYNK_CAPACITY_AH_FIELD,
    SUNSYNK_CHARGE_VOLT_FIELD,
    SUNSYNK_CHARGE_CURRENT_FIELDS,
    SUNSYNK_EXPORT_LIMIT_FIELD,
    SUNSYNK_IMPORT_LIMIT_FIELD,
    SUNSYNK_RATED_POWER_FIELD,
    SUNSYNK_BATTERY_LOW_CAP_FIELD,
    LIFEPO4_CELL_COUNTS,
    LIFEPO4_CHARGE_VOLTS_MIN,
    LIFEPO4_CHARGE_VOLTS_MAX,
    LIFEPO4_CHARGE_VOLTS_TYPICAL,
    LIFEPO4_NOMINAL_VOLTS_PER_CELL,
    SUNSYNK_WORKMODE,
    SUNSYNK_WORKMODE_FIELD,
    SUNSYNK_TOU_TEST_SETTLE,
    SUNSYNK_SOLAR_SELL_FIELD,
    SUNSYNK_TOU_ENABLE_FIELD,
    SUNSYNK_SERIAL_FIELD,
    SUNSYNK_SYSTEM_MODE_FIELDS,
    SUNSYNK_DERIVED_SLOT_FIELDS,
    SUNSYNK_DAY_FIELDS,
    TOU_FIELD,
    TOU_SLOT_COUNT,
    FREEZE_EXPORT_SOC,
    SUNSYNK_SETTLE_POLLS,
    SUNSYNK_TTL_STATIC,
    SUNSYNK_TTL_CONFIG,
    SUNSYNK_TTL_LIVE,
    SUNSYNK_STORAGE_MODULE,
    SUNSYNK_CACHE_STATIC,
    SUNSYNK_CACHE_CONFIG,
    SUNSYNK_CACHE_RATINGS,
    SUNSYNK_CACHE_CONTROL,
    SUNSYNK_CACHE_APPLIED_PAYLOAD,
    SUNSYNK_CACHE_BATTERY_ENERGY,
    SUNSYNK_CACHE_GRID_ENERGY,
    SUNSYNK_EQUIP_MODE_FIELD,
    SUNSYNK_PARALLEL_FIELD,
    SUNSYNK_BMS_CURRENT_FIELD,
    SUNSYNK_BMS_VOLT_FIELD,
    SUNSYNK_BMS_LINK_FIELDS,
    SUNSYNK_PARALLEL_SUMMED_POWER,
    SUNSYNK_PARALLEL_SUMMED_ENERGY,
    SUNSYNK_PARALLEL_BATTERY_ENERGY,
    SUNSYNK_BATTERY_INTEGRATE_MAX_GAP,
    SUNSYNK_GRID_CT_MISSING_POLLS,
    SUNSYNK_SLAVE_STARTUP_RETRIES,
    SUNSYNK_UNIT_CHARGE_CURRENT_FIELD,
    SUNSYNK_BMS_LIMIT_MAX_AGE_DAYS,
    SUNSYNK_RESTORE_MAX_CONTROL,
    SUNSYNK_RESTORE_MAX_CONTROL_ACTIVE,
    encode_setting,
    rsa_encrypt_pkcs1v15,
)

# The seven INVERTER_DEF behaviour keys (coordinator.CAPABILITY_KEYS) every SunsynkCloud inverter has,
# matching the SunsynkCloud row in config.py. A literal, never read back from INVERTER_DEF: the discovery
# completeness test rebuilds the row from the record, and a record copied from the row would prove nothing.
SUNSYNK_CAPABILITIES = {
    "support_charge_freeze": True,
    "support_discharge_freeze": True,
    # Freeze Export selects Selling First, which runs PV -> load -> grid ahead of the battery
    "support_feedin_first": True,
    "can_span_midnight": False,
    "charge_discharge_with_rate": False,
    "charge_control_immediate": False,
    "target_soc_used_for_discharge": True,
}


# Settings whose apps.yaml value wins over the inverter's, as the previous automatic configuration bound them with
# set_arg_auto(overwrite=False). soc_max_fallback was bound that way too, but is reported tuning (bindings.WRITTEN_TUNING),
# whose user value the coordinator keeps already.
SUNSYNK_KEEP_USER_SETTINGS = ("battery_size_power",)
# inverter_type values of a slot written by hand for a Sunsynk inverter (compared ignoring case): the HA template's SK, or SunsynkCloud
SUNSYNK_INVERTER_TYPES = ("SK", "SunsynkCloud")


class SunsynkAPI(ComponentBase, OAuthMixin, TouScheduleMixin):
    """Sunsynk Connect cloud API component."""

    automatic_config_done = False  # Opted in to the discovery coordinator, so run() does not ask again
    automatic_unavailable_warned = False  # Warned that there is no coordinator to configure the inverters
    automatic_no_inverter_warned = False  # Warned that there is no inverter Predbat can drive
    automatic_options_sent = None  # The allow_automatic_config() options last sent, so a change is sent again
    automatic_check_logged = frozenset()  # The checker's lines already logged, replaced (never mutated) as lines are added

    # Trace every API request/response while the Sunsynk integration beds in. Nobody on
    # the project has a Sunsynk account, so a tester's log is the only evidence available
    # for the inferred wire format; flip to False once the format is confirmed.
    api_debug = True

    # How many slots the TOU programme holds, read by TouScheduleMixin.build_tou_slots.
    TOU_SLOTS = TOU_SLOT_COUNT

    def initialize(
        self,
        username="",
        password="",
        key="",
        region="sunsynk",
        auth_method="password",
        token_expires_at=None,
        token_hash="",
        inverter_sn=None,
        automatic=False,
        automatic_ignore_pv=False,
        control_enable=True,
        battery_nominal_voltage=None,
        **kwargs,
    ):
        """Initialise the Sunsynk component from its resolved config args.

        ComponentBase.__init__ calls initialize(**kwargs); the Components registry has
        already resolved each arg from its sunsynk_* config key and passes it BY ARG NAME
        (e.g. region <- sunsynk_region), exactly like fox/deye/enphase. Consume the kwargs
        directly — do NOT re-derive with get_arg("region"): that bare name is not in
        apps.yaml (the key is sunsynk_region), so it would always return the default.
        """
        self.log("Info: SunsynkAPI initialising")
        self.username = username
        self.password = password
        self.region = region or "sunsynk"
        self.auth_method = auth_method or "password"
        self.automatic = automatic
        self.automatic_ignore_pv = automatic_ignore_pv
        self.control_enable = control_enable
        self.inverter_sn_filter = inverter_sn if isinstance(inverter_sn, list) else ([inverter_sn] if inverter_sn else [])
        self.battery_nominal_voltage = float(battery_nominal_voltage) if battery_nominal_voltage else 0.0
        self.device_list = []
        # {sn: {"equip_mode", "plant"}} from the inverter list, for every serial on the account
        self.device_roles = {}
        self.device_detail = {}
        self.device_values = {}
        self.device_settings = {}
        self.device_energy = {}
        # {sn: "ct" | "pac"} - which field sourced that unit's grid_power this poll
        self.grid_power_source = {}
        # {sn: W} - this poll's CT reading (limiterTotalPower), positive on export, whether or not grid_power used it
        self.grid_power_ct = {}
        self.device_rated_power = {}
        # {sn: {"amps", "seen"}} - the highest BMS charge limit seen; the live one tapers as the bank fills
        self.bms_charge_limit_max = {}
        self.local_schedule = {}
        self.applied_payload = {}
        self.settle_count = {}
        # {master sn: {"date", "charge", "discharge", "time", "power"}} - a parallel group's battery energy today
        self.battery_energy = {}
        # {driven sn: {"date", "export", "import", "time", "power"}} - the site's grid energy today, integrated from the CT (GH#6542)
        self.grid_energy = {}
        # {driven sn: polls in a row} - polls since a started CT integrator last got a CT reading
        self.grid_ct_missing = {}
        # Parallel-group conditions already warned about, so each is logged once
        self._parallel_warned = set()
        # First-cycle attempts so far that waited for a parallel slave's battery reading
        self._slave_startup_waits = 0
        # Serials Predbat has actually been asked to drive, i.e. ones whose write button
        # has been pressed at least once. run() only re-applies a schedule for these, so a
        # startup cycle can never clobber an inverter before there is a plan to apply.
        self.control_active = set()
        # Serials whose write button has been pressed since their schedule was last applied; the next tick writes them
        self.write_pending = set()
        self._tier_refreshed = {}
        self._cache_restored = False
        self._soc_floor_warned = set()
        # chargeVolt values nominal_pack_voltage() has already warned fit no LiFePO4 stack
        self._stack_size_warned = set()
        # {sn: last battery Ah rating seen} - build_discovery() keeps it through a poll that omits it
        self._discovery_battery_ratings = {}
        # {sn: sensor-backed settings once reported} - build_discovery() keeps their bindings likewise
        self._discovery_sensors = {}
        # The most recent body-level API failure message (the `msg` field only - see
        # _request - never a credential), and whether the last discovery attempt actually
        # reached the API. Both exist so the standalone CLI (test_sunsynk_api) can name
        # precisely which stage failed instead of dumping all possibilities and pointing at
        # the Warn: trace.
        self.last_api_error = ""
        self.discovery_ok = None
        if self.region not in SUNSYNK_REGIONS:
            self.log(f"Warn: Sunsynk unknown region '{self.region}', falling back to sunsynk")
            self.region = "sunsynk"
        if self.auth_method == "password_legacy":
            self.log("Warn: Sunsynk auth_method 'password_legacy' sends your password in plaintext over TLS. It exists for regions still on the pre-2025 login; prefer 'password' where it works.")
        if not self.control_enable:
            self.log("Info: Sunsynk control is disabled (sunsynk_control_enable is false); monitoring only. The write format has not been confirmed against live hardware.")
        # Pass auth_method STRAIGHT THROUGH, exactly as deye.py does. _init_oauth owns
        # self.auth_method (`self.auth_method = auth_method or "api_key"`, oauth_mixin.py),
        # so collapsing the three modes to two here would rewrite "password_legacy" to
        # "password" and make the plaintext login silently unreachable — fetch_token would
        # take the RSA branch for a user who deliberately asked for the legacy one.
        # _init_oauth leaves access_token None for every non-oauth value, which is right
        # for both self-hosted modes: they obtain their token in fetch_token.
        self._init_oauth(auth_method=self.auth_method, key=key, token_expires_at=token_expires_at, provider_name="sunsynk")
        # _init_oauth resets token_hash to "" (see oauth_mixin.py), so a configured value
        # must be applied AFTER it, exactly as fox.py and deye.py do — otherwise the
        # Predbat.com SaaS refresh dedup keyed on it breaks.
        self.token_hash = token_hash

    @property
    def base_url(self):
        """Return the API host for the configured region."""
        return SUNSYNK_REGIONS.get(self.region, SUNSYNK_REGIONS["sunsynk"])["host"]

    @property
    def source(self):
        """Return the 'source' token this region's login signs with."""
        return SUNSYNK_REGIONS.get(self.region, SUNSYNK_REGIONS["sunsynk"])["source"]

    def _auth_headers(self):
        """Return the bearer headers used for every authenticated call."""
        return {"Accept": "application/json", "Content-Type": "application/json", "Authorization": f"Bearer {self.access_token}"}

    @staticmethod
    def redact(payload):
        """Return payload with credential-bearing keys replaced, for safe logging.

        Recursive over dicts AND lists, exactly as deye.py's redact is. A top-level-only
        rewrite is not enough: _request traces the whole {code, msg, success, data}
        envelope, and the login response nests access_token/refresh_token one level down
        inside `data`, so a Sunsynk bearer token — full control of the user's inverter —
        was written to the log verbatim. api_debug defaults to True precisely so testers
        paste raw traffic into GitHub issues, and docs/components-inverters.md promises that traffic
        comes "with credentials redacted".
        """
        if isinstance(payload, dict):
            return {key: ("<redacted>" if key in SUNSYNK_DEBUG_REDACT_KEYS else SunsynkAPI.redact(value)) for key, value in payload.items()}
        if isinstance(payload, list):
            return [SunsynkAPI.redact(value) for value in payload]
        return payload

    def debug_api(self, direction, what, payload=None):
        """Trace one API request or response when api_debug is on, with secrets redacted."""
        if not self.api_debug:
            return
        if payload is None:
            self.log(f"Debug: Sunsynk {direction} {what}")
            return
        text = json.dumps(self.redact(payload), default=str)
        if len(text) > SUNSYNK_DEBUG_MAX_CHARS:
            text = text[:SUNSYNK_DEBUG_MAX_CHARS] + f"... (truncated, {len(text)} chars)"
        self.log(f"Debug: Sunsynk {direction} {what} {text}")

    @staticmethod
    def is_auth_error_body(data):
        """Return True if a 200-with-failure body means the token needs refreshing.

        Sunsynk does not answer an expired token with HTTP 401 — it returns HTTP 200
        carrying {"success": false, "msg": "..."}. Status-code-only handling therefore
        never triggers a refresh and the component stays broken until a restart.
        """
        if not isinstance(data, dict) or data.get("success"):
            return False
        message = str(data.get("msg", "")).lower()
        return any(marker in message for marker in SUNSYNK_AUTH_ERROR_MARKERS)

    @staticmethod
    def _nonce():
        """Return the millisecond nonce Sunsynk's login signs over."""
        return int(time.time() * 1000)

    def _sign(self, nonce, suffix):
        """Return the md5 signature Sunsynk's login expects for a nonce and suffix."""
        return hashlib.md5(f"nonce={nonce}&source={self.source}{suffix}".encode("utf-8")).hexdigest()

    async def fetch_public_key(self):
        """Fetch the RSA public key the password is encrypted with. Returns "" on failure."""
        nonce = self._nonce()
        params = {"source": self.source, "nonce": str(nonce), "sign": self._sign(nonce, "POWER_VIEW")}
        data = await self._request("GET", "public_key", params=params)
        # This endpoint returns the key as a bare string in `data`, not a dict.
        return data if isinstance(data, str) else ""

    async def fetch_token(self):
        """Log in by the configured method and store the access token. Returns True on success.

        The RSA path NEVER falls back to the plaintext one. Auto-downgrade would convert
        any externally-triggerable failure of the public-key step into a plaintext
        credential transmission, and against a TLS-intercepting middlebox the RSA layer is
        the only thing protecting the password. A failure logs a diagnostic pointing at
        sunsynk_auth_method: password_legacy so the user can choose it deliberately.
        """
        if self.auth_method == "oauth":
            # OAuthMixin already holds the injected token; nothing to log in with.
            return bool(self.access_token)

        if self.auth_method == "password_legacy":
            body = {"areaCode": "sunsynk", "client_id": SUNSYNK_CLIENT_ID, "grant_type": "password", "password": self.password, "source": self.source, "username": self.username}
            data = await self._request("POST", "token_legacy", body=body)
        else:
            public_key = await self.fetch_public_key()
            if not public_key:
                self.log("Warn: Sunsynk could not fetch the login public key, so the RSA login cannot proceed. It is NOT retried in plaintext. If your region still serves the older login, set sunsynk_auth_method: password_legacy in apps.yaml.")
                return False
            try:
                encrypted = rsa_encrypt_pkcs1v15(public_key, self.password)
            except ValueError as error:
                self.log(f"Warn: Sunsynk could not encrypt the password for login: {error}")
                return False
            nonce = self._nonce()
            body = {
                "client_id": SUNSYNK_CLIENT_ID,
                "grant_type": "password",
                "password": encrypted,
                "source": self.source,
                "username": self.username,
                "nonce": nonce,
                "sign": self._sign(nonce, public_key[:10]),
            }
            data = await self._request("POST", "token", body=body)

        token = (data or {}).get("access_token")
        if not token:
            self.log("Warn: Sunsynk login did not return an access token; check the username and password")
            return False
        self.access_token = token
        self.refresh_token = data.get("refresh_token", "")
        expires_in = data.get("expires_in")
        if expires_in:
            self.token_expires_at = time.time() + float(expires_in)
        self.log("Info: Sunsynk login succeeded")
        return True

    async def reauthenticate(self, context):
        """Obtain a fresh access token after an auth failure. Returns True if a retry is worth it.

        The oauth path MUST go through handle_oauth_401(): in that mode the token is
        injected by Predbat.com and fetch_token() has nothing to log in with, so it merely
        reports that a token is still held — the retry would then go out carrying exactly
        the same dead bearer and the component would stay broken until the process
        restarted. Same shape as deye.py's reauthenticate(), and the same reactive refresh
        every other OAuthMixin component performs (fox, solis, teslemetry, kraken).
        """
        if await self.handle_oauth_401():
            return True
        if self.auth_method == "oauth":
            self.log(f"Warn: Sunsynk OAuth re-authentication failed on {context}")
            return False
        return await self.fetch_token()

    async def _request(self, method, endpoint_key, sn=None, params=None, body=None):
        """Perform one API call, returning the response's `data` payload, or None on failure.

        Retries transport errors and non-200 responses with backoff, and treats a
        body-level auth failure as a token refresh followed by exactly one retry. That
        retry is earned by the refresh and is independent of the transport-attempt
        budget: even if the auth failure arrives on the LAST transport attempt, the
        retry after a successful refresh still happens rather than being discarded.

        Failure is None, NOT {} — a successful call can legitimately carry no data (the
        settings write is one), so {} would be ambiguous between "worked, nothing to
        return" and "failed", and a write failure would be silently read as success.
        Read callers go through _get, which coerces None to {} because they all want a
        dict; the write path uses the None directly to detect failure. Never raises, so
        every caller fails closed.

        A body-level failure (HTTP 200 with `success: false`) also stamps self.last_api_error
        with the response's own `msg`, so a caller such as the standalone CLI can report the
        API's own reason rather than pointing the user at the Warn: trace.
        """
        path = SUNSYNK_ENDPOINTS[endpoint_key]
        if sn:
            path = path.format(sn=sn)
        url = f"{self.base_url}{path}"
        timeout = aiohttp.ClientTimeout(total=SUNSYNK_TIMEOUT)
        # Login endpoints are unauthenticated; everything else carries the bearer token.
        anonymous = endpoint_key in ("public_key", "token", "token_legacy")
        headers = {"Accept": "application/json", "Content-Type": "application/json"} if anonymous else self._auth_headers()
        refreshed = False
        attempt = 0

        # A `while attempt < SUNSYNK_RETRIES` loop, not `for attempt in range(...)`: `attempt`
        # counts only transport-level failures (non-200 / exception) below. The auth-refresh
        # branch further down deliberately does NOT touch it, so a refresh earns its retry
        # even when it lands on what would have been the final transport attempt. `refreshed`
        # still caps this to at most one extra pass, so total work stays bounded.
        while attempt < SUNSYNK_RETRIES:
            self.debug_api(method, url, body if body is not None else params)
            try:
                async with self.http_session(timeout=timeout) as session:
                    async with session.request(method, url, headers=headers, params=params, json=body) as response:
                        if response.status != 200:
                            self.log(f"Warn: Sunsynk {method} {path} returned HTTP {response.status}")
                            attempt += 1
                            await asyncio.sleep(2 ** (attempt - 1))
                            continue
                        payload = await response.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
                self.log(f"Warn: Sunsynk {method} {path} failed: {error}")
                attempt += 1
                await asyncio.sleep(2 ** (attempt - 1))
                continue

            self.debug_api("<-", url, payload if isinstance(payload, dict) else {"data": payload})
            if self.is_auth_error_body(payload) and not anonymous and not refreshed:
                refreshed = True
                self.log(f"Info: Sunsynk {path} reported an auth failure, refreshing the token")
                if await self.reauthenticate(path):
                    headers = self._auth_headers()
                    continue
                return None
            if not isinstance(payload, dict) or not payload.get("success"):
                message = payload.get("msg") if isinstance(payload, dict) else payload
                # Captured here, not just logged: this is the ONLY place a body-level
                # failure is known, so it is the only place that can hand the standalone
                # CLI something better than "check the Warn: lines above". Always the
                # response's own `msg`, never anything from the request we just sent, so a
                # credential can never end up in it.
                self.last_api_error = str(message) if message is not None else ""
                self.log(f"Warn: Sunsynk {method} {path} was unsuccessful: {message}")
                return None
            data = payload.get("data")
            return data if data is not None else {}

        return None

    async def _get(self, endpoint_key, sn=None, params=None):
        """GET one endpoint, returning its `data` payload, or {} on failure.

        Read callers all want a dict and treat an empty one as "nothing usable", so the
        None that _request reports on failure is coerced here.
        """
        result = await self._request("GET", endpoint_key, sn=sn, params=params)
        return result if result is not None else {}

    async def _post(self, endpoint_key, sn=None, body=None):
        """POST one endpoint, returning its `data` payload, or None on failure.

        None is passed straight through, unlike _get: the settings write succeeds with no
        data payload, so only None can distinguish a failed write from a successful one.
        """
        return await self._request("POST", endpoint_key, sn=sn, body=body)

    @staticmethod
    def _as_float(value, default=0.0):
        """Coerce an API value to float, tolerating strings and nulls."""
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    async def get_device_list(self):
        """Discover every inverter on the account, honouring the serial filter.

        Stops on the first of three signals: an empty page, a page that contributes no
        serial not already seen, or the running unique-serial count reaching the
        server-reported `total`. The middle signal is the important one - it is what
        actually bounds the loop, because neither of the other two can be trusted alone:
        the endpoint's real pagination behaviour is unverified (no test account exists
        yet - see the VERIFY@SPIKE notes in sunsynk_const.py), a page can be non-empty
        yet carry no `sn` on any entry, and `total` is entirely server-controlled with
        no sanity check possible on this side. Without the no-new-serials check, either
        of those alone can spin the loop forever against a malformed or hostile response
        (confirmed empirically: an all-missing-`sn` page and a `total` in the millions
        both hung or made millions of calls under the previous, `total`-only version of
        this method).

        Serials are deduplicated - overlapping pages must not inflate device_list, which
        would otherwise fan out to duplicated per-cycle polling - but the returned order
        is first-seen order, not sorted, because a later task's automatic_config builds
        per-inverter arg lists positionally from this list.

        Bounded by SUNSYNK_MAX_DISCOVERY_PAGES regardless of any of the above, purely as
        defence in depth against a `total` that is corrupt or never satisfied even though
        every page keeps contributing genuinely new serials. Hitting that cap is logged
        so a real account with more inverters than the cap allows is diagnosable rather
        than silently truncated.

        Also sets self.discovery_ok, so refresh_static() and the standalone CLI can tell
        "the account genuinely has no inverters" apart from "the discovery call itself
        failed". _get() coerces both a transport/API failure and a body with no `infos` at
        all down to a dict, but only a real failure ever coerces all the way to the empty
        dict {} (_get's own failure sentinel) - a successful call against an empty account
        still returns a non-empty dict carrying `total`/`infos`, just with `infos` empty.
        That distinction has to be made at THIS call site, before the two are folded
        together by the `infos` check below - once infos is [] either way, nothing
        downstream can tell them apart any more.
        """
        serials = []
        seen = set()
        roles = {}
        self.discovery_ok = False
        for page in range(1, SUNSYNK_MAX_DISCOVERY_PAGES + 1):
            params = {"page": str(page), "limit": str(SUNSYNK_PAGE_SIZE), "type": "-2", "status": "-1"}
            data = await self._get("inverter_list", params=params)
            if not data:
                # {} only ever means the call itself failed (see above) - discovery_ok
                # stays False so this is never mistaken for "the account has none".
                break
            self.discovery_ok = True
            infos = data.get("infos") or []
            if not infos:
                break
            new_serials = 0
            for info in infos:
                serial = info.get("sn")
                if not serial:
                    continue
                serial = str(serial)
                if serial not in seen:
                    seen.add(serial)
                    serials.append(serial)
                    new_serials += 1
                    plant = info.get("plant") if isinstance(info.get("plant"), dict) else {}
                    roles[serial] = {"equip_mode": str(info.get(SUNSYNK_EQUIP_MODE_FIELD) or ""), "plant": str(plant.get("id") or "")}
            if new_serials == 0:
                # A page that adds nothing new can never close the gap to `total`, however
                # large that gap is reported to be - continuing would spin indefinitely.
                break
            total = int(self._as_float(data.get("total"), len(serials)))
            if len(serials) >= total:
                break
        else:
            self.log(f"Warn: Sunsynk device discovery stopped after the {SUNSYNK_MAX_DISCOVERY_PAGES}-page safety cap with {len(serials)} serial(s) found; the account may hold more inverters than were discovered")
        if self.discovery_ok:
            # A failed discovery keeps the roles already known, as refresh_static keeps the list.
            self.device_roles = roles
        if self.inverter_sn_filter:
            wanted = {str(sn).lower() for sn in self.inverter_sn_filter}
            # A configured master brings its plant's slaves with it: they carry half the site's
            # grid and PV flows, and the user configured the inverter they see, not the group.
            wanted_plants = {roles[sn]["plant"] for sn in serials if sn.lower() in wanted and self._role_letter(roles[sn]["equip_mode"]) == "M"}
            if not any(self._role_letter(role["equip_mode"]) for role in roles.values()):
                # Roles only reach discovery through the list; without them a slave cannot be told apart here.
                named_plants = {roles[sn]["plant"] for sn in serials if sn.lower() in wanted and roles[sn]["plant"]}
                left_out = [sn for sn in serials if sn.lower() not in wanted and roles[sn]["plant"] in named_plants]
                if left_out:
                    self._warn_parallel_once(
                        ("no_roles", tuple(left_out)),
                        f"Warn: Sunsynk inverter list carries no parallel roles, so {', '.join(left_out)} in the same plant as sunsynk_inverter_sn is not polled; if it is a parallel slave, add its serial to sunsynk_inverter_sn too",
                    )
            serials = [sn for sn in serials if sn.lower() in wanted or (self._role_letter(roles[sn]["equip_mode"]) == "S" and roles[sn]["plant"] in wanted_plants)]
        self.device_list = serials
        return serials

    async def fetch_device_detail(self, sn):
        """Fetch static inverter detail, capturing the rated power for inverter_limit."""
        data = await self._get("inverter_detail", sn=sn)
        if not data:
            return {}
        self.device_detail[sn] = data
        rated = self._as_float(data.get(SUNSYNK_RATED_POWER_FIELD))
        # Only overwrite a known rating — a payload that omits it must not clear it.
        if rated > 0:
            self.device_rated_power[sn] = rated
        return data

    async def fetch_device_data(self, sn):
        """Poll the four realtime endpoints and flatten them onto Predbat's sensor leaves."""
        responses = {}
        for endpoint in ("battery", "grid", "load", "input"):
            params = {"sn": sn, "lan": "en"} if endpoint == "battery" else {"sn": sn}
            responses[endpoint] = await self._get(endpoint, sn=sn, params=params)

        values = {}
        for leaf, (endpoint, field) in SUNSYNK_TELEMETRY.items():
            payload = responses.get(endpoint) or {}
            if field not in payload or payload[field] is None:
                continue
            value = self._as_float(payload[field])
            if leaf in SUNSYNK_TELEMETRY_NEGATE:
                value = -value
            # Preserve integers as integers so SOC publishes as 62 rather than 62.0.
            values[leaf] = int(value) if float(value).is_integer() and leaf in ("soc",) else value

        # grid_power reads the external CT (limiterTotalPower, GH#6068), not pac: on
        # export pac is the inverter's own grid-port reading and overstates export by
        # the grid-side house load. Fall back to pac when the CT field is missing, or
        # reads 0 while pac is live - a site with no CT/limiter fitted. The telemetry
        # loop above already mapped grid_power from the CT, so only those two cases
        # need fixing here; both fields share the sign convention (negative on export),
        # so the negation applies to whichever one sourced the value.
        grid_payload = responses.get("grid") or {}
        ct_raw = grid_payload.get(SUNSYNK_GRID_POWER_CT_FIELD)
        pac_raw = grid_payload.get(SUNSYNK_GRID_POWER_FALLBACK_FIELD)
        pac = self._as_float(pac_raw) if pac_raw is not None else None
        falls_back_to_pac = pac is not None and (ct_raw is None or (self._as_float(ct_raw) == 0 and pac != 0))
        if falls_back_to_pac:
            values["grid_power"] = -pac
            if ct_raw is not None:
                # A zero CT reading is ambiguous: no CT/limiter fitted, or the net
                # flow is zero at this poll because the grid-side load absorbs the
                # port export. Say so once rather than silently reintroducing the
                # over-read for that poll.
                self._warn_parallel_once(
                    ("grid_ct_zero_fallback", sn),
                    f"Warn: Sunsynk {sn} limiterTotalPower reads 0 while pac is live, so grid_power falls back to pac - either no CT/limiter is fitted, or the net flow is zero at this poll",
                )

        # Which field sourced grid_power decides how a parallel group combines it
        # (see _group_grid_power): a CT reading already is the site flow, while a
        # pac reading is only that unit's share.
        if "grid_power" in values:
            self.grid_power_source[sn] = "pac" if falls_back_to_pac else "ct"
        else:
            self.grid_power_source.pop(sn, None)
        # The daily export total is integrated from the CT itself (GH#6542), including a poll
        # where grid_power fell back to pac: once a CT is known to be fitted, its 0 is the meter's figure.
        if ct_raw is not None:
            self.grid_power_ct[sn] = -self._as_float(ct_raw)
        else:
            self.grid_power_ct.pop(sn, None)

        # Ratings inputs are kept raw on device_values so the derivations below can read them.
        battery = responses.get("battery") or {}
        for field in (SUNSYNK_CAPACITY_AH_FIELD, SUNSYNK_CHARGE_VOLT_FIELD, SUNSYNK_BMS_CURRENT_FIELD) + SUNSYNK_CHARGE_CURRENT_FIELDS + SUNSYNK_BMS_LINK_FIELDS:
            if field in battery and battery[field] is not None:
                values[field] = self._as_float(battery[field])
        self.device_values[sn] = values

        energy = {}
        for leaf, (endpoint, field) in SUNSYNK_ENERGY.items():
            payload = responses.get(endpoint) or {}
            # Absent counters stay absent: an arg pointing at a sensor that is never
            # published is worse than an absent arg, which the user can fill in themselves.
            if field in payload and payload[field] is not None:
                energy[leaf] = self._as_float(payload[field])
        self.device_energy[sn] = energy
        return values

    async def fetch_settings(self, sn):
        """Read the whole settings object: config, plus the baseline the write group is built from.

        The read returns everything (350 keys on a real inverter); only the System Mode subset
        of it is ever posted back. See SUNSYNK_SYSTEM_MODE_FIELDS.
        """
        data = await self._get("settings_read", sn=sn)
        if data:
            self.device_settings[sn] = data
        return data

    @staticmethod
    def _role_letter(equip_mode):
        """Return "M" or "S" for an inverter-list equipMode such as "M1"/"S2", else ""."""
        letter = str(equip_mode or "").strip().upper()[:1]
        return letter if letter in ("M", "S") else ""

    def _unit_role(self, sn):
        """Return a unit's parallel role, "M", "S" or "" - from the inverter list, else the settings read."""
        role = self._role_letter(self.device_roles.get(sn, {}).get("equip_mode"))
        if role:
            return role
        settings = self.device_settings.get(sn, {})
        if str(settings.get(SUNSYNK_PARALLEL_FIELD, "")) == "1":
            return {"1": "M", "0": "S"}.get(str(settings.get(SUNSYNK_EQUIP_MODE_FIELD, "")), "")
        return ""

    def _has_bms_link(self, sn):
        """Return True when the unit reports its own battery-management link (a non-zero bmsVolt or bmsSoc)."""
        values = self.device_values.get(sn, {})
        return any(self._as_float(values.get(field)) > 0 for field in SUNSYNK_BMS_LINK_FIELDS)

    def battery_power_bms(self, sn):
        """Return the battery power the BMS itself measures, -bmsCurrent x bmsVolt in W, or None without a BMS link.

        This is what find_battery_size() integrates (bound as battery_size_power), not battery_power.
        The battery endpoint's "power" is the inverter's own current x voltage, and that current
        reads 7.3% above bmsCurrent on two real installs, part of why the estimate from "power" ran 11% high.
        The BMS counts SoC with its own current, so integrating that against SoC gives the size the
        SoC percentages are actually a share of. It is not used as battery_power because bmsCurrent
        is whole amps - fine for the sustained charges the estimator looks at, coarse at idle.
        Negated like the parallel group's battery power: bmsCurrent is positive while charging.
        """
        values = self.device_values.get(sn, {})
        current = values.get(SUNSYNK_BMS_CURRENT_FIELD)
        volts = self._as_float(values.get(SUNSYNK_BMS_VOLT_FIELD))
        if not self._has_bms_link(sn) or current is None or volts <= 0:
            return None
        return round(-self._as_float(current) * volts)

    def _warn_parallel_once(self, key, message):
        """Log a parallel-group warning the first time its condition is seen."""
        if key not in self._parallel_warned:
            self._parallel_warned.add(key)
            self.log(message)

    def parallel_groups(self):
        """Return {master sn: [slave sns]} for the parallel groups among the polled units.

        A slave is paired with the master of its plant. When a plant has more than one master
        (two standalone inverters, or a standalone beside a group), the one whose settings read
        says parallel is chosen; if that still leaves more than one, the slave cannot be placed
        and is left unpaired. A slave with its own BMS link has its own battery, so it is not
        this topology and stays a separate inverter.
        """
        masters = {}
        slaves = {}
        for sn in self.device_list:
            plant = self.device_roles.get(sn, {}).get("plant", "")
            role = self._unit_role(sn)
            if role == "M":
                masters.setdefault(plant, []).append(sn)
            elif role == "S" and not self._has_bms_link(sn):
                slaves.setdefault(plant, []).append(sn)
        groups = {}
        for plant, members in slaves.items():
            candidates = masters.get(plant, [])
            if len(candidates) > 1:
                candidates = [sn for sn in candidates if str(self.device_settings.get(sn, {}).get(SUNSYNK_PARALLEL_FIELD, "")) == "1"]
            if len(candidates) == 1:
                groups.setdefault(candidates[0], []).extend(members)
        return groups

    @property
    def inverter_list(self):
        """The serials Predbat drives as inverters: standalone units and group masters, never a slave.

        A slave that cannot be paired is left out too, with a warning: its battery readings are
        not its own, and writing to it would fight the master that sets it. With a serial filter,
        a unit the filter does not name is never driven: it is only polled because a named
        master pulled in its plant's slaves, and one with its own battery is not in the group.
        """
        paired = {sn for members in self.parallel_groups().values() for sn in members}
        wanted = {str(sn).lower() for sn in self.inverter_sn_filter}
        driven = []
        for sn in self.device_list:
            if sn in paired:
                continue
            if self._unit_role(sn) == "S" and not self._has_bms_link(sn):
                self._warn_parallel_once(("unpaired", sn), f"Warn: Sunsynk parallel slave {sn} could not be paired with its master, so its grid and PV flows are not counted; configure the master's serial too")
                continue
            if wanted and sn.lower() not in wanted:
                self._warn_parallel_once(("unnamed", sn), f"Sunsynk: parallel slave {sn} has its own battery and is not in sunsynk_inverter_sn, so it is monitored but not controlled")
                continue
            driven.append(sn)
        return driven

    def _group_members(self, sn):
        """Return every serial in sn's parallel group, master first - just [sn] for a standalone unit."""
        return [sn] + self.parallel_groups().get(sn, [])

    def _sum_members(self, members, source, leaf):
        """Sum one leaf across members, or return None when any member did not report it."""
        readings = [source.get(member, {}).get(leaf) for member in members]
        if any(reading is None for reading in readings):
            return None
        return round(sum(readings), 3)

    def _group_grid_power(self, members):
        """Return a parallel group's grid_power, or None when it must be withheld.

        A CT-sourced reading (limiterTotalPower) already is the whole site's flow,
        so the first unit reporting one - the master, members being master-first -
        supplies it and it is never summed. A pac reading is only that unit's own
        share, so when every reporting member fell back to pac the shares are
        summed, like PV and load; a share one member did not report withholds the
        total rather than publishing the master's share. A unit whose source was
        never recorded (values set without a poll, as in tests) reads as CT, the
        primary mapping.
        """
        ct_members = [member for member in members if "grid_power" in self.device_values.get(member, {}) and self.grid_power_source.get(member, "ct") == "ct"]
        if ct_members:
            return self.device_values[ct_members[0]]["grid_power"]
        return self._sum_members(members, self.device_values, "grid_power")

    def group_values(self, sn):
        """Return the telemetry Predbat sees for inverter sn - for a group master, the whole group's.

        SoC, voltage and temperature are the master's (the slave mirrors them); PV and load
        are summed, a value one unit did not report being withheld rather than published as
        the master's share. Grid is the master's site-wide CT reading when it came from
        the CT (GH#6068), never summed; when every member fell back to pac the per-unit
        shares are summed instead (see _group_grid_power). Battery power is the
        whole bank from the master's BMS, -bmsCurrent x voltage: the master's own power is
        only its share, and the slave's is garbage.
        """
        values = self.device_values.get(sn, {})
        members = self._group_members(sn)
        if len(members) == 1:
            return values
        group = {leaf: value for leaf, value in values.items() if leaf in SUNSYNK_TELEMETRY and leaf not in SUNSYNK_PARALLEL_SUMMED_POWER}
        for leaf in SUNSYNK_PARALLEL_SUMMED_POWER:
            total = self._sum_members(members, self.device_values, leaf)
            if total is not None:
                group[leaf] = total
        grid_power = self._group_grid_power(members)
        if grid_power is not None:
            group["grid_power"] = grid_power
        else:
            group.pop("grid_power", None)
        volts = self._as_float(values.get("battery_voltage"))
        if self._has_bms_link(sn) and values.get(SUNSYNK_BMS_CURRENT_FIELD) is not None and volts > 0:
            group["battery_power"] = round(-self._as_float(values.get(SUNSYNK_BMS_CURRENT_FIELD)) * volts)
        else:
            self._warn_parallel_once(("no_bms", sn), f"Warn: Sunsynk parallel master {sn} reports no bmsCurrent, so battery power is the master's share only")
        return group

    def group_energy(self, sn):
        """Return the daily energy counters Predbat sees for inverter sn - for a group master, the whole group's.

        PV, import, export and load are summed across members. The battery's come from integrating
        the group's battery power (see _integrate_group_battery): every unit's own counters follow
        that unit's share, and the slave's are garbage. On a site with a CT, export comes from
        integrating the CT (see _integrate_grid_ct), for a standalone inverter too: etodayTo is the
        inverter port's count, which includes house load wired on the grid side (GH#6542).
        """
        members = self._group_members(sn)
        if len(members) == 1:
            group = dict(self.device_energy.get(sn, {}))
        else:
            group = {}
            for leaf in SUNSYNK_PARALLEL_SUMMED_ENERGY:
                total = self._sum_members(members, self.device_energy, leaf)
                if total is not None:
                    group[leaf] = total
            state = self.battery_energy.get(sn, {})
            for leaf, key in SUNSYNK_PARALLEL_BATTERY_ENERGY.items():
                group[leaf] = self._integrated_today(state, key)
        if sn in self.grid_energy:
            group["export_today"] = self._integrated_today(self.grid_energy[sn], "export")
        return group

    def _integrated_today(self, state, key):
        """Return an integrator's total for key, or 0.0 when its day is not today (local)."""
        return round(state.get(key, 0.0), 3) if state.get("date") == self.now_utc_exact.date().isoformat() else 0.0

    def _integrate_power(self, totals, sn, power, now, positive_key, negative_key):
        """Add the energy since the last reading to totals[sn]'s two directions for today.

        Trapezoidal, split at a sign change so the two directions are kept apart (positive power
        adds to positive_key). A gap longer than SUNSYNK_BATTERY_INTEGRATE_MAX_GAP is skipped
        rather than filled with a stale reading. The day restarts at local midnight, keeping only
        the part of the interval after it.
        """
        state = totals.get(sn)
        today = now.date().isoformat()
        if not state:
            totals[sn] = {"date": today, positive_key: 0.0, negative_key: 0.0, "time": now.isoformat(), "power": power}
            return
        try:
            last_time = datetime.fromisoformat(state["time"])
        except (KeyError, TypeError, ValueError):
            last_time = None
        last_power = self._as_float(state.get("power"))
        hours = (now - last_time).total_seconds() / 3600.0 if last_time else -1
        if state.get("date") != today:
            midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
            state.update({"date": today, positive_key: 0.0, negative_key: 0.0})
            if 0 < hours <= SUNSYNK_BATTERY_INTEGRATE_MAX_GAP / 60.0:
                after = (now - midnight).total_seconds() / 3600.0
                state[positive_key if power > 0 else negative_key] += abs(power) * min(after, hours) / 1000.0
        elif 0 < hours <= SUNSYNK_BATTERY_INTEGRATE_MAX_GAP / 60.0:
            if last_power * power >= 0:
                average = (last_power + power) / 2.0
                state[positive_key if average > 0 else negative_key] += abs(average) * hours / 1000.0
            else:
                crossing = hours * abs(last_power) / (abs(last_power) + abs(power))
                state[positive_key if last_power > 0 else negative_key] += abs(last_power) / 2.0 * crossing / 1000.0
                state[positive_key if power > 0 else negative_key] += abs(power) / 2.0 * (hours - crossing) / 1000.0
        state["time"] = now.isoformat()
        state["power"] = power

    def _integrate_group_battery(self, sn, power, now):
        """Add the battery energy since the last reading to group sn's totals for today (positive power is discharge)."""
        self._integrate_power(self.battery_energy, sn, power, now, "discharge", "charge")

    def _site_ct_power(self, sn, polled):
        """Return this poll's site-wide CT reading for driven inverter sn (positive on export), or None without one.

        The CT measures the whole site, so in a parallel group any member's reading is the site's;
        the first non-zero one is taken, in case a member that cannot see the CT reports 0.
        Only members polled this cycle count, so a failed poll never supplies a stale reading.
        """
        readings = [self.grid_power_ct[member] for member in self._group_members(sn) if member in polled and member in self.grid_power_ct]
        if not readings:
            return None
        return next((reading for reading in readings if reading != 0), 0.0)

    def _integrate_grid_ct(self, sn, polled, now):
        """Integrate the site's CT reading into grid_energy[sn], reporting whether its state changed and needs saving.

        Integration starts at the first non-zero CT reading, the proof that a CT is fitted; a site
        without one reads 0 throughout and keeps publishing etodayTo. Once started, the state is
        persisted, so a restart does not flip the published counter back to etodayTo.
        If the CT field then stops arriving, the total stops advancing (falling back to etodayTo would
        bring back its over-read), so that is logged once per outage, after SUNSYNK_GRID_CT_MISSING_POLLS polls.
        """
        power = self._site_ct_power(sn, polled)
        if power is None and sn in self.grid_energy:
            missing = self.grid_ct_missing.get(sn, 0) + 1
            self.grid_ct_missing[sn] = missing
            if missing == SUNSYNK_GRID_CT_MISSING_POLLS:
                self.log(f"Warn: Sunsynk {sn} has not reported its grid CT (limiterTotalPower) for {missing} polls, so export_today is no longer being counted and will read 0 from midnight until the CT reports again")
            return False
        self.grid_ct_missing.pop(sn, None)
        if power is None or (sn not in self.grid_energy and power == 0):
            return False
        self._integrate_power(self.grid_energy, sn, power, now, "export", "import")
        return True

    def nominal_pack_voltage(self, charge_volts):
        """Infer the pack's nominal voltage from its BMS charge target.

        Sunsynk reports battery capacity in amp-hours, so a voltage is needed to reach kWh.
        A LiFePO4 stack charges to about 3.55V per cell and sits at about 3.2V nominal, so
        the cell count follows from the charge target and the nominal voltage from that.
        Returns 0 when neither an override nor a charge target is available — a wrong
        soc_max is worse than none, because Predbat would plan against a battery that
        does not exist.
        """
        if self.battery_nominal_voltage > 0:
            return self.battery_nominal_voltage
        charge_volts = self._as_float(charge_volts)
        if charge_volts <= 0:
            return 0.0
        # Pick the standard stack size whose implied volts-per-cell falls inside the LiFePO4
        # charge window, breaking ties toward the typical value. Dividing by one assumed
        # figure and rounding is wrong at both ends of that window - 3.55 turns a 24-cell
        # pack charged at 3.65V/cell into 25 cells, and 3.65 turns a 16-cell pack charged at
        # 3.45V/cell into 15 - and either way the error is silent, ~4%, and lands in soc_max.
        candidates = [(abs(charge_volts / cells - LIFEPO4_CHARGE_VOLTS_TYPICAL), cells) for cells in LIFEPO4_CELL_COUNTS if LIFEPO4_CHARGE_VOLTS_MIN <= charge_volts / cells <= LIFEPO4_CHARGE_VOLTS_MAX]
        if not candidates:
            # A charge target that fits no standard stack is not something to guess at: a
            # wrong soc_max makes Predbat plan against a battery that does not exist. Warned
            # once per value - this is reached several times a cycle, and chargeVolt rarely moves.
            if charge_volts not in self._stack_size_warned:
                self._stack_size_warned.add(charge_volts)
                self.log(f"Warn: Sunsynk cannot infer a LiFePO4 stack size from chargeVolt {charge_volts}; set sunsynk_battery_nominal_voltage in apps.yaml to derive capacity")
            return 0.0
        return min(candidates)[1] * LIFEPO4_NOMINAL_VOLTS_PER_CELL

    def battery_capacity(self, sn):
        """Return the usable battery capacity in kWh, or 0 when it cannot be derived."""
        values = self.device_values.get(sn, {})
        amp_hours = self._as_float(values.get(SUNSYNK_CAPACITY_AH_FIELD))
        volts = self.nominal_pack_voltage(values.get(SUNSYNK_CHARGE_VOLT_FIELD))
        if amp_hours <= 0 or volts <= 0:
            return 0.0
        return amp_hours * volts / 1000.0

    def battery_rate_max(self, sn):
        """Return the maximum charge rate in watts, or 0 when it cannot be derived."""
        values = self.device_values.get(sn, {})
        # First candidate with a positive value wins. A real system was seen reporting
        # maxChargeCurrentLimit 0.0 alongside chargeCurrentLimit 216.0, which derived a rate
        # of 0 and made automatic_config skip battery_rate_max entirely.
        amps = next((amp for amp in (self._as_float(values.get(field)) for field in SUNSYNK_CHARGE_CURRENT_FIELDS) if amp > 0), 0.0)
        # The live limit tapers as the bank fills (to 0 when full), so the highest seen is the rating.
        amps = max(amps, self._as_float(self.bms_charge_limit_max.get(sn, {}).get("amps")))
        # The BMS limit is what the bank will accept, but each inverter has its own battery current
        # cap (batteryMaxCurrentCharge) and that - summed across a parallel group - is what it
        # actually charges at; see the constant. Unknown on any member leaves the BMS limit alone.
        members = self._group_members(sn)
        unit_caps = [self._as_float(self.device_settings.get(member, {}).get(SUNSYNK_UNIT_CHARGE_CURRENT_FIELD)) for member in members]
        if all(cap > 0 for cap in unit_caps):
            amps = min(amps, sum(unit_caps)) if amps > 0 else sum(unit_caps)
        volts = self.nominal_pack_voltage(values.get(SUNSYNK_CHARGE_VOLT_FIELD))
        if amps <= 0 or volts <= 0:
            return 0.0
        return amps * volts

    def _note_bms_charge_limit(self, sn, now):
        """Keep the highest BMS charge limit sn has reported, returning True when the saved record changed.

        A maximum not seen again for SUNSYNK_BMS_LIMIT_MAX_AGE_DAYS resets to the live value, so a
        battery swapped for a smaller one is relearned. Seeing the maximum again refreshes it, and
        counts as a change once a day so the saved copy's age stays roughly true.
        """
        values = self.device_values.get(sn, {})
        live = next((amp for amp in (self._as_float(values.get(field)) for field in SUNSYNK_CHARGE_CURRENT_FIELDS) if amp > 0), 0.0)
        if live <= 0:
            return False
        entry = self.bms_charge_limit_max.get(sn) or {}
        try:
            seen = datetime.fromisoformat(entry["seen"])
        except (KeyError, TypeError, ValueError):
            seen = None
        stale = seen is None or (now - seen).total_seconds() > SUNSYNK_BMS_LIMIT_MAX_AGE_DAYS * 86400
        stored = self._as_float(entry.get("amps"))
        if not stale and live < stored:
            return False
        changed = stale or live != stored or (now - seen).total_seconds() > 86400
        self.bms_charge_limit_max[sn] = {"amps": live, "seen": now.isoformat()}
        return changed

    def inverter_limit(self, sn):
        """Return the inverter's AC power rating in watts, or 0 when unknown.

        This is the hardware rating (ratePower) only. It is deliberately NOT reduced by
        pvMaxLimit: despite that setting's "Inverter Power Limiter" label in the app, Sunsynk
        documents it as an EXPORT cap, so the inverter can still deliver its full rating to
        the house. See export_limit.

        A parallel group's is the sum of its members' ratings, and unknown (0) while any member's
        is, rather than understated.
        """
        ratings = [self.device_rated_power.get(member, 0.0) for member in self._group_members(sn)]
        return sum(ratings) if all(rating > 0 for rating in ratings) else 0.0

    def export_limit(self, sn):
        """Return the maximum export power in watts, or 0 when unknown.

        Predbat's inverter.py defaults export_limit to 99999W - effectively unlimited - so
        leaving this unmapped lets it plan an export the inverter will simply clip. A real
        system had a 7000W export cap behind an 8000W inverter.

        Bounded by the inverter rating too: whatever the setting nominally allows, the
        inverter cannot export more AC than it can produce.

        pvMaxLimit is per unit (a parallel pair with 4600 on each exported 5.76 kW), so a group's
        is the sum of each member's own capped figure, and unknown (0) while any member's is.
        """
        limits = [self._unit_export_limit(member) for member in self._group_members(sn)]
        return sum(limits) if all(limit > 0 for limit in limits) else 0.0

    def _unit_export_limit(self, sn):
        """Return one unit's export cap: the lower of its pvMaxLimit and its rating, or 0 when neither is known."""
        limits = [value for value in (self.device_rated_power.get(sn, 0.0), self._as_float(self.device_settings.get(sn, {}).get(SUNSYNK_EXPORT_LIMIT_FIELD))) if value > 0]
        return min(limits) if limits else 0.0

    def battery_reserve_min(self, sn):
        """Return the inverter's own SOC floor as a percent, or 0 when unknown."""
        settings = self.device_settings.get(sn, {})
        return int(self._as_float(settings.get(SUNSYNK_BATTERY_LOW_CAP_FIELD)))

    def derive_control_state(self, schedule, current_soc):
        """Map Predbat's schedule intent to a Sunsynk control state (see the spec's table).

        The work mode governs whether the BATTERY may export, and it is orthogonal to
        solarSell, which governs whether surplus PV may. Confirmed on a live system that
        exported 11.1 kWh in a day while sitting in "Limited to Home" with solarSell on, so
        the mode does not gate solar.

        Non-export states therefore use zero_export_ct ("Limited to Home"): the battery
        serves the whole house, measured at the grid CT, without exporting. The stricter
        zero_export_load ("Zero-Export + Limit To Load Only") measures at the inverter's own
        output instead, so on a CT-clamp install it would stop the battery serving anything
        not wired to the inverter, and the shortfall would come from the grid.

        Semantics are inherited from DEYE — the same registers sit behind both clouds —
        but every wire value comes from SUNSYNK_WORKMODE, never from DEYE's enum.
        """
        reserve = int(schedule.get("reserve", 0))
        charge = schedule.get("charge", {})
        export = schedule.get("export", {})

        if export.get("enable"):
            export_soc = int(export.get("soc", FREEZE_EXPORT_SOC))
            if export_soc >= FREEZE_EXPORT_SOC:
                return self._freeze_export_state(reserve)
            return {"behaviour": "export", "work_mode": SUNSYNK_WORKMODE["selling_first"], "grid_charge": False, "solar_sell": True, "slot_soc": export_soc, "power": int(export.get("power", 0))}

        if charge.get("enable"):
            charge_soc = int(charge.get("soc", 0))
            if charge_soc > current_soc and charge_soc > reserve:
                return {"behaviour": "charge", "work_mode": SUNSYNK_WORKMODE["zero_export_ct"], "grid_charge": True, "solar_sell": False, "slot_soc": charge_soc, "power": int(charge.get("power", 0))}
            if charge_soc == reserve:
                # A freeze charge holds via the RESERVE, not this rate: Predbat sets the
                # reserve to soc_percent + 1 for the duration (execute.py), and cap{n}
                # follows it, which is what stops the battery discharging below where it
                # started. Solar charging above that is allowed and expected - a freeze
                # charge only bars discharge.
                #
                # The zero rate is therefore not what makes this a hold, and must not be
                # read as one: CONFIRMED live 2026-08-20 that a zero slot rate does NOT
                # stop the battery charging (rate 0 written and read back, battery carried
                # on at 554 W until it simply reached 100%). What it does stop is the
                # battery being SOLD to the grid - see _freeze_export_state.
                return {"behaviour": "freeze_charge", "work_mode": SUNSYNK_WORKMODE["zero_export_ct"], "grid_charge": True, "solar_sell": False, "slot_soc": reserve, "power": 0}
            # The battery is already at or above the requested target, so grid charge stays
            # OFF - the charge is simply not triggered. The slot still carries Predbat's
            # charge rate, because that is the rate it has chosen for this window; only the
            # behaviour differs, not the power. Zero here would mean freeze, which is a
            # different state, and the inverter's full rating would discard Predbat's rate.
            return {"behaviour": "hold_charge", "work_mode": SUNSYNK_WORKMODE["zero_export_ct"], "grid_charge": False, "solar_sell": False, "slot_soc": reserve, "power": int(charge.get("power", 0))}

        # No window is active, so the only thing left that can distinguish demand from a
        # freeze export is the charge rate. Predbat expresses Freeze Export - "demand mode,
        # but with charging disabled" - by turning the forced-export window OFF and calling
        # adjust_charge_rate(0), because SunsynkCloud declares has_timed_pause False and
        # that is the only lever execute.py has left. A zero charge rate always means "do
        # not charge the battery" (the same call backs set_freeze_export_during_demand and
        # the cross-charging guards), so it is honoured here rather than dropped.
        #
        # Without this the freeze never reached the inverter at all: charge_rate maps to the
        # per-window battery_schedule_charge_power, which derive_control_state only reads
        # inside an ENABLED charge window - and a freeze export has none. Predbat said
        # Freeze Export, Sunsynk wrote a byte-identical self-use programme to plain Demand,
        # and surplus PV charged the battery instead of being exported.
        #
        # CONFIRMED live end to end (inverter 2405116013, 2026-08-20 11:30). Before the
        # write the battery was taking 250 W of PV at 99% SoC; after it, battery power sat
        # at 6, 5, 5, -6, -10 W across five polls while the grid export tracked PV minus
        # load almost exactly (3620 W PV, 149 W load, 3347 W exported). The battery stopped
        # charging, was not discharged, and every surplus watt reached the grid. Restoring
        # the demand payload put it straight back to charging at 535 W.
        #
        # A zero charge rate is only read as a freeze while the EXPORT rate is non-zero,
        # which is what makes the signal "charging disabled, discharging still allowed" -
        # Freeze Export exactly - rather than just "zero". It also keeps a system whose
        # battery rates were never derived (both entities still at their published 0, or
        # battery_rate_max unmappable) out of a permanent freeze: all-zero is not a plan,
        # it is an absence of one, and demand is the right thing to fall back to.
        if int(charge.get("power", 0)) == 0 and int(export.get("power", 0)) > 0:
            return self._freeze_export_state(reserve)

        return {"behaviour": "idle", "work_mode": SUNSYNK_WORKMODE["zero_export_ct"], "grid_charge": False, "solar_sell": False, "slot_soc": reserve, "power": 0}

    @staticmethod
    def _freeze_export_state(reserve):
        """Return the control state for a freeze export: sell the surplus, keep serving the house.

        Selling First, the per-slot Sell flag ON, the slot rate at ZERO, and the cap at the
        reserve. Each field earns its place, and all four were settled on live hardware
        (inverter 2405116013, 2026-08-20) rather than inferred:

          * Selling First is what stops the surplus solar charging the battery. Limited to
            Home runs PV -> load -> battery -> grid, so the battery fills first: a 99%
            battery was still taking 540 W of PV in that mode while the rest exported.
          * The RATE is the sell-rate cap, and zero is what stops the battery being pushed
            out to the grid. Two runs differing only in this field settle it - at 8000 W
            with the cap 3% under the SoC the battery drained to the grid at up to 4715 W,
            and at 0 W with the cap 5% under the SoC it held at 1-28 W across five polls
            while the export still tracked PV minus load exactly. This is the field the
            original code had right.
          * The CAP is the reserve, so the battery keeps the room it needs to cover the
            house when the load exceeds the solar. The rate is what makes that safe: a cap
            below the SoC is only dangerous while the sell rate is non-zero.

        The cap must NEVER be FREEZE_EXPORT_SOC. That constant is Predbat's SENTINEL for
        "this export window is a freeze" (export_limits_best of 99), not a battery level,
        and writing it through to cap{n} told a Selling First inverter to drive the battery
        to 99% - charging it from the very solar the freeze exists to export. Conflating the
        marker with the target is the whole of what made a freeze look like an export, and
        it is the only field of the four that was ever wrong.

        NOT confirmed live: that the battery still covers the house under this mode. It
        needs the load to exceed the solar, and every run so far was midday sun against a
        250 W house. The cap is what should allow it and nothing observed contradicts that,
        but it is the one leg of this resting on reasoning rather than a measurement.
        """
        return {"behaviour": "freeze_export", "work_mode": SUNSYNK_WORKMODE["selling_first"], "grid_charge": False, "solar_sell": True, "slot_soc": int(reserve), "power": 0}

    def _self_use_slot(self, start_time, reserve, self_use_power):
        """Build a self-use slot holding at the reserve SOC.

        self_use_power must NOT be zero. The rate is the battery's power limit for the
        slot, so a zero-rate self-use slot risks stopping the battery serving the house for
        the whole interval and pushing the load onto the grid. Self-use slots cover most of
        the day, so this is the default state and not somewhere to take the risk.

        Precisely what a zero rate does is only half known. CONFIRMED live 2026-08-20 that
        it does NOT stop CHARGING (rate 0 written and read back, the battery carried on at
        554 W until it reached 100%), and that it DOES stop the battery being sold to the
        grid under Selling First - which is what _freeze_export_state relies on. Its effect
        on discharge to the HOUSE was never measured, because every run was midday sun
        against a 250 W load. This guard stays because that is the untested direction.
        """
        return {"time": start_time, "power": int(self_use_power), "soc": int(reserve), "grid_charge": False, "sell": False}

    def _action_slot(self, start_time, state):
        """Build a slot realising a derived control state."""
        return {"time": start_time, "power": int(state["power"]), "soc": int(state["slot_soc"]), "grid_charge": bool(state["grid_charge"]), "sell": bool(state.get("solar_sell"))}

    def _slot_for(self, start_time, state, reserve, self_use_power):
        """Build the slot for one derived state: an action slot, or self-use when idle.

        A state that asks for nothing - no grid charge, no sell, no power - is demand, and
        demand needs the inverter's full rating so the battery can serve the house (see
        _self_use_slot). Anything else is written verbatim, which is what lets a freeze,
        whose only non-default field is the sell flag, survive as a zero-power slot.
        """
        if state.get("grid_charge") or state.get("solar_sell") or state.get("power"):
            return self._action_slot(start_time, state)
        return self._self_use_slot(start_time, reserve, self_use_power)

    def _now_minutes(self):
        """Return minutes since local midnight, for time-aware window selection."""
        try:
            return int(self.minutes_now)
        except (TypeError, ValueError):
            return 0

    def _owned_payload(self, sn, schedule, current_soc, now_minutes):
        """Build only the fields Predbat owns, with ZERO network I/O.

        Pure in schedule, current_soc and now_minutes, plus the CACHED
        battery_reserve_min(sn) - i.e. whatever settings were last read into
        device_settings, not a fresh read - so apply_settings can call this on every tick
        to check whether anything would actually change before paying for a real read. A
        consequence: a floor change alone will not be noticed until the config tier next
        refreshes device_settings for this serial (acceptable for an installer setting,
        since build_settings_payload rebuilds and re-clamps against the fresh floor as
        soon as a real read does happen - see apply_settings).
        """
        # Self-use slots get the inverter's full rating so the battery is free to serve
        # whatever the house draws. Zero would freeze it (see _self_use_slot); if the rating
        # is unknown, fall back to the largest slot power already on the inverter rather
        # than write a freeze by accident.
        self_use_power = int(self.inverter_limit(sn)) or self._existing_slot_power(sn)
        if not self_use_power:
            self.log(f"Warn: Sunsynk {sn} has no inverter rating and no existing slot power, so self-use slots would be written with zero power (a freeze); skipping the write")
            return {}
        slots = self.build_tou_slots(schedule, current_soc, self_use_power)
        active = self._active_state(schedule, current_soc, now_minutes)

        # Never ask the battery to go below the floor its own installer settings declare.
        # Predbat's control entities start at 0 and only reach their real values once it
        # has written them, so without this the first write of a cycle sends slot SOC 0 to
        # a pack whose floor is 14%. Applied last so no caller can bypass it.
        floor = self.battery_reserve_min(sn)
        if floor > 0:
            lifted = False
            for slot in slots:
                if slot["soc"] < floor:
                    slot["soc"] = floor
                    lifted = True
            if lifted and sn not in self._soc_floor_warned:
                self._soc_floor_warned.add(sn)
                self.log(f"Info: Sunsynk {sn} raising requested slot SOC to the inverter's {floor}% floor (batteryLowCap)")

        # Every owned field goes through encode_setting, including the work mode: it is the
        # single place that knows which fields Sunsynk wants bare and which quoted, so a
        # field that bypasses it is a field whose encoding cannot be corrected in one place.
        payload = {SUNSYNK_SERIAL_FIELD: sn, SUNSYNK_WORKMODE_FIELD: encode_setting(SUNSYNK_WORKMODE_FIELD, active["work_mode"])}
        # Solar Export is always left ON, regardless of what the active state derives.
        #
        # solarSell does not govern the BATTERY - it governs whether surplus PV reaches the
        # grid at all. Predbat plans when the battery charges and exports; it assumes, like
        # every other inverter it drives, that spare solar exports passively in the
        # background. Deriving this from the active window (on only inside an export window,
        # off otherwise) would curtail surplus PV for most daylight hours, silently costing
        # the user export revenue on a sunny day once the battery is full - and Predbat has
        # no notion it is doing so, because nothing in its model represents PV curtailment.
        #
        # An export window still exports: that is driven by the selling-first work mode and
        # the slot SoC targets, not by this flag. Turning it off is never useful here, only
        # harmful, so it is not derived at all.
        payload[SUNSYNK_SOLAR_SELL_FIELD] = encode_setting(SUNSYNK_SOLAR_SELL_FIELD, "1")
        payload[SUNSYNK_TOU_ENABLE_FIELD] = encode_setting(SUNSYNK_TOU_ENABLE_FIELD, "1")
        for day in SUNSYNK_DAY_FIELDS:
            payload[day] = encode_setting(day, True)
        for index, slot in enumerate(slots, start=1):
            payload[TOU_FIELD["time"].format(n=index)] = encode_setting(TOU_FIELD["time"].format(n=index), slot["time"])
            payload[TOU_FIELD["power"].format(n=index)] = encode_setting(TOU_FIELD["power"].format(n=index), slot["power"])
            payload[TOU_FIELD["soc"].format(n=index)] = encode_setting(TOU_FIELD["soc"].format(n=index), slot["soc"])
            payload[TOU_FIELD["grid_charge"].format(n=index)] = encode_setting(TOU_FIELD["grid_charge"].format(n=index), slot["grid_charge"])
            # The per-slot Sell flag ("Sell" in the app). It MUST be 1 for a forced export
            # slot, and every per-slot flag must be present in the payload or the API
            # silently discards them all - see TOU_FIELD.
            # Through encode_setting like every other owned field, so wire encoding stays in
            # one place. Passed as 1/0 rather than a bool: sellTime{n}En is deliberately NOT
            # in SUNSYNK_BOOL_FIELDS (the API returns it as "1"/"0", unlike time{n}on's
            # "true"/"false"), so it falls through to str() - and str(True) would be "True".
            payload[TOU_FIELD["sell"].format(n=index)] = encode_setting(TOU_FIELD["sell"].format(n=index), 1 if slot["sell"] else 0)
        return payload

    def build_settings_payload(self, sn, schedule, current_soc, now_minutes=None):
        """Build the full settings object to POST for one inverter.

        Read-modify-write over the System Mode group only: start from the last-read values
        for those fields so the ones Predbat does not own survive verbatim, then overwrite the
        slots, mode and flags it does. Fields outside the group are never sent - the endpoint
        discards an oversized object entirely.
        Returns {} when self.device_settings holds no baseline for sn - a payload built
        from an empty baseline would contain only the owned keys, and posting it would
        drop every installer setting Predbat does not own. This is a public producer, not
        just an apply_settings implementation detail, so the guard belongs here rather
        than only in a caller - the same reasoning as the SOC clamp living at the API
        boundary.
        """
        baseline = self.device_settings.get(sn)
        if not baseline:
            return {}
        if now_minutes is None:
            now_minutes = self._now_minutes()
        # Only the System Mode group is sent. The endpoint accepts a larger object and then
        # silently discards the whole write - see SUNSYNK_SYSTEM_MODE_FIELDS - so restricting
        # this is what makes the write land at all. It also means a schedule write can never
        # disturb the battery, grid or generator settings: they are simply never transmitted.
        payload = {key: value for key, value in baseline.items() if key in SUNSYNK_SYSTEM_MODE_FIELDS and key not in SUNSYNK_DERIVED_SLOT_FIELDS}
        payload.update(self._owned_payload(sn, schedule, current_soc, now_minutes))
        return payload

    def _existing_slot_power(self, sn):
        """Return the largest per-slot power already set on the inverter, or 0 if none.

        Used only as a fallback for self-use slots when the inverter rating is unknown -
        writing zero there would freeze the battery, so reusing whatever the installer
        already had is strictly better than that.
        """
        settings = self.device_settings.get(sn, {})
        powers = [self._as_float(settings.get(TOU_FIELD["power"].format(n=n))) for n in range(1, TOU_SLOT_COUNT + 1)]
        return int(max(powers)) if powers and max(powers) > 0 else 0

    def payloads_equal(self, a, b):
        """Compare two settings payloads for change detection."""
        return dict(a or {}) == dict(b or {})

    @writes
    async def apply_settings(self, sn, schedule, current_soc, force=False):
        """Read, modify and write the settings object for one inverter.

        Returns True if a write was performed, False if none was needed and None if one was
        needed but failed, so a caller can retry only a failure. The owned-field diff is checked FIRST,
        against _owned_payload (zero network I/O) and the owned subset of the last-applied
        payload: a no-op tick therefore never touches the network at all, not even a
        settings read - closing the race with the Sunsynk phone app tighter than reading
        on every tick would, since now no read happens except immediately before an actual
        write. Only when that diff (or force=True) says something would actually change
        does this read the live settings, and it fails closed if that read comes back
        empty: without a fresh baseline there is no way to build a payload that preserves
        every field Predbat does not own.

        Deliberately always reads immediately before a write rather than reusing a cached
        baseline, even one read moments earlier in the same tick by refresh_config: that
        cache can be stale in a way nothing here can detect - fetch_settings only updates
        device_settings on a SUCCESSFUL read, so a failed per-serial config-tier poll (one
        inverter offline, one timeout) leaves the old baseline in place with no signal
        that it did not just refresh, and restore_state seeds device_settings from the
        config cache with no age bound at all (unlike the control cache's
        SUNSYNK_RESTORE_MAX_CONTROL). Reusing it would risk writing a stale
        batteryLowCap/installer setting straight back to the battery - on the one call in
        this component that changes what the battery actually does, not just what Predbat
        thinks it asked for. The extra reads this costs are bounded by the change-detection
        gate above (never more than once per genuine plan change) and are worth it for
        that guarantee.
        """
        if not self.control_enable:
            return False

        now_minutes = self._now_minutes()
        owned = self._owned_payload(sn, schedule, current_soc, now_minutes)
        applied = self.applied_payload.get(sn)
        if applied and not force:
            applied_owned = {key: applied.get(key) for key in owned}
            if self.payloads_equal(owned, applied_owned):
                # Nothing Predbat owns has changed, so skip the read entirely - there is
                # nothing to write and therefore nothing to re-read a fresh baseline for.
                return False

        # Only reached on a genuine change (or force=True). Re-read immediately before
        # writing so the race with the Sunsynk phone app is as small as possible, and so
        # unowned fields - and the SOC floor the clamp above used a possibly-stale value
        # for - carry the newest values.
        previous_settings = dict(self.device_settings.get(sn, {}))
        settings = await self.fetch_settings(sn)
        if not settings:
            self.log(f"Warn: Sunsynk {sn} settings read failed, skipping the write (no baseline to modify)")
            return None
        self.note_external_change(sn, previous_settings, settings)

        payload = self.build_settings_payload(sn, schedule, current_soc, now_minutes)
        if not payload:
            self.log(f"Warn: Sunsynk {sn} has no settings baseline to modify, skipping the write")
            return None

        # _post reports failure as None. A successful settings write carries no data
        # payload, so {} means "written, nothing returned" and only None means failure.
        response = await self._post("settings_set", sn=sn, body=payload)
        if response is None:
            self.log(f"Warn: Sunsynk {sn} settings write failed, the plan has not reached the inverter")
            return None
        self.applied_payload[sn] = payload
        self.settle_count[sn] = 0
        self.log(f"Info: Sunsynk {sn} settings written ({self._active_state(schedule, current_soc, now_minutes)['behaviour']})")
        return True

    def note_settle(self, sn, settings):
        """Track how many config-tier polls the inverter has disagreed with the last write for.

        Counted in CONFIG-TIER POLLS, not in run() cycles: this is only called from
        refresh_config, which runs on SUNSYNK_TTL_CONFIG (15 minutes), so with
        SUNSYNK_SETTLE_POLLS = 1 the warning comes on the second diverging poll, 15 to 30
        minutes after the write - soon enough to recover inside an hour-long export slot (#6607).
        A write is acknowledged by the cloud long before the dongle collects it, so
        divergence within that bound is normal latency, not a failure.
        Both sides are decoded through encode_setting before comparing: Sunsynk is known to
        hand the boolean fields (time{n}on) back as strings ("true"/"false", "1"/"0") as
        often as bare booleans (see SUNSYNK_FALSE_STRINGS), and a raw str() comparison would
        read that rendering difference as a permanent mismatch against a perfectly healthy
        inverter, so settle_count would never reset and the warning would fire forever.

        Watches every field _owned_fields() reports except SUNSYNK_SERIAL_FIELD - sn is an
        echo of the request, not a setting the inverter applies, so comparing it adds
        nothing. This must stay the full owned set, not a hand-picked subset: a partial
        apply of a field left out here (e.g. a per-slot power limit or a day flag) would
        compare equal on everything checked and wrongly settle.

        Only compared over keys actually present in settings, and settle_count is left
        untouched (neither reset nor bumped) if none of them are. Nobody on this project has
        a Sunsynk account to confirm every owned field is echoed back by a real /read - a key
        missing from the read-back means "the API told us nothing about this field", not "the
        inverter diverged", and treating absence as divergence would reintroduce exactly the
        cry-wolf failure this docstring already warns about above: a perfectly healthy
        inverter warned about forever because encode_setting(key, None) can never match what
        was actually applied.

        Past the settle window, divergence also clears applied_payload[sn], matching
        alphaess.py's note_external_change (PR #4664, Task 10b): apply_settings only writes
        when the owned payload differs from applied_payload, so a write the cloud
        acknowledged but the dongle never actually collected would otherwise be trusted
        forever and never retried, with no automatic recovery short of a Predbat restart
        (which rebuilds applied_payload from a fresh read via restore_state). See #5138,
        where exactly that left an export slot stuck for 55+ minutes because nothing else
        happened to change Predbat's intended state in that window. Clearing the cache does
        not write anything by itself - it just stops the next genuine write from being
        skipped as a no-op.

        TODO(#5140): this settle_count/applied_payload/clear-on-diverge shape is duplicated
        between here and alphaess.py with no shared abstraction; deye.py, fox.py and
        teslemetry.py have no equivalent detection at all. Extract into a ComponentBase
        helper instead of a third copy next time this needs touching.
        """
        applied = self.applied_payload.get(sn)
        if not applied or not settings:
            return
        owned = self._owned_fields() - {SUNSYNK_SERIAL_FIELD}
        present = [key for key in owned if key in settings]
        if not present:
            return
        if all(encode_setting(key, settings.get(key)) == encode_setting(key, applied.get(key)) for key in present):
            self.settle_count[sn] = 0
            return
        self.settle_count[sn] = self.settle_count.get(sn, 0) + 1
        if self.settle_count[sn] > SUNSYNK_SETTLE_POLLS:
            self.log(f"Warn: Sunsynk {sn} has not applied Predbat's settings after {self.settle_count[sn]} settings polls; check the inverter is online in the Sunsynk app")
            # Clear the recorded intent so the next cycle re-applies rather than deciding
            # the payload is unchanged and leaving the inverter stuck on whatever it
            # actually has - see docstring above and #5138.
            self.applied_payload.pop(sn, None)

    def _owned_fields(self):
        """Return every settings key this component writes, so the rest can be watched."""
        owned = {SUNSYNK_SERIAL_FIELD, SUNSYNK_WORKMODE_FIELD, SUNSYNK_SOLAR_SELL_FIELD, SUNSYNK_TOU_ENABLE_FIELD}
        owned.update(SUNSYNK_DAY_FIELDS)
        for n in range(1, TOU_SLOT_COUNT + 1):
            owned.update(field.format(n=n) for field in TOU_FIELD.values())
        return owned

    def note_external_change(self, sn, before, after):
        """Log when someone else changed a setting Predbat does not own.

        There is one whole-object write endpoint, so a race with the Sunsynk phone app is
        unavoidable and last writer wins. Predbat cannot prevent it, but it can say so —
        otherwise a user's app change silently disappearing into a read-modify-write looks
        like the inverter losing settings by itself.
        """
        if not before or not after:
            return
        owned = self._owned_fields()
        changed = [key for key, value in after.items() if key not in owned and key in before and str(before[key]) != str(value)]
        if changed:
            self.log(f"Info: Sunsynk {sn} settings changed outside Predbat since the last read: {', '.join(sorted(changed))}")

    def _sensor_name(self, sn, leaf):
        """Return a namespaced Sunsynk sensor entity id."""
        return f"sensor.{self.prefix}_sunsynk_{sn.lower()}_{leaf}"

    def _control_name(self, domain, sn, leaf):
        """Return a namespaced Sunsynk control entity id."""
        return f"{domain}.{self.prefix}_sunsynk_{sn.lower()}_{leaf}"

    async def publish_data(self):
        """Publish monitoring sensors for each inverter - a group's on its master - and a slave's own readings."""
        units = {"soc": "%", "battery_power": "W", "grid_power": "W", "pv_power": "W", "load_power": "W", "temperature": "°C", "battery_voltage": "V"}
        driven = self.inverter_list
        for sn in self.device_list:
            if sn not in driven:
                self._publish_slave_data(sn, units)
                continue
            values = self.group_values(sn)
            for leaf, unit in units.items():
                if leaf in values:
                    self.dashboard_item(self._sensor_name(sn, leaf), state=values[leaf], attributes={"unit_of_measurement": unit, "friendly_name": f"Sunsynk {sn} {leaf.replace('_', ' ').title()}"}, app="sunsynk")

            bms_power = self.battery_power_bms(sn)
            if bms_power is not None:
                self.dashboard_item(self._sensor_name(sn, "battery_power_bms"), state=bms_power, attributes={"unit_of_measurement": "W", "friendly_name": f"Sunsynk {sn} Battery Power (BMS)"}, app="sunsynk")

            # Ratings are published only when actually derivable. An arg pointing at a
            # sensor that never appears is worse than an absent arg, which the user can
            # fill in via apps.yaml.
            capacity = self.battery_capacity(sn)
            if capacity > 0:
                self.dashboard_item(self._sensor_name(sn, "battery_capacity"), state=round(capacity, 3), attributes={"unit_of_measurement": "kWh", "friendly_name": f"Sunsynk {sn} Battery Capacity"}, app="sunsynk")
            rate_max = self.battery_rate_max(sn)
            if rate_max > 0:
                self.dashboard_item(self._sensor_name(sn, "battery_rate_max"), state=round(rate_max), attributes={"unit_of_measurement": "W", "friendly_name": f"Sunsynk {sn} Battery Rate Max"}, app="sunsynk")
            rated_power = self.inverter_limit(sn)
            if rated_power > 0:
                self.dashboard_item(self._sensor_name(sn, "inverter_limit"), state=rated_power, attributes={"unit_of_measurement": "W", "friendly_name": f"Sunsynk {sn} Inverter Limit"}, app="sunsynk")
            export_cap = self.export_limit(sn)
            if export_cap > 0:
                self.dashboard_item(self._sensor_name(sn, "export_limit"), state=export_cap, attributes={"unit_of_measurement": "W", "friendly_name": f"Sunsynk {sn} Export Limit"}, app="sunsynk")
            floor = self.battery_reserve_min(sn)
            if floor > 0:
                self.dashboard_item(self._sensor_name(sn, "battery_reserve_min"), state=floor, attributes={"unit_of_measurement": "%", "friendly_name": f"Sunsynk {sn} Battery Reserve Min"}, app="sunsynk")

            # Daily energy counters feed Predbat's load/import/export history learning.
            # They reset at midnight; minute_data/clean_incrementing_reverse absorb that.
            for leaf, value in self.group_energy(sn).items():
                self.dashboard_item(
                    self._sensor_name(sn, leaf),
                    state=value,
                    attributes={"unit_of_measurement": "kWh", "device_class": "energy", "state_class": "measurement", "friendly_name": f"Sunsynk {sn} {leaf.replace('_', ' ').title()}"},
                    app="sunsynk",
                )

    def _publish_slave_data(self, sn, units):
        """Publish a parallel slave's own raw readings, marked as such, for diagnosis only.

        Nothing is bound to them: the slave's flows are already in its master's sensors, and its
        battery readings are not its own. No ratings are published for it either.
        """
        master = next((master for master, members in self.parallel_groups().items() if sn in members), None)
        marker = {"parallel_role": "slave", "parallel_master": master}
        for leaf, unit in units.items():
            if leaf in self.device_values.get(sn, {}):
                self.dashboard_item(self._sensor_name(sn, leaf), state=self.device_values[sn][leaf], attributes={"unit_of_measurement": unit, "friendly_name": f"Sunsynk {sn} (parallel slave) {leaf.replace('_', ' ').title()}", **marker}, app="sunsynk")
        for leaf, value in self.device_energy.get(sn, {}).items():
            self.dashboard_item(
                self._sensor_name(sn, leaf),
                state=value,
                attributes={"unit_of_measurement": "kWh", "device_class": "energy", "state_class": "measurement", "friendly_name": f"Sunsynk {sn} (parallel slave) {leaf.replace('_', ' ').title()}", **marker},
                app="sunsynk",
            )

    async def publish_schedule_settings_ha(self, sn):
        """Publish the charge/export schedule control entities for one inverter."""
        local = self.local_schedule.get(sn, {})
        # Deliberately NOT clamped to the inverter floor. This entity is Predbat's control
        # surface: it writes a value then reads it back to confirm (write_and_poll_value),
        # so publishing anything other than what was written guarantees a mismatch and a
        # retry storm. The floor is enforced at the API boundary in build_settings_payload.
        self.dashboard_item(
            self._control_name("number", sn, "battery_schedule_reserve"),
            state=int(local.get("reserve", 0)),
            attributes={"min": 0, "max": 100, "step": 1, "unit_of_measurement": "%", "friendly_name": f"Sunsynk {sn} Battery Schedule Reserve", "icon": "mdi:gauge"},
            app="sunsynk",
        )
        for direction in ("charge", "export"):
            window = local.get(direction, {})
            # HH:MM:SS to match INVERTER_DEF charge_time_format. Any other value makes
            # Predbat replace these entities with its own dummies (inverter.py, the
            # inv_charge_time_format != "HH:MM:SS" branch) and the window never arrives.
            self.dashboard_item(
                self._control_name("select", sn, f"battery_schedule_{direction}_start_time"),
                state=window.get("start", "00:00:00"),
                attributes={"friendly_name": f"Sunsynk {sn} {direction.title()} Start", "icon": "mdi:clock-outline"},
                app="sunsynk",
            )
            self.dashboard_item(
                self._control_name("select", sn, f"battery_schedule_{direction}_end_time"),
                state=window.get("end", "00:00:00"),
                attributes={"friendly_name": f"Sunsynk {sn} {direction.title()} End", "icon": "mdi:clock-outline"},
                app="sunsynk",
            )
            self.dashboard_item(
                self._control_name("number", sn, f"battery_schedule_{direction}_soc"),
                state=int(window.get("soc", 0)),
                attributes={"min": 0, "max": 100, "step": 1, "unit_of_measurement": "%", "friendly_name": f"Sunsynk {sn} {direction.title()} SoC", "icon": "mdi:gauge"},
                app="sunsynk",
            )
            self.dashboard_item(
                self._control_name("number", sn, f"battery_schedule_{direction}_power"),
                state=int(window.get("power", 0)),
                attributes={"min": 0, "max": 20000, "step": 100, "unit_of_measurement": "W", "friendly_name": f"Sunsynk {sn} {direction.title()} Power", "icon": "mdi:flash"},
                app="sunsynk",
            )
            self.dashboard_item(
                self._control_name("switch", sn, f"battery_schedule_{direction}_enable"),
                state="on" if window.get("enable") else "off",
                attributes={"friendly_name": f"Sunsynk {sn} {direction.title()} Enable", "icon": "mdi:check-circle-outline"},
                app="sunsynk",
            )
        self.dashboard_item(self._control_name("switch", sn, "battery_schedule_charge_write"), state="off", attributes={"friendly_name": f"Sunsynk {sn} Schedule Write", "icon": "mdi:content-save"}, app="sunsynk")

    async def get_schedule_settings_ha(self, sn):
        """Read the control entities into the schedule shape control derivation consumes.

        Numeric casts route through _as_float so an entity legitimately reporting
        "unknown"/"unavailable" — for instance right after a HA restart, before Predbat
        republishes — falls back to 0 rather than raising and killing the control loop.
        """
        schedule = {"reserve": int(self._as_float(self.get_state_wrapper(self._control_name("number", sn, "battery_schedule_reserve"), default=0), 0))}
        for direction in ("charge", "export"):
            schedule[direction] = {
                "enable": self.get_state_wrapper(self._control_name("switch", sn, f"battery_schedule_{direction}_enable"), default="off") == "on",
                "start": self.get_state_wrapper(self._control_name("select", sn, f"battery_schedule_{direction}_start_time"), default="00:00:00"),
                "end": self.get_state_wrapper(self._control_name("select", sn, f"battery_schedule_{direction}_end_time"), default="00:00:00"),
                "soc": int(self._as_float(self.get_state_wrapper(self._control_name("number", sn, f"battery_schedule_{direction}_soc"), default=0), 0)),
                "power": int(self._as_float(self.get_state_wrapper(self._control_name("number", sn, f"battery_schedule_{direction}_power"), default=0), 0)),
            }
        self.local_schedule[sn] = schedule
        return schedule

    def _sn_from_entity(self, entity_id):
        """Extract the inverter serial from a Sunsynk entity id, or None if unresolvable.

        Entity ids are always {domain}.{prefix}_sunsynk_{sn}_{leaf}, so the serial is
        always followed by "_". Matching sn + "_" rather than a bare prefix keeps
        prefix-colliding serials apart — an entity for INV11 must never route to INV1,
        which would send a control write to the wrong inverter.
        """
        text = str(entity_id).lower()
        # Never a parallel slave: it has no control entities, and a write to it would fight its master.
        for sn in self.inverter_list:
            if f"_sunsynk_{sn.lower()}_" in text:
                return sn
        return None

    @staticmethod
    def _to_bool(value, current=False):
        """Coerce a switch service or state to a boolean, keeping current when unknown."""
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("turn_on", "on", "true", "1"):
            return True
        if text in ("turn_off", "off", "false", "0"):
            return False
        if text == "toggle":
            return not current
        return current

    @staticmethod
    def _empty_schedule():
        """Return a fresh, disabled schedule shape - the single source of truth for its defaults.

        Used where a schedule has to be seeded from nothing: a control event arriving for an
        inverter local_schedule has not seen yet. Kept as one helper rather than a literal
        repeated at each call site, so adding or renaming a field cannot silently diverge
        between copies. run() deliberately does NOT seed from here - it reads the control
        entities instead, whose per-field defaults produce exactly this shape when nothing
        has been published yet, but which hold Predbat's live plan after a restart.
        """
        return {"reserve": 0, "charge": {"enable": False, "soc": 0, "power": 0, "start": "00:00:00", "end": "00:00:00"}, "export": {"enable": False, "soc": 0, "power": 0, "start": "00:00:00", "end": "00:00:00"}}

    def update_local_schedule(self, sn, entity_id, value):
        """Apply one control-entity change to the locally held schedule."""
        schedule = self.local_schedule.setdefault(sn, self._empty_schedule())
        leaf = str(entity_id).split(f"_sunsynk_{sn.lower()}_", 1)[-1]
        if leaf == "battery_schedule_reserve":
            schedule["reserve"] = int(self._as_float(value, 0))
            return
        for direction in ("charge", "export"):
            prefix = f"battery_schedule_{direction}_"
            if not leaf.startswith(prefix):
                continue
            field = leaf[len(prefix) :]
            window = schedule.setdefault(direction, {})
            if field in ("start_time", "end_time"):
                window[field.replace("_time", "")] = str(value)
            elif field in ("soc", "power"):
                window[field] = int(self._as_float(value, 0))
            elif field == "enable":
                window["enable"] = self._to_bool(value, window.get("enable", False))
            return

    @writes
    async def apply_schedule(self, sn, force=False):
        """Apply the locally held schedule for one inverter, returning what apply_settings does."""
        schedule = self.local_schedule.get(sn)
        if not schedule:
            return False
        current_soc = int(self._as_float(self.device_values.get(sn, {}).get("soc"), 0))
        return await self.apply_settings(sn, schedule, current_soc, force=force)

    def _is_read_only(self):
        """Return True when Predbat is in read-only mode and must not write to the inverter."""
        return self.get_state_wrapper(f"switch.{self.prefix}_set_read_only", default="off") == "on"

    @writes
    async def _reconcile_control(self, sn):
        """Re-apply sn's schedule if Predbat already controls it, unforced (matches deye.py's _reconcile_control).

        A no-op for an inverter Predbat has not yet driven via the write button (not in
        ``control_active``), and a no-op while ``switch.predbat_set_read_only`` is on: the
        top-level work mode is time-aware, so a window transition changes the payload even
        with no plan change, and without this guard that transition would write to the
        inverter regardless of read-only.

        A write-button press still waiting in ``write_pending`` skips both gates: Predbat asked
        for that write. Turning read-only on presses the button for its safe-mode reset with the
        switch already on, so holding the press back would leave the last charge or export running.
        A press whose write fails stays pending for the same reason: read-only blocks every other
        retry. That means a write that keeps failing is retried on every tick, read-only or not.
        """
        if sn not in self.write_pending and (sn not in self.control_active or self._is_read_only()):
            return
        # Cleared before the apply, so a press that arrives while it is in flight is kept for the next tick.
        pressed = sn in self.write_pending
        self.write_pending.discard(sn)
        written = None
        try:
            written = await self.apply_schedule(sn)
            if written:
                await self.save_control()
        except Exception as error:
            self.log(f"Warn: Sunsynk schedule apply failed for {sn}: {error}")
        # Only a failure (None) keeps the press. False means there was nothing to write, and keeping
        # it then would let every later schedule change through while Predbat is read-only.
        if pressed and written is None:
            self.write_pending.add(sn)

    @writes
    async def _handle_control_event(self, entity_id, value):
        """Route one control-entity event to the right inverter's local schedule, or mark it for a write."""
        sn = self._sn_from_entity(entity_id)
        if not sn:
            self.log(f"Warn: Sunsynk could not resolve an inverter for {entity_id}")
            return
        # The write button only MARKS the inverter; run()'s next tick writes the schedule as
        # it then stands (see _reconcile_control). Predbat can press it twice in one cycle - a
        # safe-mode reset, then the plan - and writing on each press sent the cloud two
        # opposing settings objects 0.5s apart, of which it kept the reset's slots (#6607).
        #
        # The write that follows is NOT forced: the applied-payload cache in apply_settings
        # is the single source of truth for whether one is needed. deye.py forced it on the
        # press and PR #4371 (commit 3e1de759) measured 40 presses producing 36
        # byte-identical control orders over two hours on a live site.
        if str(entity_id).endswith("battery_schedule_charge_write"):
            if self._to_bool(value):
                # Predbat is now actively driving this inverter, so run() may re-apply its
                # schedule from here on (see the control_active gate there). Marked on the
                # press itself rather than on a successful write: a write that failed still
                # means Predbat owns this inverter and the next tick should retry (_reconcile_control
                # keeps the press pending until its write succeeds, so read-only does not stop the retry).
                self.control_active.add(sn)
                self.write_pending.add(sn)
            return
        self.update_local_schedule(sn, entity_id, value)
        await self.publish_schedule_settings_ha(sn)

    @writes
    async def select_event(self, entity_id, value):
        """Handle a select entity change."""
        await self._handle_control_event(entity_id, value)

    @writes
    async def number_event(self, entity_id, value):
        """Handle a number entity change."""
        await self._handle_control_event(entity_id, value)

    @writes
    async def switch_event(self, entity_id, service):
        """Handle a switch entity service call."""
        await self._handle_control_event(entity_id, service)

    async def load_cache(self, name):
        """Load one cache file, returning {} when absent or unreadable.

        Also flags an in-progress restore_state() attempt as incomplete via
        _restore_had_error when a REAL failure is caught here — see restore_state for why.
        self.storage being None is checked first and returns silently, with no warning and
        no _restore_had_error: it means there is simply no Storage component configured (the
        normal state for a standalone CLI run, see mock_base.py), which is a permanent,
        by-design condition rather than a transient fault worth retrying or warning about.
        """
        if self.storage is None:
            return {}
        try:
            data = await self.storage.load(SUNSYNK_STORAGE_MODULE, name)
        except Exception as error:
            self.log(f"Warn: Sunsynk could not load cache {name}: {error}")
            self._restore_had_error = True
            return {}
        return data if isinstance(data, dict) else {}

    async def save_cache(self, name, data):
        """Save one cache file, tolerating a storage failure.

        Silently does nothing when self.storage is None (no Storage component configured,
        the normal state for a standalone CLI run) - there is nothing to warn about, only
        a REAL save failure below is worth logging.
        """
        if self.storage is None:
            return
        try:
            await self.storage.save(SUNSYNK_STORAGE_MODULE, name, data)
        except Exception as error:
            self.log(f"Warn: Sunsynk could not save cache {name}: {error}")

    async def age_cache(self, name):
        """Return the age in minutes of one cache file, or None when unavailable.

        Fails soft exactly like load_cache/save_cache: storage being absent (self.storage
        is None, the normal state for a standalone CLI run), raising, or the entry never
        having been written are all reported as None rather than propagating. Storage being
        absent is a permanent, by-design condition, not a fault, so it returns silently and
        leaves _restore_had_error untouched - unlike a REAL failure below, which still warns
        and still flags _restore_had_error so a transient storage outage is retried on a
        later call rather than being silently marked done with nothing restored.
        """
        if self.storage is None:
            return None
        try:
            return await self.storage.age(SUNSYNK_STORAGE_MODULE, name)
        except Exception as error:
            self.log(f"Warn: Sunsynk could not read cache age for {name}: {error}")
            self._restore_had_error = True
            return None

    async def save_static(self):
        """Persist discovery results, which change only when the hardware does."""
        await self.save_cache(SUNSYNK_CACHE_STATIC, {"device_list": self.device_list, "device_detail": self.device_detail, "device_roles": self.device_roles})

    async def save_config(self):
        """Persist the last-read settings object, the baseline for read-modify-write."""
        await self.save_cache(SUNSYNK_CACHE_CONFIG, {"device_settings": self.device_settings})

    async def save_ratings(self):
        """Persist derived ratings so automatic_config can map args at startup."""
        await self.save_cache(SUNSYNK_CACHE_RATINGS, {"device_rated_power": self.device_rated_power, "bms_charge_limit_max": self.bms_charge_limit_max})

    async def save_battery_energy(self):
        """Persist parallel groups' battery energy today, so a restart does not zero the day."""
        await self.save_cache(SUNSYNK_CACHE_BATTERY_ENERGY, {"battery_energy": self.battery_energy})

    async def save_grid_energy(self):
        """Persist the CT-integrated grid energy today, so a restart neither zeroes the day nor falls back to etodayTo."""
        await self.save_cache(SUNSYNK_CACHE_GRID_ENERGY, {"grid_energy": self.grid_energy})

    async def save_control(self):
        """Persist the payload and ownership caches separately.

        The payload cache is a short-lived write-detection cache; control_active is a separate
        ownership flag that survives longer so _reconcile_control() can resume automatic
        re-application after a restart or outage.
        """
        await self.save_cache(SUNSYNK_CACHE_APPLIED_PAYLOAD, {"applied_payload": self.applied_payload})
        await self.save_cache(SUNSYNK_CACHE_CONTROL, {"control_active": sorted(self.control_active)})

    async def restore_state(self):
        """Restore cached state at startup and seed each tier's clock from its file age.

        Telemetry is deliberately not cached: the live tier polls every few minutes, Home
        Assistant already retains the last published value of every entity, and
        publish_data only writes a sensor when it has a value — so a failed poll leaves
        the previous reading in place rather than overwriting it.

        _cache_restored is set only once this attempt has completed with no storage error,
        not on entry. Every storage access below already fails soft via load_cache/
        age_cache (they return {}/None rather than raising), so self.storage being None —
        the normal state for a standalone CLI run — or a backend that raises on every call
        cannot crash this method. But marking the guard unconditionally on entry would
        still lock cache restoration out for the life of the process after a single bad
        tick, since the guard is checked before any work happens and nothing would ever
        clear it again. _restore_had_error tracks whether load_cache/age_cache actually hit
        a storage failure during THIS attempt (as opposed to a cache simply not existing
        yet, which is not an error), and the guard is only set when they did not — so a
        later call, once storage recovers, tries again rather than silently doing nothing
        forever. A successful attempt still sets the guard unconditionally, so restore can
        never run twice and clobber live state with stale cached state.
        """
        if self._cache_restored:
            return
        self._restore_had_error = False

        static = await self.load_cache(SUNSYNK_CACHE_STATIC)
        if static:
            self.device_list = static.get("device_list", []) or []
            self.device_detail = static.get("device_detail", {}) or {}
            self.device_roles = static.get("device_roles", {}) or {}
            age = await self.age_cache(SUNSYNK_CACHE_STATIC)
            # A cache written before parallel roles were recorded cannot say which units are
            # slaves, so it is left stale and discovery re-runs on the first tick.
            if age is not None and "device_roles" in static:
                self.mark_refreshed("static", age)

        config = await self.load_cache(SUNSYNK_CACHE_CONFIG)
        if config:
            self.device_settings = config.get("device_settings", {}) or {}
            age = await self.age_cache(SUNSYNK_CACHE_CONFIG)
            if age is not None:
                self.mark_refreshed("config", age)

        ratings = await self.load_cache(SUNSYNK_CACHE_RATINGS)
        if ratings:
            self.device_rated_power = ratings.get("device_rated_power", {}) or {}
            self.bms_charge_limit_max = ratings.get("bms_charge_limit_max", {}) or {}

        # Kept whatever its age: each total carries its own date, and a stale day reads as 0.
        energy = await self.load_cache(SUNSYNK_CACHE_BATTERY_ENERGY)
        if isinstance(energy.get("battery_energy"), dict):
            self.battery_energy = energy["battery_energy"]
        grid = await self.load_cache(SUNSYNK_CACHE_GRID_ENERGY)
        if isinstance(grid.get("grid_energy"), dict):
            self.grid_energy = grid["grid_energy"]

        await self._restore_control_state()

        if not self._restore_had_error:
            self._cache_restored = True

    async def _restore_control_state(self):
        """Restore the short-lived applied payload and longer-lived control ownership."""
        payload_age = await self.age_cache(SUNSYNK_CACHE_APPLIED_PAYLOAD)
        payload = await self.load_cache(SUNSYNK_CACHE_APPLIED_PAYLOAD)
        applied = payload.get("applied_payload", {})

        control_age = await self.age_cache(SUNSYNK_CACHE_CONTROL)
        control = await self.load_cache(SUNSYNK_CACHE_CONTROL)
        stored_active = control.get("control_active")

        # legacy applied_payload was stored in the control cache, so if the payload cache is
        # missing but the control cache has it, restore it from there.
        if "applied_payload" not in payload and "applied_payload" in control:
            legacy_payload = control["applied_payload"]
            if isinstance(legacy_payload, dict):
                applied = legacy_payload
            if payload_age is None:
                payload_age = control_age

        payload_is_fresh = payload_age is not None and payload_age <= SUNSYNK_RESTORE_MAX_CONTROL
        self.applied_payload = applied if payload_is_fresh and isinstance(applied, dict) else {}
        if payload_age is not None and not payload_is_fresh:
            self.log(f"Info: Sunsynk control payload cache is {payload_age:.1f} minutes old (limit {SUNSYNK_RESTORE_MAX_CONTROL}), forcing a rewrite")

        ownership_is_fresh = control_age is not None and control_age <= SUNSYNK_RESTORE_MAX_CONTROL_ACTIVE
        if not ownership_is_fresh:
            self.control_active = set()
            if control_age is not None:
                self.log(f"Info: Sunsynk control ownership cache is {control_age:.1f} minutes old (limit {SUNSYNK_RESTORE_MAX_CONTROL_ACTIVE}), requiring a fresh write")
        elif isinstance(stored_active, list):
            self.control_active = set(stored_active)
        elif isinstance(applied, dict):
            # Legacy caches inferred ownership from payload keys before control_active existed.
            self.control_active = set(applied)

    def tier_expired(self, tier, ttl_minutes):
        """Return True if a tier has never run or is older than its TTL."""
        last = self._tier_refreshed.get(tier)
        if last is None:
            return True
        return (time.time() - last) / 60.0 >= ttl_minutes

    def mark_refreshed(self, tier, age_minutes=0.0):
        """Record that a tier just refreshed, or seed its clock from a cache age."""
        self._tier_refreshed[tier] = time.time() - (age_minutes * 60.0)

    async def automatic_config(self):
        """Hand the Sunsynk inverters to the discovery coordinator, which configures them from build_discovery()'s records.

        Sunsynk writes no inverter binding itself: it opts in with _automatic_options(), and the coordinator binds what
        each driven inverter's record names (a parallel group as one, on its master) into a slot after any configured by
        hand. The records bind an energy total only when every driven inverter reports it, and a rating per inverter: one
        that reports none falls back to the user's value at its slot. sunsynk_automatic_ignore_pv leaves pv_today and
        pv_power to apps.yaml, and a battery_size_power apps.yaml gives is kept, as before. The lines the previous
        configuration logged for what it could not bind are logged once, on opting in.

        Returns True once opted in, so run() stops asking; an inverter found later is configured from that later report.
        False with automatic off; with no inverter Predbat can drive (one Warn, and run() then reports the component as
        failing); or with no coordinator (one Warn). Never raises.
        """
        if not self.automatic:
            return False
        if not self.inverter_list:
            if not self.automatic_no_inverter_warned:
                self.automatic_no_inverter_warned = True
                self.log("Warn: Sunsynk: automatic configuration found no inverter Predbat can drive")
            return False
        options = self._automatic_options()
        if self.allow_automatic_config(**options):
            self.automatic_options_sent = options
            self._legacy_bindings(log=self.log)
            self.log("Sunsynk: discovery configures the inverters from this component's report")
            # The coordinator configures args when it has this component's report; file it now rather than at the next cycle
            self.refresh_discovery()
            return True
        if not self.automatic_unavailable_warned:
            self.automatic_unavailable_warned = True
            self.log("Warn: Sunsynk: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured")
        return False

    def _counters_every_device_reports(self):
        """The SUNSYNK_ENERGY totals every driven inverter has reported (its sticky _discovery_sensor_bindings()), in SUNSYNK_ENERGY order.

        The records bind a total only when every driven inverter has it: the coordinator sums the inverters' totals, so
        one bound for some inverters only would be a partial total that under-counts the load history (maintainer, 7 Dec
        2026). battery_charge_today and battery_discharge_today are not summed settings, but follow the same rule, as
        the previous configuration did.
        """
        driven = self.inverter_list
        if not driven:
            return []
        bound = [set(self._discovery_sensor_bindings(sn)) for sn in driven]
        return [leaf for leaf in SUNSYNK_ENERGY if all(leaf in settings for settings in bound)]

    def _automatic_options(self):
        """The options Sunsynk opts in to the discovery coordinator with, as allow_automatic_config() keywords.

        skip_settings holds pv_today and pv_power under sunsynk_automatic_ignore_pv, and every energy total not every
        driven inverter reports: the records bind such a total for no inverter, and a skipped setting is left as args
        hold it - the user's own value - where an unbound summed setting would otherwise be cleared and leave Predbat with
        no load data. keep_user_settings keeps an apps.yaml battery_size_power, as the previous configuration bound it
        with overwrite=False (soc_max_fallback was too, but is reported tuning, kept already).

        A total also stays skipped until every record of the report the coordinator holds binds it: a pass runs on that
        report, so one that failed to build must not have the total's skip lifted. _discovery_report is that report; with
        none filed yet by this instance the coordinator may hold the previous one's (a restart), so no skip is lifted.
        """
        skip = {"pv_today", "pv_power"} if self.automatic_ignore_pv else set()
        complete = self._counters_every_device_reports()
        skip |= {leaf for leaf in SUNSYNK_ENERGY if leaf not in complete}
        if self._discovery_report is None:
            skip |= set((self.automatic_options_sent or {}).get("skip_settings", ()))
        else:
            records = self._discovery_report.get("inverters") or []
            skip |= {leaf for leaf in SUNSYNK_ENERGY if not all(leaf in (record.get("entities") or {}) for record in records)}
        return {"skip_settings": self._skip_order(skip), "keep_user_settings": SUNSYNK_KEEP_USER_SETTINGS}

    @staticmethod
    def _skip_order(skip):
        """skip_settings as a tuple in one fixed order (pv_today, pv_power, then the other energy totals), so equal sets compare equal."""
        order = ["pv_today", "pv_power"] + [leaf for leaf in SUNSYNK_ENERGY if leaf != "pv_today"]
        return tuple(setting for setting in order if setting in skip)

    def _refresh_automatic_options(self, before_report=False):
        """Once opted in, send the coordinator new options when they have changed (an energy total joining or leaving skip_settings).

        run() calls it twice around refresh_discovery(), as Growatt does. Before the report (before_report) it only adds
        skips: a report that stops binding a total never reaches the coordinator before the total is skipped. After the
        report it sends the options as they are, so a skip is removed only once the report that binds the total is
        filed: removed first, Coordinator.allow_automatic() would run a pass on the previous report, which binds the
        total for no inverter, and delete the user's total in between.

        Before opting in there is nothing to do, except after this component is restarted: the coordinator keeps the
        previous instance's opt-in, so its skips are taken over first, or the first report, which binds no total yet,
        would clear them all (#6899).
        """
        if self.automatic_options_sent is None:
            held = self.held_skip_settings()
            if held is None:
                return
            self.automatic_options_sent = {"skip_settings": self._skip_order(held), "keep_user_settings": SUNSYNK_KEEP_USER_SETTINGS}
        options = self._automatic_options()
        if before_report:
            options = dict(options, skip_settings=self._skip_order(set(options["skip_settings"]) | set(self.automatic_options_sent["skip_settings"])))
        if options != self.automatic_options_sent:
            if self.allow_automatic_config(**options):
                self.automatic_options_sent = options

    def _legacy_bindings(self, log=None):
        """The previous automatic configuration as {setting: value}: what automatic_config() bound with set_arg_auto, one entry per driven inverter.

        Pure: it writes nothing. {} with no inverter Predbat can drive. An energy total and each rating were bound only
        when every driven inverter reported it; soc_max_fallback and battery_size_power were bound with overwrite=False.
        With log (a callable) it logs the lines the previous automatic_config() logged for what it could not bind.
        """
        log = log if callable(log) else (lambda message: None)
        driven = self.inverter_list
        devices = [sn.lower() for sn in driven]
        if not devices:
            return {}
        bindings = {"inverter_type": ["SunsynkCloud" for _ in devices], "num_inverters": len(devices)}
        for arg, leaf in (("soc_percent", "soc"), ("battery_power", "battery_power"), ("grid_power", "grid_power")):
            bindings[arg] = [self._sensor_name(sn, leaf) for sn in devices]
        # All three False: publish_data already emits Predbat's conventions (grid negative on import, battery positive
        # on discharge, load positive), so the flags are claimed rather than inherited from another component's
        for flag in ("grid_power_invert", "battery_power_invert", "load_power_invert"):
            bindings[flag] = [False for _ in devices]
        bindings["load_power"] = [self._sensor_name(sn, "load_power") for sn in devices]
        bindings["battery_temperature"] = [self._sensor_name(sn, "temperature") for sn in devices]
        if not self.automatic_ignore_pv:
            bindings["pv_power"] = [self._sensor_name(sn, "pv_power") for sn in devices]
        for leaf in SUNSYNK_ENERGY:
            if leaf == "pv_today" and self.automatic_ignore_pv:
                continue
            if all(leaf in self.group_energy(sn) for sn in driven):
                bindings[leaf] = [self._sensor_name(sn, leaf) for sn in devices]
            else:
                log(f"Warn: Sunsynk not every inverter reports {leaf}, it must be set manually in apps.yaml")
        # The capacity was bound as soc_max_fallback, never as soc_max: Sunsynk's "capacity" is the Batt Capacity
        # setting typed in at commissioning, not measured, so an apps.yaml soc_max wins and Predbat's estimate replaces it
        if all(self.battery_capacity(sn) > 0 for sn in driven):
            bindings["soc_max_fallback"] = [self._sensor_name(sn, "battery_capacity") for sn in devices]
        else:
            log("Warn: Sunsynk no battery capacity available for every inverter, Predbat will estimate the battery size from charge history - set soc_max manually in apps.yaml to use a known size")
        if all(self.battery_power_bms(sn) is not None for sn in driven):
            bindings["battery_size_power"] = [self._sensor_name(sn, "battery_power_bms") for sn in devices]
        else:
            log("Warn: Sunsynk not every inverter reports BMS current and voltage, so the battery size is estimated from battery_power, which can read several percent high - set soc_max manually in apps.yaml to use a known size")
        if all(self.battery_rate_max(sn) > 0 for sn in driven):
            bindings["battery_rate_max"] = [self._sensor_name(sn, "battery_rate_max") for sn in devices]
        else:
            log("Warn: Sunsynk no battery charge-current limit available, battery_rate_max must be set manually in apps.yaml")
        if all(self.inverter_limit(sn) > 0 for sn in driven):
            bindings["inverter_limit"] = [self._sensor_name(sn, "inverter_limit") for sn in devices]
        else:
            log("Warn: Sunsynk no ratePower reported, inverter_limit must be set manually in apps.yaml")
        # pvMaxLimit is the export cap despite its "Inverter Power Limiter" label in the app (SUNSYNK_EXPORT_LIMIT_FIELD)
        if all(self.export_limit(sn) > 0 for sn in driven):
            bindings["export_limit"] = [self._sensor_name(sn, "export_limit") for sn in devices]
        else:
            log("Warn: Sunsynk no export power limit available, export_limit must be set manually in apps.yaml")
        if all(self.battery_reserve_min(sn) > 0 for sn in driven):
            bindings["battery_min_soc"] = [self._sensor_name(sn, "battery_reserve_min") for sn in devices]
        controls = (
            ("reserve", "number", "battery_schedule_reserve"),
            ("charge_start_time", "select", "battery_schedule_charge_start_time"),
            ("charge_end_time", "select", "battery_schedule_charge_end_time"),
            ("charge_limit", "number", "battery_schedule_charge_soc"),
            ("charge_rate", "number", "battery_schedule_charge_power"),
            ("scheduled_charge_enable", "switch", "battery_schedule_charge_enable"),
            ("discharge_start_time", "select", "battery_schedule_export_start_time"),
            ("discharge_end_time", "select", "battery_schedule_export_end_time"),
            ("discharge_target_soc", "number", "battery_schedule_export_soc"),
            ("discharge_rate", "number", "battery_schedule_export_power"),
            ("scheduled_discharge_enable", "switch", "battery_schedule_export_enable"),
            ("schedule_write_button", "switch", "battery_schedule_charge_write"),
        )
        for arg, domain, leaf in controls:
            bindings[arg] = [self._control_name(domain, sn, leaf) for sn in devices]
        return bindings

    def check_automatic_config(self, slots):
        """Compare _legacy_bindings() with live args for the slots discovery gave the inverters; log and return one line per difference.

        Called by the coordinator after a configure pass that wrote one of this component's slots. Legacy entry i is the
        i-th driven inverter, found in discovery_slot_map() by its device_id (slots, the coordinator's per-record list,
        is accepted for the interface and not needed). An inverter with no slot that is not on standby is one Warn line.
        Per-inverter settings are compared at that slot, the invert flags as bools; num_inverters not at all, as
        hand-configured slots now keep their place. Only what the previous configuration bound is compared, so a rating
        now bound for the inverters that report it is not. A summed setting is compared by content. Where apps.yaml gives
        a slot a value for a setting whose user value wins (SUNSYNK_KEEP_USER_SETTINGS and the reported tuning) it is one
        Info line, not compared. A slot configured by hand as a Sunsynk inverter is a Warn (_check_manual_sunsynk_slots()).
        With no Warn it logs once that the two match.

        Threading contract, as Solis's: synchronous, no I/O, takes no lock of its own, never calls refresh_discovery()
        or allow_automatic_config(), changes no configuration and no health, and never raises - a failure is one Info
        line and gives []. Each distinct line is logged once per process.
        """
        try:
            return self._check_automatic_config()
        except Exception as e:
            self._log_check_once("Info: Sunsynk: could not compare the discovery configuration with the previous automatic configuration: {}".format(e))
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

    def _check_manual_sunsynk_slots(self, warnings, discovered, args):
        """Warn about each slot configured by hand as a Sunsynk inverter beside the inverters discovery configures.

        A hand-written slot whose entities name an inverter's serial - the previous automatic configuration saved into
        apps.yaml, say - is taken over by discovery (bindings._matches()), so a slot still here names none: typically one
        left over from the Home Assistant Sunsynk template (templates/sunsynk.yaml, inverter_type SK), whose entities
        name no serial. It may still be the same inverter, counted twice and driven twice until it is removed from
        apps.yaml; the previous automatic configuration overwrote it. Never taken over (maintainer, 8 Dec 2026). Keep this
        warning when the rest of the checker is retired.
        """
        types = args.get("inverter_type")
        for slot, inverter_type in enumerate(types if isinstance(types, (list, tuple)) else [types]):
            if slot not in discovered and isinstance(inverter_type, str) and inverter_type.strip().lower() in {name.lower() for name in SUNSYNK_INVERTER_TYPES}:
                self._warn_check(
                    warnings,
                    "Warn: Sunsynk: inverter slot {} is configured by hand as {} beside the Sunsynk inverter(s) discovery configures - if it is the same inverter, remove that slot from apps.yaml, or it is counted and driven twice".format(
                        slot, inverter_type
                    ),
                )

    def _user_value(self, setting, slot):
        """The apps.yaml value the coordinator keeps for setting at slot, or None.

        A single value is the user's for every slot for a kept setting, but inverter 0's only for reported tuning
        (bindings.WRITTEN_TUNING), as the coordinator decides it.
        """
        value = self.apps_yaml_value(setting)
        if value is not None and not isinstance(value, (list, tuple)):
            return value if setting not in WRITTEN_TUNING or slot == 0 else None
        return slot_value(value, slot)

    def _check_automatic_config(self):
        """The body of check_automatic_config(), which catches anything it raises."""
        legacy = self._legacy_bindings()
        if not legacy:
            return []
        slot_of = self.discovery_slot_map()
        standby = {entry.get("device_id") for entry in self.discovery_standby()}
        args = self.base.args
        warnings = []
        slots = {}
        for index, sn in enumerate(self.inverter_list):
            device_id = "sunsynk:{}".format(sn)
            if device_id in slot_of:
                slots[index] = slot_of[device_id]
            elif device_id not in standby:
                self._warn_check(warnings, "Warn: Sunsynk: discovery gave inverter {} no slot, the previous automatic configuration would configure it".format(sn))
        if slots:
            self._check_manual_sunsynk_slots(warnings, set(slot_of.values()), args)

        user_wins = set(SUNSYNK_KEEP_USER_SETTINGS) | set(WRITTEN_TUNING)
        for setting, value in legacy.items():
            if setting == "num_inverters":
                continue
            live = args.get(setting)
            if setting in SUMMED_SETTINGS:
                live_list = list(live) if isinstance(live, (list, tuple)) else ([] if live is None else [live])
                counted = [entry for entry in value if isinstance(entry, str)]
                missing = [entry for entry in counted if entry not in live_list]
                if missing:
                    self._warn_check(warnings, "Warn: Sunsynk: discovery set {} to {}, the previous automatic configuration would also count {}".format(setting, live_list, missing))
                for entry in sorted({entry for entry in counted if live_list.count(entry) > 1}):
                    self._warn_check(warnings, "Warn: Sunsynk: discovery lists {} {} times in {} - counted twice".format(entry, live_list.count(entry), setting))
                continue
            single = self.apps_yaml_value(setting)
            for index, slot in sorted(slots.items()):
                expected = slot_value(value, index)
                actual = slot_value(live, slot)
                if setting == "soc_max_fallback" and single is not None and not isinstance(single, (list, tuple)):
                    # Reported tuning bound with overwrite=False: the previous configuration kept a single apps.yaml value whole,
                    # for every inverter, where the coordinator gives it to inverter 0 only (a kept setting's single value is every slot's)
                    expected = single
                if setting in user_wins:
                    user = self._user_value(setting, slot)
                    if user is not None:
                        self._log_check_once("Info: Sunsynk: {}[{}] keeps your apps.yaml value {}, as the previous automatic configuration did".format(setting, slot, user))
                        continue
                if setting in INVERT_SETTINGS:
                    expected, actual = str(expected).lower() == "true", str(actual).lower() == "true"
                if actual != expected:
                    self._warn_check(warnings, "Warn: Sunsynk: discovery set {}[{}] to {}, the previous automatic configuration would set {}".format(setting, slot, actual, expected))

        if not warnings:
            self._log_check_once("Sunsynk: discovery configuration matches the previous automatic configuration")
        return warnings

    def _discovery_ratings(self, sn):
        """The figures one inverter reports about itself, keyed by Predbat setting name in Predbat's units.

        Only figures the device reports go here (spec D14). inverter_limit is the hardware rating
        (ratePower, W). export_limit and import_limit are the configured grid caps exactly as set -
        pvMaxLimit and importPower, W - never bounded by the rating: export_limit() is the lower of
        pvMaxLimit and the rating, which conflates two limits (spec D1), so it is not used here.
        battery_min_soc is the inverter's own floor (batteryLowCap, %).

        soc_max is deliberately NOT a rating: Sunsynk reports amp-hours, and battery_capacity() turns
        them into kWh with a pack voltage Predbat infers from chargeVolt or the user sets
        (sunsynk_battery_nominal_voltage). A derived or user-overridden figure is an entity only (D14),
        so soc_max_fallback appears in entities, bound to the battery_capacity sensor - soc_max itself is
        never bound, see automatic_config(). The Ah the battery
        endpoint returned is reported as the descriptive battery_capacity_ah. That endpoint is re-read
        every poll and can omit the field, so the last Ah seen is kept (_discovery_battery_ratings)
        rather than thinning the report on a partial poll; nothing is reported for an inverter whose
        battery fields have never been seen.

        A figure that is not known (0) is left out rather than reported as 0.
        """
        ratings = {}
        rated_w = self.inverter_limit(sn)
        if rated_w > 0:
            ratings["inverter_limit"] = rated_w
        settings = self.device_settings.get(sn, {})
        # pvMaxLimit is per unit, so a parallel group's configured cap is its members' total.
        export_caps = [self._as_float(self.device_settings.get(member, {}).get(SUNSYNK_EXPORT_LIMIT_FIELD)) for member in self._group_members(sn)]
        if all(cap > 0 for cap in export_caps):
            ratings["export_limit"] = sum(export_caps)
        import_cap = self._as_float(settings.get(SUNSYNK_IMPORT_LIMIT_FIELD))
        if import_cap > 0:
            ratings["import_limit"] = import_cap
        floor = self.battery_reserve_min(sn)
        if floor > 0:
            ratings["battery_min_soc"] = floor
        capacity_ah = self._as_float(self.device_values.get(sn, {}).get(SUNSYNK_CAPACITY_AH_FIELD))
        if capacity_ah > 0:
            self._discovery_battery_ratings[sn] = {"battery_capacity_ah": capacity_ah}
        ratings.update(self._discovery_battery_ratings.get(sn, {}))
        return ratings

    def _discovery_sensor_bindings(self, sn):
        """The sensor-backed settings automatic_config() binds only once a value is reported: {setting: (sensor leaf, unit)}.

        The previous automatic configuration bound each of these only when every inverter reported the value,
        using the accessor named beside it here. A record describes its own device (spec D10), so this is
        the per-device half of that test: the ratings stay per inverter, and _discovery_entities() applies
        the fleet rule to the energy totals only (_counters_every_device_reports()).
        automatic_ignore_pv does not remove pv_today either - that is the user's opt-out, which the
        coordinator applies (D11).

        Once reported, a binding is kept (_discovery_sensors). publish_data() skips a sensor whose value
        a poll did not bring, so Home Assistant keeps its last state and the binding stays good;
        dropping it would thin the report on a partial poll and restore it on the next.
        """
        seen = self._discovery_sensors.setdefault(sn, set())
        candidates = {
            "soc_max_fallback": ("battery_capacity", "kWh", self.battery_capacity(sn) > 0),
            "battery_size_power": ("battery_power_bms", "W", self.battery_power_bms(sn) is not None),
            "battery_rate_max": ("battery_rate_max", "W", self.battery_rate_max(sn) > 0),
            "inverter_limit": ("inverter_limit", "W", self.inverter_limit(sn) > 0),
            # This sensor's state is export_limit(), the lower of pvMaxLimit and the rating - that is the
            # binding automatic_config() makes, recorded as it is. The export_limit RATING is the raw
            # pvMaxLimit (_discovery_ratings, spec D1), so the two can legitimately differ.
            "export_limit": ("export_limit", "W", self.export_limit(sn) > 0),
            "battery_min_soc": ("battery_reserve_min", "%", self.battery_reserve_min(sn) > 0),
        }
        for leaf in SUNSYNK_ENERGY:
            candidates[leaf] = (leaf, "kWh", leaf in self.group_energy(sn))
        bindings = {}
        for setting, (leaf, unit, reported) in candidates.items():
            if reported:
                seen.add(setting)
            if setting in seen:
                bindings[setting] = (leaf, unit)
        return bindings

    def _discovery_entities(self, sn, counters):
        """Every setting the record binds for one inverter, as discovery entity descriptors.

        counters is _counters_every_device_reports(): an energy total is bound only when every driven inverter has
        reported it (the fleet rule the coordinator cannot apply to a summed total), while ratings stay per inverter.

        Entity ids come from the same _sensor_name()/_control_name() calls automatic_config() makes, so
        the two cannot drift; tests/test_sunsynk_config.py checks they agree both ways. Sensors are read
        (access "r"); the schedule controls, the reserve and the write button are written ("rw"). The
        schedule selects carry HH:MM:SS, the format publish_schedule_settings_ha() publishes and
        inverter.py expects of them. No descriptor carries invert: publish_data() already emits
        Predbat's sign conventions, which is why automatic_config() sets every *_power_invert False,
        and a missing invert means False.

        pv_power is bound whatever automatic_ignore_pv says: the record describes the device, and the
        user's opt-out is applied by whoever configures from it (spec D11).
        """

        def sensor(leaf, unit):
            """A read-only binding to one of this inverter's published sensors."""
            return {"entity_id": self._sensor_name(sn, leaf), "access": "r", "unit": unit}

        def control(domain, leaf, **fields):
            """A binding to one of the schedule control entities Predbat writes."""
            return {"entity_id": self._control_name(domain, sn, leaf), "access": "rw", "domain": domain, **fields}

        entities = {
            "soc_percent": sensor("soc", "%"),
            "battery_power": sensor("battery_power", "W"),
            "grid_power": sensor("grid_power", "W"),
            "load_power": sensor("load_power", "W"),
            "battery_temperature": sensor("temperature", "°C"),
            "reserve": control("number", "battery_schedule_reserve", unit="%"),
            "charge_start_time": control("select", "battery_schedule_charge_start_time", format="HH:MM:SS"),
            "charge_end_time": control("select", "battery_schedule_charge_end_time", format="HH:MM:SS"),
            "charge_limit": control("number", "battery_schedule_charge_soc", unit="%"),
            "charge_rate": control("number", "battery_schedule_charge_power", unit="W"),
            "scheduled_charge_enable": control("switch", "battery_schedule_charge_enable"),
            "discharge_start_time": control("select", "battery_schedule_export_start_time", format="HH:MM:SS"),
            "discharge_end_time": control("select", "battery_schedule_export_end_time", format="HH:MM:SS"),
            "discharge_target_soc": control("number", "battery_schedule_export_soc", unit="%"),
            "discharge_rate": control("number", "battery_schedule_export_power", unit="W"),
            "scheduled_discharge_enable": control("switch", "battery_schedule_export_enable"),
            "schedule_write_button": control("switch", "battery_schedule_charge_write"),
            "pv_power": sensor("pv_power", "W"),
        }
        for setting, (leaf, unit) in self._discovery_sensor_bindings(sn).items():
            if setting in SUNSYNK_ENERGY and setting not in counters:
                continue
            entities[setting] = sensor(leaf, unit)
        return entities

    def build_discovery(self):
        """
        Describe the discovered Sunsynk inverters for the discovery catalogue.

        Reads only state the component already holds - device_list, the telemetry, settings and the
        rating, capacity and export-limit accessors - so this adds no API calls and cannot change what
        Sunsynk does. Reporting is independent of self.automatic.

        Discovery applies no device-type filter and automatic_config() registers every serial as
        "SunsynkCloud" with no further test, binding PV and battery entities for each. Nothing
        Sunsynk returns tells a PV-only unit from a hybrid, so neither can this: every record
        carries inverter_type "SunsynkCloud" and functions solar and battery, mirroring
        automatic_config() as the source of truth. The only units left out are parallel slaves,
        exactly as automatic_config() leaves them out (see inverter_list).

        Each record carries SUNSYNK_CAPABILITIES, the entities automatic_config() binds for that
        inverter (_discovery_entities) and its ratings under Predbat's setting names
        (_discovery_ratings). Together they rebuild the SunsynkCloud INVERTER_DEF row
        (coordinator.inverter_definition()), which tests/test_sunsynk_config.py proves.

        A parallel group is one record, on its master, listing every member in serials; its slaves
        get no record of their own, as automatic_config() registers none for them.

        Deliberately not reported: model, firmware and any station ID - none is held. Sunsynk's
        plant id is used only to pair a group's members.

        Returns None when no inverter has been discovered yet.
        """
        if not self.device_list:
            return None

        inverters = []
        counters = self._counters_every_device_reports()
        for sn in self.inverter_list:
            members = self._group_members(sn)
            inverters.append(
                inverter_record(
                    "sunsynk:{}".format(sn),
                    connection="cloud",
                    inverter_type="SunsynkCloud",
                    composition="direct",
                    serials=members if len(members) > 1 else None,
                    functions=["solar", "battery"],
                    capabilities=dict(SUNSYNK_CAPABILITIES),
                    hardware_ids={"serial": sn},
                    ratings=self._discovery_ratings(sn),
                    entities=self._discovery_entities(sn, counters),
                )
            )

        return {"automatic": self.automatic, "inverters": inverters}

    async def refresh_static(self):
        """Re-discover inverters and refresh their static detail. Returns True if discovery worked.

        get_device_list() overwrites device_list with whatever discovery returned, which was
        harmless while discovery only ran at startup — but this tier re-runs every 8 hours in
        a long-lived process, and one transient failure must not take a working component
        down until the next success. Assigning the empty result and then marking the tier
        fresh and saving would additionally write {'device_list': []} to disk and stamp it
        fresh, so a restart would restore nothing and skip re-discovery for a full TTL.
        Absence of a result is not a result (deye.py refuses exactly this).

        The warning distinguishes "the account really has none" from "the discovery call
        itself failed" using get_device_list()'s discovery_ok flag (Fix 3) - both used to
        read identically ("discovery returned no inverters"), which is misleading during a
        genuine outage: the account has not changed, the API just could not be reached.
        """
        previous_devices = self.device_list
        await self.get_device_list()
        if not self.device_list:
            if previous_devices:
                self.device_list = previous_devices
                reason = "returned no inverters" if self.discovery_ok else "could not be reached"
                self.log(f"Warn: Sunsynk discovery {reason}, keeping the {len(previous_devices)} already known")
            # Neither marked nor saved either way: an empty discovery must be retried on the
            # next tick, not cached and then left alone for the next eight hours.
            return False
        for sn in self.device_list:
            try:
                await self.fetch_device_detail(sn)
            except Exception as error:
                self.log(f"Warn: Sunsynk inverter detail failed for {sn}: {error}")
        self.mark_refreshed("static")
        await self.save_static()
        await self.save_ratings()
        return True

    async def refresh_config(self):
        """Re-read the settings object for every inverter, logging any change made outside Predbat.

        Captures each inverter's previous baseline BEFORE the read: apply_settings only
        re-reads on a genuine plan change, so this poll is where nearly every externally
        made change (the phone app, the installer) is first observed, and fetch_settings
        overwrites device_settings[sn] in place - after the call there would be nothing
        left to compare against. The design spec names this logging as the mitigation for
        the read-modify-write race with other clients that a single whole-object write
        endpoint cannot otherwise avoid.

        Returns True when at least one inverter's read succeeded. The cache is only re-saved
        in that case (mirrors deye.py's refresh_config), so a tick where every read fails does not
        re-stamp a days-stale on-disk cache as fresh - which would otherwise make
        restore_state skip the config tier for a full TTL after a restart while running
        on stale settings.
        """
        got_any = False
        for sn in self.device_list:
            previous = dict(self.device_settings.get(sn, {}))
            try:
                settings = await self.fetch_settings(sn)
            except Exception as error:
                # One inverter's read raising must not cost the others theirs, nor abort
                # the rest of the tick (publishing, the success timestamp).
                self.log(f"Warn: Sunsynk settings read failed for {sn}: {error}")
                continue
            if settings:
                got_any = True
            if sn not in self.inverter_list:
                # A parallel slave takes its settings from its master and Predbat never writes
                # to it, so its changes are the master's echoing through, not someone else's.
                continue
            if settings:
                self.note_external_change(sn, previous, settings)
            # Track whether the inverter has caught up with the last write. Latency of a
            # few minutes is normal; persistent divergence is worth surfacing.
            self.note_settle(sn, settings)
        self.mark_refreshed("config")
        if got_any:
            await self.save_config()
        return got_any

    async def refresh_live(self):
        """Poll telemetry for every inverter, reporting whether anything came back.

        The tier clock is only started when a poll actually succeeded. Marking it
        unconditionally would defeat run()'s first-cycle telemetry check: the retry after a
        deferred startup would find the tier "fresh", skip the poll entirely and then run
        automatic_config() with no telemetry after all — the very thing that check exists
        to prevent. Mirrors deye.py's refresh_live.
        """
        got_any = False
        polled = set()
        for sn in self.device_list:
            try:
                if await self.fetch_device_data(sn):
                    got_any = True
                    polled.add(sn)
            except Exception as error:
                self.log(f"Warn: Sunsynk telemetry poll failed for {sn}: {error}")
        # A parallel group's battery energy is integrated from its BMS power, from fresh readings only.
        now = self.now_utc_exact
        integrated = False
        for master in self.parallel_groups():
            power = self.group_values(master).get("battery_power")
            if master in polled and power is not None:
                self._integrate_group_battery(master, power, now)
                integrated = True
        if integrated:
            await self.save_battery_energy()
        # Each driven inverter's daily export is integrated from the site's CT (GH#6542).
        if any([self._integrate_grid_ct(sn, polled, now) for sn in self.inverter_list if sn in polled]):
            await self.save_grid_energy()
        # Track each unit's highest BMS charge limit; it is saved with the ratings it feeds.
        if any([self._note_bms_charge_limit(sn, now) for sn in polled]):
            await self.save_ratings()
        if got_any:
            self.mark_refreshed("live")
        return got_any

    async def run(self, seconds, first):
        """Main component tick: refresh by tier, publish, and apply any schedule change.

        Returns True on a completed cycle, False on a failure that should hold the
        component in ComponentBase's startup backoff and be retried. Deliberately
        explicit rather than falling through to Python's implicit `None`: ComponentBase
        only clears its `first` flag and moves to the normal 60-second cadence when this
        returns something truthy, so an accidental `None` here would strand the component
        in the ever-growing startup backoff (60s doubling to 128 minutes) forever, even
        though every cycle after the first was actually working.
        """
        # The Predbat.com path holds an injected token with a real expiry, so it has to be
        # refreshed before anything is polled with it - nothing else in this component ever
        # would, and an expired token then breaks every call until the process restarts.
        # Returns True immediately for the two self-hosted auth methods.
        if not await self.check_and_refresh_oauth_token():
            self.log("Warn: Sunsynk OAuth token is invalid and could not be refreshed, skipping this cycle")
            return False

        if first:
            await self.restore_state()
            if not await self.fetch_token():
                self.log("Warn: Sunsynk login failed, the component will retry on the next cycle")
                return False

        if self.tier_expired("static", SUNSYNK_TTL_STATIC) or not self.device_list:
            await self.refresh_static()
        if not self.device_list:
            self.log("Warn: Sunsynk found no inverters on this account")
            return False
        if self.tier_expired("config", SUNSYNK_TTL_CONFIG):
            await self.refresh_config()
        live_ok = True
        if self.tier_expired("live", SUNSYNK_TTL_LIVE):
            live_ok = await self.refresh_live()

        for sn in self.inverter_list:
            # Read the control entities EVERY tick, the first one included. Home Assistant
            # retains them across a Predbat restart, so on a restart they already hold the
            # live plan; seeding local_schedule from _empty_schedule() and publishing that
            # back would overwrite it (dashboard_item reaches set_state_wrapper) and cancel
            # an in-flight charge until Predbat next replanned. get_schedule_settings_ha
            # falls back to the disabled default per field, so a genuinely cold start still
            # lands on exactly _empty_schedule()'s shape.
            try:
                await self.get_schedule_settings_ha(sn)
            except Exception as error:
                self.log(f"Warn: Sunsynk schedule read failed for {sn}: {error}")
            await self._reconcile_control(sn)
            # Published every tick, not just first: this is Predbat's control surface and
            # must keep reflecting local_schedule as it changes, matching deye.py's run().
            await self.publish_schedule_settings_ha(sn)

        await self.publish_data()

        # Filed right after this cycle's publish and BEFORE `if first and not live_ok:` below:
        # that branch returns False to defer startup when the first live poll fails, and
        # automatic_config() follows it, so a report filed any later would never be filed on
        # exactly the installs whose dump most needs to say what hardware was found. (Sunsynk's
        # automatic_config() does not raise - the early return is the reason.) refresh_discovery()
        # owns the compare/retry/guard loop and never raises.
        # Growatt's order around the report: a newly incomplete energy total is skipped before the report that stops
        # binding it, and a newly complete one taken out of the skips only after the report that binds it (_refresh_automatic_options())
        self._refresh_automatic_options(before_report=True)
        self.refresh_discovery()
        self._refresh_automatic_options()

        if first and not live_ok:
            # Startup has not really succeeded without telemetry: automatic_config() runs on
            # the first cycle ALONE, so it would map only the args backed by cached ratings
            # and permanently skip soc_max, battery_rate_max and the energy args for the
            # whole session. Returning False leaves ComponentBase's `first` flag set, so the
            # entire startup path is retried on its backoff until a poll comes back.
            self.log("Warn: Sunsynk first telemetry poll returned nothing, deferring startup; it will be retried after a backoff")
            return False

        if first and self.automatic:
            # A slave's battery reading decides whether it is grouped or its own inverter, and
            # automatic_config() runs once, so it waits for every slave - a bounded number of times.
            unread = [sn for sn in self.device_list if self._unit_role(sn) == "S" and not any(field in self.device_values.get(sn, {}) for field in SUNSYNK_BMS_LINK_FIELDS)]
            if unread and self._slave_startup_waits < SUNSYNK_SLAVE_STARTUP_RETRIES:
                self._slave_startup_waits += 1
                # Clear the live clock, or the retry would find the tier fresh and not poll the slave again.
                self._tier_refreshed.pop("live", None)
                self.log(f"Warn: Sunsynk is waiting for parallel slave {', '.join(unread)} to report its battery before configuring (attempt {self._slave_startup_waits} of {SUNSYNK_SLAVE_STARTUP_RETRIES})")
                return False
            if unread:
                self.log(f"Warn: Sunsynk parallel slave {', '.join(unread)} has not reported its battery, so it is treated as sharing its master's; restart Predbat if it has a battery of its own")

        # Asked every cycle past the start-up deferrals until this component has opted in to the discovery coordinator.
        # No inverter Predbat can drive is an error (maintainer, 8 Dec 2026): the report is filed above, and returning
        # False here keeps the component unhealthy and retried.
        if self.automatic and not self.automatic_config_done:
            self.automatic_config_done = bool(await self.automatic_config())
            if not self.automatic_config_done and not self.inverter_list:
                return False
        self.update_success_timestamp()
        return True

    async def final(self):
        """Send any write still waiting for a tick, then persist state so a restart resumes without re-polling."""
        for sn in sorted(self.write_pending):
            await self._reconcile_control(sn)
        await self.save_static()
        await self.save_config()
        await self.save_ratings()
        await self.save_control()


# apps.yaml key -> the SunsynkAPI keyword it supplies. Only what is needed to authenticate
# and address one inverter; nothing else in the file is read.
APPS_YAML_CREDENTIAL_KEYS = {
    "sunsynk_username": "username",
    "sunsynk_password": "password",
    "sunsynk_key": "key",
    "sunsynk_region": "region",
    "sunsynk_auth_method": "auth_method",
    "sunsynk_token_expires_at": "token_expires_at",
    "sunsynk_token_hash": "token_hash",
    "sunsynk_inverter_sn": "inverter_sn",
}

# What OAuthMixin needs to refresh an expired oauth token: the Supabase edge function's URL and
# key, read from the environment, and the instance id, read from base.args["user_id"].
APPS_YAML_OAUTH_REFRESH_KEYS = ("supabase_url", "supabase_key", "user_id")


def load_apps_yaml_credentials(path):
    """Read Sunsynk credentials out of a real apps.yaml for the standalone CLI.

    Lets the CLI drive a real account without retyping credentials, and in particular
    without a password at all: an install using the oauth flow has only a bearer token, and
    --username/--password cannot express that. Returns a kwargs dict for SunsynkAPI, or
    raises ValueError with the reason when the file cannot supply a usable account - the
    caller is a CLI, and a precise refusal beats a half-built client failing at login.

    Only the keys in APPS_YAML_CREDENTIAL_KEYS are read, plus the oauth refresh settings in
    APPS_YAML_OAUTH_REFRESH_KEYS (returned under "oauth_refresh"), and none of their values are
    ever printed: the CLI reports the serial and the region, never the token.
    """
    try:
        with open(path, "r") as handle:
            config = yaml.safe_load(handle) or {}
    except (OSError, yaml.YAMLError) as error:
        raise ValueError(f"could not read {path}: {error}")
    if not isinstance(config, dict):
        raise ValueError(f"{path} is not a YAML mapping")
    # A real apps.yaml nests everything under pred_bat; accept a bare mapping too, so a
    # hand-trimmed file holding just the sunsynk keys works.
    config = config.get("pred_bat", config) or {}
    credentials = {name: config[key] for key, name in APPS_YAML_CREDENTIAL_KEYS.items() if config.get(key) not in (None, "")}

    serials = credentials.get("inverter_sn")
    if not serials:
        raise ValueError(f"{path} has no sunsynk_inverter_sn, so there is no inverter to address")
    credentials["inverter_sn"] = [str(serial) for serial in (serials if isinstance(serials, list) else [serials])]
    if credentials.get("token_expires_at") is not None:
        # yaml parses an ISO timestamp into a datetime; _parse_expiry wants the string back.
        credentials["token_expires_at"] = str(credentials["token_expires_at"])
    refresh = {key: str(config[key]) for key in APPS_YAML_OAUTH_REFRESH_KEYS if config.get(key) not in (None, "")}
    if refresh:
        credentials["oauth_refresh"] = refresh
    if credentials.get("auth_method") == "oauth":
        if not credentials.get("key"):
            raise ValueError(f"{path} selects the oauth flow but carries no sunsynk_key token")
    elif not (credentials.get("username") and credentials.get("password")):
        raise ValueError(f"{path} has neither an oauth token nor a sunsynk_username/sunsynk_password pair")
    return credentials


def apply_oauth_refresh_settings(mock_base, refresh):
    """Put apps.yaml's oauth refresh settings where OAuthMixin reads them: the environment and base.args.

    Without them the standalone CLI cannot refresh an expired token - the refresh is skipped with
    "SUPABASE_URL or SUPABASE_KEY not set" and every API call then fails with HTTP 401.
    """
    refresh = refresh or {}
    if refresh.get("supabase_url"):
        os.environ["SUPABASE_URL"] = refresh["supabase_url"]
    if refresh.get("supabase_key"):
        os.environ["SUPABASE_KEY"] = refresh["supabase_key"]
    if refresh.get("user_id"):
        mock_base.args["user_id"] = refresh["user_id"]


def _build_sunsynk(mock_base, args):  # pragma: no cover
    """Construct a SunsynkAPI around a MockBase for standalone command-line use.

    Passed into the constructor in a single call, matching deye.py's _build_deye:
    ComponentBase.__init__ already calls initialize(**kwargs), so a separate follow-up
    call to initialize() would re-run it a second time with the real args, printing a
    duplicate "SunsynkAPI initialising" / "control is disabled" pair before the CLI has
    even reported which region it is using.

    inverter_sn is passed straight through from --serial, exactly as deye.py's
    _build_deye does, so a serial restricts discovery itself (run() -> refresh_static() ->
    get_device_list()) rather than being trusted unverified after the fact.
    """
    credentials = dict(getattr(args, "credentials", None) or {})
    # --serial still wins over the file, so one inverter of a multi-inverter account can be
    # singled out without editing apps.yaml.
    if args.serial:
        credentials["inverter_sn"] = args.serial
    apply_oauth_refresh_settings(mock_base, credentials.pop("oauth_refresh", None))
    if credentials.get("auth_method") == "oauth" and not (os.getenv("SUPABASE_URL") and os.getenv("SUPABASE_KEY") and mock_base.args.get("user_id")):
        print("Warning: the oauth token cannot be refreshed without supabase_url, supabase_key and user_id in apps.yaml - expect HTTP 401 once it expires")
    return SunsynkAPI(
        mock_base,
        username=credentials.pop("username", args.username),
        password=credentials.pop("password", args.password),
        region=credentials.pop("region", args.region),
        auth_method=credentials.pop("auth_method", args.auth_method),
        inverter_sn=credentials.pop("inverter_sn", None),
        key=credentials.pop("key", ""),
        token_expires_at=credentials.pop("token_expires_at", None),
        token_hash=credentials.pop("token_hash", ""),
        # The CLI is the verification tool, so control is on - but test_sunsynk_api still
        # asks before it sends anything to a real inverter, and run() only ever calls
        # apply_settings/apply_schedule for a serial already in control_active, which
        # starts empty on every fresh CLI process - so the default path stays read-only.
        control_enable=True,
        # --automatic runs automatic_config() on the first cycle, as a live install does;
        # MockBase.set_arg prints every setting it binds with the referenced entity's state.
        automatic=bool(args.automatic),
    )


def _tou_test_window(now_minutes, lead_minutes=240, length_minutes=180):
    """Return an HH:MM charge window placed clear of the current time.

    The programme --tou-test writes exists only to be read back and removed, so it must
    never be one the inverter acts on. Starting a few hours ahead and running for a few
    more keeps the current minute outside it however the window wraps past midnight, so
    the battery cannot enter the window during the seconds it is live.
    """
    start = (now_minutes + lead_minutes) % MINUTES_PER_DAY
    end = (start + length_minutes) % MINUTES_PER_DAY
    return f"{start // 60:02d}:{start % 60:02d}", f"{end // 60:02d}:{end % 60:02d}"


def _tou_snapshot(settings):
    """Take the System Mode subset of a settings read - everything a restore needs."""
    return {key: value for key, value in (settings or {}).items() if key in SUNSYNK_SYSTEM_MODE_FIELDS}


def _tou_slot_times(settings):
    """Return the six slot start times from a settings object, for printing."""
    return [(settings or {}).get(TOU_FIELD["time"].format(n=n)) for n in range(1, TOU_SLOT_COUNT + 1)]


async def _tou_round_trip(client, sn):  # pragma: no cover
    """Write a padded TOU programme to a real inverter, verify it, then restore the original.

    This is the only thing in the tree that proves the slot builder against real firmware
    rather than a double. The mocked tests can say what build_tou_slots produces; only this
    says the inverter stored it.

    The original programme is written to a JSON file BEFORE anything is sent, the restore
    runs from a finally, and the restore is itself verified by reading back - so a failure
    anywhere still leaves the inverter as it was found, or names the file that will put it
    back by hand.
    """
    original = await client.fetch_settings(sn)
    snapshot = _tou_snapshot(original)
    if len(snapshot) < TOU_SLOT_COUNT:
        print(f"\nNo System Mode programme read back for {sn} ({len(snapshot)} owned keys), refusing to write.")
        return False
    snapshot_path = f"sunsynk_tou_restore_{sn}_{time.strftime('%Y%m%d_%H%M%S')}.json"
    with open(snapshot_path, "w") as handle:
        json.dump(snapshot, handle, indent=2, sort_keys=True, default=str)
    print(f"\n--- {sn} TOU round trip ---")
    print(f"Current programme: {_tou_slot_times(original)}")
    print(f"Restore snapshot saved to {os.path.abspath(snapshot_path)}")

    now_minutes = client._now_minutes()
    start, end = _tou_test_window(now_minutes)
    schedule = {
        "reserve": max(client.battery_reserve_min(sn), 10),
        "charge": {"enable": True, "soc": 95, "power": int(client.battery_rate_max(sn)) or 3000, "start": start, "end": end},
        "export": {"enable": False, "soc": 0, "power": 0, "start": "00:00:00", "end": "00:00:00"},
    }
    self_use_power = int(client.inverter_limit(sn)) or client._existing_slot_power(sn)
    expected = client.build_tou_slots(schedule, current_soc=50, self_use_power=self_use_power)
    print(f"Writing charge {start}-{end} (now {now_minutes // 60:02d}:{now_minutes % 60:02d}, deliberately outside the window)")
    print(f"Expected programme: {[(slot['time'], 'charge' if slot['grid_charge'] else 'self-use') for slot in expected]}")
    print("  (the slots after the window are padding - they must carry the state they follow, not end it)")
    try:
        confirm = input("Send this to the inverter and then restore the original? [y/N] ")
    except (EOFError, KeyboardInterrupt):
        print("\nNo input available, nothing sent.")
        os.remove(snapshot_path)
        return False
    if confirm.strip().lower() != "y":
        print("Nothing sent.")
        os.remove(snapshot_path)
        return False

    failed = False
    try:
        if not await client.apply_settings(sn, schedule, current_soc=50, force=True):
            print("FAILED: apply_settings reported no write - the programme did not reach the inverter.")
            return True
        # Read back rather than trusting the write's own success: this API accepts an
        # oversized object and silently discards it, and has been seen to drop individual
        # fields while persisting the rest (see SUNSYNK_BOOL_FIELDS), so only a read proves
        # the programme landed.
        print(f"Written, re-reading in {SUNSYNK_TOU_TEST_SETTLE}s to let the dongle collect it...")
        await asyncio.sleep(SUNSYNK_TOU_TEST_SETTLE)
        readback = await client.fetch_settings(sn)
        if not readback:
            print("FAILED: could not read the settings back after writing.")
            return True
        sent = client.applied_payload.get(sn, {})
        asserted = [TOU_FIELD[field].format(n=index) for index in range(1, TOU_SLOT_COUNT + 1) for field in ("time", "grid_charge", "sell")]
        for key in asserted:
            if str(readback.get(key)) != str(sent.get(key)):
                print(f"FAILED: {key} read back as {readback.get(key)!r}, wrote {sent.get(key)!r}")
                failed = True
        for key, value in sent.items():
            # Reported, not failed: the inverter may normalise a power or a voltage, and
            # that is not what this test is about.
            if key not in asserted and key != SUNSYNK_SERIAL_FIELD and str(readback.get(key)) != str(value):
                print(f"  note: {key} read back as {readback.get(key)!r}, wrote {value!r}")
        if not failed:
            print(f"VERIFIED: the inverter stored {_tou_slot_times(readback)} - the window runs unbroken through its padding.")
    finally:
        print("Restoring the original programme...")
        if await client._post("settings_set", sn=sn, body=snapshot) is None:
            print(f"RESTORE FAILED - the inverter is still on the test programme. Restore by hand from {os.path.abspath(snapshot_path)}")
            failed = True
        else:
            await asyncio.sleep(SUNSYNK_TOU_TEST_SETTLE)
            after = await client.fetch_settings(sn)
            differing = [key for key, value in snapshot.items() if str((after or {}).get(key)) != str(value)]
            if differing:
                print(f"RESTORE INCOMPLETE - {len(differing)} field(s) still differ: {differing[:10]}")
                print(f"  the original is saved at {os.path.abspath(snapshot_path)}")
                failed = True
            else:
                print(f"Restored: {_tou_slot_times(after)}")
                os.remove(snapshot_path)
    return failed


async def test_sunsynk_api(args):  # pragma: no cover
    """Run one read-only Sunsynk cycle via run(), then dump what it discovered.

    Drives the exact orchestration a live install uses - login, the tiered static/
    config/live refresh, publish_data, the control_active gate - rather than calling
    fetch_token/get_device_list/fetch_device_detail/fetch_device_data/fetch_settings
    individually, matching test_deye_api. Nobody on the project has a Sunsynk account, so
    this CLI is the only tool a remote tester has, and run() is where the real behaviour
    lives; a CLI that bypasses it cannot smoke-test what actually runs in production.

    Read-only by default: control_enable only gates apply_settings/apply_schedule, and
    run() only calls those for a serial already in control_active - empty here, since
    nothing has pressed the write button in this process. --write-test opts into a single
    harmless settings round-trip afterwards, unchanged from before.

    run() returns False on a failed login, an empty device list, or (on first) a failed
    telemetry poll. The old version of this CLI printed all three possibilities and told
    the user to go read the Warn: lines for which one actually happened - a real tester
    hit exactly that and could not tell a bad password from an empty account. Diagnosing
    precisely from the component's post-call state removes the guesswork:
      - no access token -> login itself failed (see fetch_token/self.last_api_error).
      - a token but no device_list -> login worked, discovery found nothing (or failed -
        see self.discovery_ok, Fix 3).
      - a device_list but run() still failed -> the first telemetry poll came back empty.
    These three are exhaustive for the password flows (--auth-method password,
    password_legacy). --apps-yaml can additionally supply an oauth account, where
    check_and_refresh_oauth_token() can itself return False - an expired token with no
    usable refresh reports as the no-access-token case above, which is the right diagnosis:
    the fix is a fresh sunsynk_key in apps.yaml.
    """
    mock_base = MockBase()
    client = _build_sunsynk(mock_base, args)
    # client.auth_method, not args.auth_method: --apps-yaml can override it, and reporting
    # the CLI default while running an oauth account makes a login failure undiagnosable.
    print(f"Region {client.region} -> {client.base_url} (source={client.source}), auth={client.auth_method}")

    print("Calling run() once (read-only: login, discover, poll config/telemetry, publish)...")
    ok = await client.run(seconds=0, first=True)
    if not ok:
        if not client.access_token:
            print("\nLOGIN FAILED: no access token was returned.")
            if client.last_api_error:
                print(f"  Sunsynk said: {client.last_api_error}")
            print("  Check --username/--password, check --region, and if this region may still serve")
            print("  the older login, retry with --auth-method password_legacy.")
        elif not client.device_list:
            if client.discovery_ok:
                print("\nLOGIN SUCCEEDED, but the account returned no inverters.")
                if args.serial:
                    print(f"  --serial {args.serial!r} was set - a filter matching nothing looks identical to an empty account; retry without --serial to check.")
            else:
                print("\nLOGIN SUCCEEDED, but the inverter-discovery call itself failed (the account may still have inverters).")
                print("  Check the Warn: lines above for the transport/API error, and retry.")
        else:
            print(f"\nLOGIN and DISCOVERY both succeeded ({len(client.device_list)} inverter(s): {client.device_list}), but the first telemetry poll came back empty.")
            print("  Check the Warn: lines above for which realtime endpoint failed.")
        await client.final()
        return

    serials = client.device_list
    driven = client.inverter_list
    groups = client.parallel_groups()
    failures = []
    print(f"Polled: {serials}")
    print(f"Inverters: {driven}")
    for master, slaves in groups.items():
        print(f"Parallel group: master {master}, slave(s) {slaves}")
    for sn in serials:
        print(f"\n--- {sn} detail ---")
        print(json.dumps(client.device_detail.get(sn, {}), indent=2, default=str))
        print(f"\n--- {sn} telemetry ---")
        print(json.dumps(client.device_values.get(sn, {}), indent=2, default=str))
        if args.dump_settings:
            print(f"\n--- {sn} settings ---")
            print(json.dumps(client.device_settings.get(sn, {}), indent=2, default=str))
        if sn not in driven:
            # Never written to: a slave takes its settings from its master (GH#5594).
            master = next((master for master, slaves in groups.items() if sn in slaves), None)
            print(f"\n{sn} is a parallel slave of {master}: its flows are counted in the master's, and it is never written to")
            continue
        if sn in groups:
            print(f"\n--- {sn} group telemetry (published) ---")
            print(json.dumps({**client.group_values(sn), **client.group_energy(sn)}, indent=2, default=str))
        print(
            f"\nDerived: capacity={client.battery_capacity(sn):.2f} kWh, rate_max={client.battery_rate_max(sn):.0f} W, inverter_limit={client.inverter_limit(sn):.0f} W, export_limit={client.export_limit(sn):.0f} W, floor={client.battery_reserve_min(sn)}%"
        )
        if args.write_test:
            # A deliberately harmless schedule: a self-use day at the inverter's own floor.
            schedule = {
                "reserve": max(client.battery_reserve_min(sn), 10),
                "charge": {"enable": False, "soc": 0, "power": 0, "start": "00:00:00", "end": "00:00:00"},
                "export": {"enable": False, "soc": 0, "power": 0, "start": "00:00:00", "end": "00:00:00"},
            }
            # Built from whatever run() already read into device_settings; empty when the
            # config-tier read failed for this serial, which build_settings_payload
            # reports by returning {} rather than a partial, unowned-field-dropping payload.
            payload = client.build_settings_payload(sn, schedule, current_soc=50)
            if not payload:
                print(f"\nNo settings baseline for {sn} (run() did not read its settings), skipping --write-test.")
                continue
            print(f"\n--- {sn} would write ---")
            print(json.dumps(payload, indent=2, default=str))
            # This is the only verification tool a remote tester has, so a closed/redirected
            # stdin (SSH, CI, a container with no TTY) must not crash it with a raw
            # traceback - EOFError and Ctrl-C both mean "no", cleanly.
            try:
                confirm = input("Send this to the inverter? [y/N] ")
            except (EOFError, KeyboardInterrupt):
                print("\nNo input available, nothing sent.")
                continue
            if confirm.strip().lower() == "y":
                await client.apply_settings(sn, schedule, current_soc=50, force=True)
                print("Written. Re-reading in 60 seconds is the only way to confirm the dongle collected it.")
        if args.tou_test:
            if await _tou_round_trip(client, sn):
                failures.append(sn)

    if failures:
        print(f"\nTOU round trip FAILED for {failures}")
    await client.final()
    print("Done")


def main():  # pragma: no cover
    """Command-line entry point for Sunsynk diagnostics."""
    parser = argparse.ArgumentParser(description="Sunsynk Cloud API diagnostics")
    parser.add_argument("--apps-yaml", default=None, help="Read credentials from a real apps.yaml instead of --username/--password (the only way to use an oauth-token account)")
    parser.add_argument("--username", default=None, help="Sunsynk Connect account e-mail (not needed with --apps-yaml)")
    parser.add_argument("--password", default=None, help="Sunsynk Connect account password (not needed with --apps-yaml)")
    parser.add_argument("--region", default="sunsynk", choices=sorted(SUNSYNK_REGIONS), help="API region")
    parser.add_argument("--auth-method", default="password", choices=["password", "password_legacy"], help="Login flow: RSA-encrypted (default) or the pre-2025 plaintext one")
    parser.add_argument("--serial", default=None, help="Restrict to one inverter serial")
    parser.add_argument("--automatic", action="store_true", help="Run automatic_config() on the first cycle and print the Predbat settings it binds (writes nothing to the inverter)")
    parser.add_argument("--dump-settings", action="store_true", help="Print the full settings object")
    parser.add_argument("--write-test", action="store_true", help="Build a harmless self-use payload and offer to send it")
    parser.add_argument("--tou-test", action="store_true", help="Write a padded TOU programme to the inverter, verify the read-back, then restore the original (asks first)")
    args = parser.parse_args()
    args.credentials = None
    if args.apps_yaml:
        try:
            args.credentials = load_apps_yaml_credentials(args.apps_yaml)
        except ValueError as error:
            parser.error(str(error))
        print(f"Credentials loaded from {args.apps_yaml} for inverter(s) {args.credentials['inverter_sn']}")
    elif not (args.username and args.password):
        parser.error("--username and --password are required unless --apps-yaml is given")
    asyncio.run(test_sunsynk_api(args))


if __name__ == "__main__":
    main()
