# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init


"""Solar forecast integration with Solcast and Forecast.Solar APIs.

Fetches PV generation forecasts from multiple sources with HTTP caching,
multi-site aggregation, and request tracking. Supports both free and
personal API tiers.
"""

import hashlib
import math
import random
import aiohttp
from datetime import date, datetime, timedelta, timezone

from const import (
    TIME_FORMAT,
    TIME_FORMAT_SOLCAST,
    PV_CALIBRATION_HISTORY_DAYS,
    PV_CALIBRATION_SCAN_DAYS,
    PV_CALIBRATION_HALF_LIFE_DAYS,
    PV_CALIBRATION_SHRINK,
    PV_CALIBRATION_SHRINK_SLOT,
    PV_CALIBRATION_MIN_DAYS,
    PV_CALIBRATION_BAND_DAYS,
    PV_CALIBRATION_STORE_KEY,
    PV_CALIBRATION_STORE_EXPIRY_DAYS,
    PV_CALIBRATION_SCAN_MINUTES,
    PV_CALIBRATION_RETRY_MINUTES,
    PV_CALIBRATION_RESAVE_MINUTES,
    PV_CALIBRATION_LOAD_ATTEMPTS,
    PV_CALIBRATION_LOAD_WAIT_MINUTES,
    CURTAIL_MODE_OFF,
    CURTAIL_MODE_EXCESS_NEGATIVE_BUY,
)
from pv_calibration import band_scaling, clean_pv_calibration_evidence, evidence_peak_kw, fit_pv_calibration, merge_pv_calibration_evidence, pv_calibration_scan_length, pv_day
from utils import dp2, dp4, exponential_backoff_seconds, history_attribute_to_minute_data, minute_data, history_attribute, parse_retry_after, prune_today, str2time, strptime_aware
from predbat_metrics import record_api_call, metrics
from component_base import ComponentBase
from solar_model import convert_azimuth, gti_hourly_to_period_kwh, pvwatts_cell_temperature  # noqa: F401 - re-exported for tests/test_open_meteo.py parity checks

"""
Solcast class deals with fetching solar predictions, processing the data and publishing the results.
"""

from const import PV_CALIBRATION_LOWEST, PV_CALIBRATION_HIGHEST  # noqa: E402,F401 - defined in const.py so pv_calibration.py shares them; re-exported for the tests

# A history sample at this fraction of the clipping ceiling or above is treated as clipped by calibration
PV_CALIBRATION_CLIP_MARGIN = 0.95
# Ceiling on the Open-Meteo ensemble's P90:median ratio. Near dawn and dusk the median is a few
# W/m2 and the ratio is unbounded; this is the same limit best_day_scaling is held to.
OPEN_METEO_P90_RATIO_MAX = 2.0

# apps.yaml args pointing at solar forecast entities an EXTERNAL integration publishes (typically
# the HACS "Solcast PV Forecast" integration, when fetch_pv_forecast() falls back to reading HA
# sensors directly rather than calling any cloud API itself - see that method's final "else"
# branch, configured_source "ha_sensors") - not entities this component publishes, unlike every
# other discovery reporter's own entity specs. Used by SolarAPI._discovery_forecast_entities(), and by
# fetch_pv_forecast() to decide whether an empty HA-sensor read is worth retrying early (#6855).
FORECAST_ENTITY_ARGS = ("pv_forecast_today", "pv_forecast_tomorrow", "pv_forecast_d3", "pv_forecast_d4")

# When a configured pv_forecast_* HA sensor returns no forecast (typically the Solcast integration has
# not loaded yet after a restart), SolarAPI.run() retries this often instead of waiting for the next
# plan_interval_minutes boundary, so the plan is not built on zero PV for half an hour (#6855).
PV_FORECAST_EMPTY_RETRY_MINUTES = 5

# How long a Solcast URL is left alone after an HTTP 429, doubling for each refusal in a row up to the
# maximum and starting again after a successful download (#4244). The first wait is one default plan
# interval, so a brief outage is picked up as soon as before, and only a lasting one is polled less.
SOLCAST_BACKOFF_MINUTES = 30
SOLCAST_BACKOFF_MAX_MINUTES = 120
# Taken off each wait: fetches run on plan interval boundaries, and a wait measured from the 429 (a few
# seconds after its boundary) would otherwise end just after the boundary it is meant to end on.
SOLCAST_BACKOFF_SLACK_MINUTES = 5
# Ceiling on a Retry-After sent with the 429: Solcast's allowance is daily, so nothing longer makes sense
SOLCAST_RETRY_AFTER_MAX_MINUTES = 24 * 60

# Solcast's forecasts endpoint is always called with "hours": 168 (see download_solcast_data()) -
# a fixed, genuinely-requested horizon, unlike forecast.solar/Open-Meteo below whose horizon is
# bounded by however many days this component retains (self.forecast_days) rather than by a fixed
# request parameter. Solcast's own API returns pv_estimate/pv_estimate10/pv_estimate90 for every
# period by default, hence the fixed variant list.
SOLCAST_DISCOVERY_COVERAGE = {"horizon_hours": 168, "resolution_minutes": 30, "variants": ["pv10", "pv50", "pv90"]}


class SolarAPI(ComponentBase):
    """
    SolarAPI is responsible for managing and aggregating solar forecast data from multiple sources,
    including Solcast, Forecast.Solar, and direct sensor inputs. It periodically fetches, processes,
    and publishes solar production forecasts for use by the home battery system. SolarAPI operates
    as an asynchronous background component, ensuring up-to-date solar predictions are available
    for system optimisation and decision-making.
    """

    def initialize(
        self,
        solcast_host,
        solcast_api_key,
        solcast_sites,
        solcast_poll_hours,
        forecast_solar,
        forecast_solar_max_age,
        forecast_solar_open_meteo_backup,
        forecast_solar_open_meteo_first,
        pv_forecast_today,
        pv_forecast_tomorrow,
        pv_forecast_d3,
        pv_forecast_d4,
        pv_scaling,
        open_meteo_forecast,
        open_meteo_forecast_max_age,
    ):
        """Initialise the Solar API component"""
        self.solcast_host = solcast_host
        self.solcast_api_key = solcast_api_key
        self.solcast_sites = solcast_sites
        self.solcast_poll_hours = solcast_poll_hours
        self.forecast_solar = forecast_solar
        self.forecast_solar_max_age = forecast_solar_max_age
        self.forecast_solar_open_meteo_backup = forecast_solar_open_meteo_backup
        self.forecast_solar_open_meteo_first = forecast_solar_open_meteo_first
        self.pv_forecast_today = pv_forecast_today
        self.pv_forecast_tomorrow = pv_forecast_tomorrow
        self.pv_forecast_d3 = pv_forecast_d3
        self.pv_forecast_d4 = pv_forecast_d4
        self.pv_scaling = pv_scaling
        # PV calibration evidence store (pv_calibration_update_evidence); None until the first update has run
        self.pv_calibration_evidence = None
        self.pv_calibration_loaded = False
        self.pv_calibration_load_failures = []
        self.pv_calibration_pending_save = False
        self.pv_calibration_last_save = None
        self.pv_calibration_last_scan = None
        self.pv_calibration_last_success = None
        self.pv_calibration_next_scan = None
        self.pv_calibration_scan_status = "not run"
        self.pv_calibration_model = None
        self.pv_calibration_settings_used = None
        # Until calibration first runs: no calibration, and the default band
        self.pv_calibration_worst_scaling = 0.7
        self.pv_calibration_best_scaling = 1.3
        self.pv_calibration_average_scaling = 1.0
        self.pv_calibration_total_adjustment = 1.0
        self.open_meteo_forecast = open_meteo_forecast
        self.open_meteo_forecast_max_age = open_meteo_forecast_max_age
        # Set by download_open_meteo_data(): True when the last download carried a real ensemble spread
        self.open_meteo_ensemble_band = False
        self.solcast_requests_total = 0
        self.solcast_failures_total = 0
        self.forecast_solar_requests_total = 0
        self.forecast_solar_failures_total = 0
        self.open_meteo_requests_total = 0
        self.open_meteo_failures_total = 0
        self.solcast_last_success_timestamp = None
        self.forecast_solar_last_success_timestamp = None
        self.open_meteo_last_success_timestamp = None
        # Forecast sources whose download failed during the current fetch_pv_forecast() call, so
        # cache_get_url() served an expired cached copy instead (#6551), mapped to when the oldest such
        # copy was downloaded (UTC, None if unknown). Reset at the start of each fetch; while non-empty
        # the fetch does not count as a success and health_message() names them.
        self.stale_forecast_sources = {}
        # Forecast sources whose download failed this fetch with no cached copy left to serve (it passed
        # its 7-day expiry, or was never saved), in first-seen order, so health_message() still names them.
        self.uncached_forecast_sources = []
        self.forecast_solar_rate_limit_until = None
        # Solcast downloads refused with an HTTP 429, by solar_cache_key(): {"until": when to try again (UTC),
        # "refusals": 429s in a row}. An entry goes once its download succeeds.
        self.solcast_backoff = {}
        self.last_fetched_timestamp = None
        # When the most recent fetch read a configured pv_forecast_* HA sensor and got no forecast back,
        # the time of that read; None otherwise. Lets run() retry it after PV_FORECAST_EMPTY_RETRY_MINUTES (#6855).
        self.empty_ha_read_timestamp = None
        self.forecast_days = 4
        # Solcast resource ids seen across every site-fetch cycle so far, in the order first
        # encountered - append-only (see download_solcast_data()'s site loop) so build_discovery()
        # can report one forecasts record per site without re-walking the API response, and so an
        # id already reported keeps its position even if a later cycle's site list comes back
        # shorter (a transient API hiccup must not make a previously-discovered site vanish).
        self.discovered_sites = []
        # Which provider genuinely served the most recent SUCCESSFUL fetch_pv_forecast() call -
        # one of "solcast"/"forecast_solar"/"open_meteo"/"ha_sensors", or None before the first
        # successful fetch. Set in fetch_pv_forecast() itself, beside its own log_source_change()
        # call, only once pv_forecast_data is non-empty - see build_discovery()'s own docstring for
        # why this is what answers "which one actually fed the plan". Deliberately NOT the same as
        # that method's own configured_source local in its two primary/fallback branches
        # (forecast_solar_open_meteo_first, forecast_solar_open_meteo_backup): configured_source
        # keeps naming the primary even once a fallback has served the data, so this is tracked via
        # a second local, active_source, that fetch_pv_forecast() corrects inside each fallback arm
        # - see that method's own comments.
        self.active_forecast_source = None

    async def run(self, seconds, first):
        """
        Run the Solar API
        """
        fetch_age = 9999
        same_day = False
        if self.last_fetched_timestamp:
            fetch_age = (self.now_utc_exact - self.last_fetched_timestamp).total_seconds() / 60
            same_day = self.last_fetched_timestamp.date() == self.now_utc_exact.date()

        empty_read_retry_due = False
        if self.empty_ha_read_timestamp:
            empty_read_age = (self.now_utc_exact - self.empty_ha_read_timestamp).total_seconds() / 60
            empty_read_retry_due = empty_read_age >= PV_FORECAST_EMPTY_RETRY_MINUTES

        if seconds % (self.plan_interval_minutes * 60) == 0:  # Every plan_interval_minutes
            await self.fetch_pv_forecast()
        elif not same_day or (fetch_age > 60):  # If data is older than 60 minutes or it's a new day, fetch new data
            await self.fetch_pv_forecast()
        elif empty_read_retry_due:  # A configured HA forecast sensor returned nothing last time, try it again sooner (#6855)
            await self.fetch_pv_forecast()

        # Unconditional and outside both fetch conditions above, exactly like Ohme's and Octopus's
        # own run()-level call: a report must not be lost for the life of the process just because a
        # later cycle happens not to call fetch_pv_forecast() again - the common steady-state case
        # once the cached forecast is still fresh (see fetch_age/same_day above). self.discovered_sites
        # and the forecast.solar/Open-Meteo/HA-sensor config are already whatever the most recent
        # successful fetch left them as, so this reflects the current state correctly whether or not
        # THIS cycle actually re-fetched anything - see ComponentBase.refresh_discovery().
        self.refresh_discovery()
        return True

    @staticmethod
    def solar_cache_key(url, params):
        """Return the storage key for a URL and its params: a short hash, so a long URL cannot exceed the filesystem's filename limit (#6161)."""
        return hashlib.sha256("{}_{}".format(url, params).encode()).hexdigest()[:16]

    @staticmethod
    def stale_forecast_source(url, is_solcast_api, is_forecast_solar_api, is_open_meteo_api):
        """Name the forecast a URL downloads, from cache_get_url()'s own provider classification, or None when it is not a forecast (the postcode lookup, the Solcast site list) (#6551)."""
        if is_solcast_api:
            # The site list shares the forecast's host but is not itself a forecast
            return None if url.lower().rstrip("/").endswith("/rooftop_sites") else "Solcast"
        if is_forecast_solar_api:
            return "Forecast.Solar"
        if is_open_meteo_api:
            return "Open-Meteo ensemble" if "ensemble-api." in url.lower() else "Open-Meteo"
        return None

    def note_stale_forecast(self, source, cached_at):
        """Record that a forecast download failed and an expired cached copy, downloaded at cached_at, was served in its place, so the fetch is not counted as a success (#6551)."""
        if source is None:
            return
        known = self.stale_forecast_sources.get(source)
        if source not in self.stale_forecast_sources or (cached_at is not None and (known is None or cached_at < known)):
            # Keep the oldest copy: with several sites or arrays per source, that is the age the plan is running on
            self.stale_forecast_sources[source] = cached_at

    def note_failed_forecast(self, source, stale_data, cached_at):
        """Record a failed forecast download: as stale when an expired cached copy is being served in its place, otherwise as having no cached copy at all (#6551)."""
        if stale_data:
            self.note_stale_forecast(source, cached_at)
        elif source is not None and source not in self.uncached_forecast_sources:
            self.uncached_forecast_sources.append(source)

    def health_message(self):
        """Say which forecast source is failing and when the cached copy in use was downloaded, or that none is left, so the run status explains why the Solar API component is unhealthy."""
        messages = []
        if self.stale_forecast_sources:
            parts = []
            for source, cached_at in self.stale_forecast_sources.items():
                since = ""
                if cached_at is not None:
                    since = " since {}".format(cached_at.astimezone(self.local_tz).strftime("%a %H:%M"))
                parts.append("{} forecast not refreshed{}".format(source, since))
            messages.append("{}, using cached data".format(" and ".join(parts)))
        if self.uncached_forecast_sources:
            messages.append("{} forecast download failing with no cached copy to use".format(" and ".join(self.uncached_forecast_sources)))
        return "; ".join(messages) if messages else None

    def start_solcast_backoff(self, url, hash_key, retry_after):
        """Hold off a Solcast URL after an HTTP 429, for longer after each refusal in a row and never for less than its Retry-After header asks, up to a day (#4244)."""
        refusals = self.solcast_backoff.get(hash_key, {}).get("refusals", 0) + 1
        minutes = exponential_backoff_seconds(refusals, SOLCAST_BACKOFF_MINUTES * 60, SOLCAST_BACKOFF_MAX_MINUTES * 60) // 60 - SOLCAST_BACKOFF_SLACK_MINUTES
        retry_after_seconds = parse_retry_after(retry_after)
        if retry_after_seconds is not None:
            minutes = max(minutes, math.ceil(min(retry_after_seconds, SOLCAST_RETRY_AFTER_MAX_MINUTES * 60) / 60))
        until = datetime.now(timezone.utc) + timedelta(minutes=minutes)
        self.solcast_backoff[hash_key] = {"until": until, "refusals": refusals}
        self.log("Warn: SolarAPI: Solcast rate limited (429) {} time(s) in a row for {}, will not retry for {} minutes (until {})".format(refusals, url, minutes, until.strftime(TIME_FORMAT)))

    async def cache_get_url(self, url, params, max_age=8 * 60):
        # Check if this is a Solcast API call for metrics tracking
        is_solcast_api = "solcast.com" in url.lower() or "api.solcast" in url.lower()
        is_forecast_solar_api = "forecast.solar" in url.lower()
        is_open_meteo_api = "open-meteo.com" in url.lower()
        forecast_source = self.stale_forecast_source(url, is_solcast_api, is_forecast_solar_api, is_open_meteo_api)

        # Increment request counter for Solcast API calls
        if is_solcast_api:
            self.solcast_requests_total += 1

        # Increment request counter for forecast.solar API calls
        if is_forecast_solar_api:
            self.forecast_solar_requests_total += 1

        # Increment request counter for Open-Meteo API calls
        if is_open_meteo_api:
            self.open_meteo_requests_total += 1

        # Get data from cache
        data = None
        hash_key = self.solar_cache_key(url, params)

        stale_data = None
        stale_cached_at = None
        if self.storage:
            data = await self.storage.load("solar", hash_key)
            if data is not None:
                age_minutes = await self.storage.age("solar", hash_key)
                if age_minutes is not None and age_minutes < max_age:
                    self.log("SolarAPI: Return cached data for {}".format(url))
                    return data
                # Data exists but is older than max_age - keep as stale fallback, with when it was downloaded
                stale_data = data
                if age_minutes is not None:
                    stale_cached_at = datetime.now(timezone.utc) - timedelta(minutes=age_minutes)
        data = None

        # Still backing off from a Solcast 429: use what a refused download would have, without asking again
        backoff = self.solcast_backoff.get(hash_key)
        if backoff and datetime.now(timezone.utc) < backoff["until"]:
            self.log("SolarAPI: Solcast rate limit active, skipping fetch of {} until {}".format(url, backoff["until"].strftime(TIME_FORMAT)))
            self.note_failed_forecast(forecast_source, stale_data, stale_cached_at)
            return stale_data

        # Perform fetch
        self.log("SolarAPI: Fetching {}".format(url))
        try:
            timeout = aiohttp.ClientTimeout(total=60)
            async with self.http_session(timeout=timeout) as session:
                async with session.get(url, params=params) as response:
                    status_code = response.status

                    if status_code not in [200, 201]:
                        self.log("Warn: SolarAPI: Error downloading data from url {}, code {}".format(url, status_code))
                        if is_solcast_api:
                            self.solcast_failures_total += 1
                            if status_code == 429:
                                self.start_solcast_backoff(url, hash_key, response.headers.get("Retry-After"))
                                record_api_call("solcast", False, "rate_limit")
                            else:
                                record_api_call("solcast", False, "server_error")
                        if is_forecast_solar_api:
                            self.forecast_solar_failures_total += 1
                            if status_code == 429:
                                retry_minutes = random.randint(60, 120)
                                self.forecast_solar_rate_limit_until = datetime.now(timezone.utc) + timedelta(minutes=retry_minutes)
                                self.log("Warn: SolarAPI: Forecast Solar rate limited (429), will retry after {} minutes (at {})".format(retry_minutes, self.forecast_solar_rate_limit_until.strftime(TIME_FORMAT)))
                                record_api_call("forecast_solar", False, "rate_limit")
                            else:
                                record_api_call("forecast_solar", False, "server_error")
                        if is_open_meteo_api:
                            self.open_meteo_failures_total += 1
                            record_api_call("open_meteo", False, "server_error")
                        self.note_failed_forecast(forecast_source, stale_data, stale_cached_at)
                        return stale_data

                    try:
                        data = await response.json()
                        if is_solcast_api:
                            self.solcast_last_success_timestamp = datetime.now(timezone.utc)
                            self.solcast_backoff.pop(hash_key, None)
                            record_api_call("solcast")
                        if is_forecast_solar_api:
                            self.forecast_solar_last_success_timestamp = datetime.now(timezone.utc)
                            record_api_call("forecast_solar")
                        if is_open_meteo_api:
                            self.open_meteo_last_success_timestamp = datetime.now(timezone.utc)
                            record_api_call("open_meteo")
                    except (aiohttp.ContentTypeError, Exception) as e:
                        self.log("Warn: SolarAPI: Error downloading data from URL {}, error {} code {}".format(url, e, status_code))
                        if is_solcast_api:
                            self.solcast_failures_total += 1
                            record_api_call("solcast", False, "decode_error")
                        if is_forecast_solar_api:
                            self.forecast_solar_failures_total += 1
                            record_api_call("forecast_solar", False, "decode_error")
                        if is_open_meteo_api:
                            self.open_meteo_failures_total += 1
                            record_api_call("open_meteo", False, "decode_error")
                        self.note_failed_forecast(forecast_source, stale_data, stale_cached_at)
                        if stale_data:
                            self.log("Warn: SolarAPI: Error downloading data from URL {}, using stale cached data".format(url))
                            return stale_data
                        else:
                            self.log("Warn: SolarAPI: Error downloading data from URL {}, no cached data".format(url))
                            return None

        except (aiohttp.ClientError, Exception) as e:
            self.log("Warn: SolarAPI: Error downloading data from URL {}, error {}".format(url, e))
            if is_solcast_api:
                self.solcast_failures_total += 1
                record_api_call("solcast", False, "connection_error")
            if is_forecast_solar_api:
                self.forecast_solar_failures_total += 1
                record_api_call("forecast_solar", False, "connection_error")
            if is_open_meteo_api:
                self.open_meteo_failures_total += 1
                record_api_call("open_meteo", False, "connection_error")
            self.note_failed_forecast(forecast_source, stale_data, stale_cached_at)
            return stale_data

        # Store data in cache with 7-day expiry
        if self.storage and data:
            expiry = datetime.now(timezone.utc) + timedelta(days=7)
            await self.storage.save("solar", hash_key, data, format="json", expiry=expiry)
        return data

    URL_FREE = "https://api.forecast.solar/estimate/{lat}/{lon}/{dec}/{az}/{kwp}?time=utc"
    URL_PERSONAL = "https://api.forecast.solar/{api_key}/estimate/{lat}/{lon}/{dec}/{az}/{kwp}?time=utc"
    URL_PERSONAL_DUAL = "https://api.forecast.solar/{api_key}/estimate/{lat}/{lon}/{dec1}/{az1}/{kwp1}/{dec2}/{az2}/{kwp2}?time=utc"

    async def download_open_meteo_ensemble_data(self, lat, lon, tilt, az):
        """
        Download Open-Meteo ensemble data for the spread of the solar estimate.
        Returns a dict mapping ISO timestamp strings to (p10_ratio, p90_ratio): the ensemble's 10th
        and 90th percentile irradiance for that hour relative to its own median.

        The ratios are applied to the deterministic P50 rather than the ensemble's absolute values
        being used. The two are different model runs and can disagree on the level of a whole day,
        so an absolute ensemble P10 can land above the deterministic P50 (leaving no downside at
        all once clamped) or far below it; the ensemble's spread about its own centre is the part
        that carries over. Hours where the ensemble median is zero have no ratio and are left out.
        """
        url = "https://ensemble-api.open-meteo.com/v1/ensemble?models=icon_seamless&latitude={lat}&longitude={lon}&hourly=global_tilted_irradiance&tilt={tilt}&azimuth={az}&forecast_days=4&timezone=UTC".format(lat=lat, lon=lon, tilt=tilt, az=az)
        data = await self.cache_get_url(url, params={}, max_age=self.open_meteo_forecast_max_age * 60)
        if not data:
            return {}

        hourly = data.get("hourly", {})
        times = hourly.get("time", [])
        member_keys = [k for k in hourly if k.startswith("global_tilted_irradiance_member")]
        if not member_keys or not times:
            return {}

        result = {}
        for idx, ts in enumerate(times):
            values = []
            for k in member_keys:
                val = hourly[k][idx] if idx < len(hourly[k]) else None
                if val is not None:
                    values.append(val)
            if not values:
                continue
            values.sort()
            gti_p10 = values[max(0, math.ceil(len(values) * 0.10) - 1)]
            # A true median: with an even number of usable members there is no middle one, so
            # take the mean of the two either side rather than the lower of them
            middle = len(values) // 2
            gti_p50 = values[middle] if len(values) % 2 else 0.5 * (values[middle - 1] + values[middle])
            gti_p90 = values[max(0, math.ceil(len(values) * 0.90) - 1)]
            if gti_p50 <= 0:
                continue
            result[ts] = (dp4(max(gti_p10, 0) / gti_p50), dp4(min(gti_p90 / gti_p50, OPEN_METEO_P90_RATIO_MAX)))
        return result

    async def download_open_meteo_data(self, configs=None):
        """
        Download Open-Meteo forecast data and convert to PV power estimates.
        Uses GTI (global tilted irradiance) with simple temperature derating for P50,
        and the spread of the ensemble members for P10 and P90. Returns (sorted_data, max_kwh).
        If configs is provided it is used directly; otherwise self.open_meteo_forecast is used.
        """
        period_data = {}
        max_kwh = 0
        # Whether every array that returned a forecast also got a real ensemble spread. Without one
        # gti_hourly_to_period_kwh() fills pv_estimate10/90 with fixed fractions of P50, which
        # fetch_pv_forecast() must not mistake for provider figures worth keeping.
        ensemble_band_ok = True

        if configs is None:
            configs = self.open_meteo_forecast
        if configs is None:
            raise ValueError("SolarAPI: No Open-Meteo forecast configurations found")
        if not isinstance(configs, list):
            configs = [configs]

        for config in configs:
            lat = config.get("latitude", 51.5072)
            lon = config.get("longitude", -0.1276)
            postcode = config.get("postcode", None)
            tilt = config.get("declination", 35.0)
            az = config.get("azimuth", 180.0)
            if not config.get("azimuth_zero_south", False):
                az = convert_azimuth(az)
            kwp = config.get("kwp", 3.0)
            system_loss = 1.0 - config.get("efficiency", 0.95)
            shading_factors = config.get("shading_factors", None)

            if shading_factors and len(shading_factors) == 12:
                self.log("SolarAPI: Open-Meteo: Using per-month shading factors for lat {} lon {}".format(lat, lon))

            max_kwh += kwp * (1.0 - system_loss)

            if postcode:
                postcode_data = await self.cache_get_url("https://api.postcodes.io/postcodes/{}".format(postcode), params={}, max_age=24 * 60 * 30)
                if postcode_data:
                    postcode_result = postcode_data.get("result", {})
                    if "longitude" in postcode_result and "latitude" in postcode_result:
                        lon = postcode_result.get("longitude", lon)
                        lat = postcode_result.get("latitude", lat)
                        self.log("SolarAPI: Postcode {} resolved to latitude {} longitude {}".format(postcode, lat, lon))
                    else:
                        self.log("Warn: SolarAPI: Postcode {} could not be resolved to latitude and longitude, using default".format(postcode))

            url = "https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&hourly=global_tilted_irradiance,temperature_2m,wind_speed_10m&wind_speed_unit=ms&tilt={tilt}&azimuth={az}&forecast_days=4&timezone=UTC".format(
                lat=lat, lon=lon, tilt=tilt, az=az
            )
            data = await self.cache_get_url(url, params={}, max_age=self.open_meteo_forecast_max_age * 60)
            if not data:
                self.log("Warn: SolarAPI: Open-Meteo data for lat {} lon {} could not be downloaded".format(lat, lon))
                continue

            hourly = data.get("hourly", {})
            times = hourly.get("time", [])
            gti_values = hourly.get("global_tilted_irradiance", [])
            temp_values = hourly.get("temperature_2m", [])
            wind_values = hourly.get("wind_speed_10m", [])

            if not times or not gti_values:
                self.log("Warn: SolarAPI: Open-Meteo data for lat {} lon {} has no hourly data".format(lat, lon))
                continue

            ensemble_band = await self.download_open_meteo_ensemble_data(lat, lon, tilt, az)
            if not ensemble_band:
                self.log("Warn: SolarAPI: Open-Meteo ensemble data for lat {} lon {} could not be downloaded, the 10% and 90% scenarios will be created from history instead".format(lat, lon))
                ensemble_band_ok = False

            array_periods = gti_hourly_to_period_kwh(
                times,
                gti_values,
                temp_values,
                wind_values,
                kwp=kwp,
                system_loss=system_loss,
                shading_factors=shading_factors,
                band_ratio=ensemble_band,
            )
            for stamp, values in array_periods.items():
                pv50 = values["pv_estimate"]
                pv10 = values["pv_estimate10"]
                pv90 = values["pv_estimate90"]
                if stamp in period_data:
                    period_data[stamp]["pv_estimate"] = dp4(period_data[stamp]["pv_estimate"] + pv50)
                    period_data[stamp]["pv_estimate10"] = dp4(period_data[stamp]["pv_estimate10"] + pv10)
                    period_data[stamp]["pv_estimate90"] = dp4(period_data[stamp]["pv_estimate90"] + pv90)
                else:
                    period_data[stamp] = {"period_start": stamp.strftime(TIME_FORMAT), "pv_estimate": pv50, "pv_estimate10": pv10, "pv_estimate90": pv90}

        sorted_data = []
        if period_data:
            for key in sorted(period_data.keys()):
                sorted_data.append(period_data[key])

        self.open_meteo_ensemble_band = ensemble_band_ok and bool(sorted_data)
        self.log("SolarAPI: Open-Meteo returned {} data points".format(len(sorted_data)))
        return sorted_data, max_kwh

    async def download_forecast_solar_data(self):
        """
        Download forecast.solar data directly from a URL or return from cache if recent.
        """
        if self.forecast_solar_rate_limit_until is not None:
            now_utc = datetime.now(timezone.utc)
            if now_utc < self.forecast_solar_rate_limit_until:
                self.log("Warn: SolarAPI: Forecast Solar rate limit active, skipping fetch until {}".format(self.forecast_solar_rate_limit_until.strftime(TIME_FORMAT)))
                return [], 0
            else:
                self.forecast_solar_rate_limit_until = None

        self.forecast_solar_data = {}
        if self.storage:
            cached = await self.storage.load("solcast", "forecast_solar_data")
            if isinstance(cached, dict):
                self.forecast_solar_data = cached

        configs = self.forecast_solar
        if configs is None:
            raise ValueError("SolarAPI: No forecast solar configurations found")

        if not isinstance(configs, list):
            configs = [configs]

        period_data = {}
        max_kwh = 0

        # Phase 1: Resolve all configs (postcodes, azimuth conversion) into a flat plane list
        resolved_planes = []
        for config in configs:
            lat = config.get("latitude", 51.5072)
            lon = config.get("longitude", -0.1276)
            postcode = config.get("postcode", None)
            dec = config.get("declination", 35.0)
            az = config.get("azimuth", 180.0)
            if not config.get("azimuth_zero_south", False):
                az = convert_azimuth(az)
            kwp = config.get("kwp", 3.0)
            efficiency = config.get("efficiency", 0.95)
            api_key = config.get("api_key", None)

            max_kwh += kwp * efficiency  # Total kWh for this configuration

            if postcode:
                result = await self.cache_get_url("https://api.postcodes.io/postcodes/{}".format(postcode), params={}, max_age=24 * 60 * 30)  # Cache postcode data for 30 days
                if not result:
                    self.log("Warn: SolarAPI: Postcode {} could not be resolved, no postcode lookup data available".format(postcode))
                    result = {}
                result = result.get("result", {})
                if "longitude" not in result or "latitude" not in result:
                    self.log("Warn: SolarAPI: Postcode {} could not be resolved to latitude and longitude, using default".format(postcode))
                else:
                    lon = result.get("longitude", lon)
                    lat = result.get("latitude", lat)
                    self.log("SolarAPI: Postcode {} resolved to latitude {} longitude {}".format(postcode, lat, lon))

            days_data = config.get("days", 3 if api_key else 2)
            resolved_planes.append({"lat": lat, "lon": lon, "dec": dec, "az": az, "kwp": kwp, "efficiency": efficiency, "api_key": api_key, "days_data": days_data})

        # Phase 2: Build fetch groups.
        # Consecutive personal planes (api_key set) at the same lat/lon are paired into a single
        # dual-plane Personal Plus call, halving the number of API requests for those planes.
        # Free-tier planes and personal planes at different locations are fetched individually.
        fetch_groups = []
        i = 0
        while i < len(resolved_planes):
            plane = resolved_planes[i]
            next_plane = resolved_planes[i + 1] if i + 1 < len(resolved_planes) else None
            if plane["api_key"] and next_plane is not None and next_plane["api_key"] == plane["api_key"] and next_plane["lat"] == plane["lat"] and next_plane["lon"] == plane["lon"]:
                fetch_groups.append([plane, next_plane])
                i += 2
            else:
                fetch_groups.append([plane])
                i += 1

        # Phase 3: Fetch and parse each group
        for group in fetch_groups:
            if len(group) == 2:
                # Dual-plane Personal Plus call.
                # Efficiency is baked into the kwp sent to the API so that the combined
                # response (which cannot be split per-plane) is already correctly scaled.
                p1, p2 = group
                url = self.URL_PERSONAL_DUAL.format(
                    api_key=p1["api_key"],
                    lat=p1["lat"],
                    lon=p1["lon"],
                    dec1=p1["dec"],
                    az1=p1["az"],
                    kwp1=p1["kwp"] * p1["efficiency"],
                    dec2=p2["dec"],
                    az2=p2["az"],
                    kwp2=p2["kwp"] * p2["efficiency"],
                )
                days_data = max(p1["days_data"], p2["days_data"])
                self.log("SolarAPI: Fetching dual-plane Forecast Solar for lat {} lon {} (plane1: dec={} az={} kwp={}, plane2: dec={} az={} kwp={})".format(p1["lat"], p1["lon"], p1["dec"], p1["az"], p1["kwp"], p2["dec"], p2["az"], p2["kwp"]))
            else:
                p = group[0]
                if p["api_key"]:
                    url = self.URL_PERSONAL.format(api_key=p["api_key"], lat=p["lat"], lon=p["lon"], dec=p["dec"], az=p["az"], kwp=p["kwp"] * p["efficiency"])
                else:
                    url = self.URL_FREE.format(lat=p["lat"], lon=p["lon"], dec=p["dec"], az=p["az"], kwp=p["kwp"] * p["efficiency"])
                days_data = p["days_data"]

            data = await self.cache_get_url(url, params={}, max_age=self.forecast_solar_max_age * 60)
            if not data:
                self.log("Warn: SolarAPI: Forecast Solar data could not be downloaded, check your Forecast Solar cloud settings")
                return [], 0
            watts = data.get("result", {}).get("watts", {})
            info = data.get("message", {}).get("info", {})
            if not watts or not info:
                self.log("Warn: SolarAPI: Forecast Solar data could not be downloaded, check your Forecast Solar cloud settings, got {}".format(data))
                return [], 0

            period_start_stamp = None
            forecast_watt_data = {}
            for period_end in watts:
                period_end_stamp = strptime_aware(period_end, TIME_FORMAT)
                pv50 = watts[period_end]  # efficiency already baked into kwp in the URL
                if period_start_stamp:
                    if period_end_stamp - period_start_stamp > timedelta(minutes=60):
                        period_start_stamp = None
                if period_start_stamp is None:
                    period_start_stamp = period_end_stamp.replace(minute=0, second=0, microsecond=0)  # Start at the beginning of the hour
                    if period_start_stamp == period_end_stamp:
                        period_start_stamp = period_start_stamp - timedelta(minutes=60)
                minutes_start = (period_start_stamp - self.midnight_utc).total_seconds() / 60
                minutes_end = (period_end_stamp - self.midnight_utc).total_seconds() / 60
                for minute in range(int(minutes_start), int(minutes_end) + 1):
                    forecast_watt_data[minute] = pv50
                period_start_stamp = period_end_stamp

            for minute in range(0, days_data * 24 * 60, self.plan_interval_minutes):
                pv50 = 0
                for offset in range(0, self.plan_interval_minutes, 1):
                    pv50 += dp4(forecast_watt_data.get(minute + offset, 0) / 1000.0)
                pv50 /= 60
                period_start_stamp = self.midnight_utc + timedelta(minutes=minute)
                data_item = {"period_start": period_start_stamp.strftime(TIME_FORMAT), "pv_estimate": pv50}
                if period_start_stamp in period_data:
                    period_data[period_start_stamp]["pv_estimate"] += pv50
                else:
                    period_data[period_start_stamp] = data_item

        # Merge the new data into the cached data
        new_data = {}
        for key in period_data:
            self.forecast_solar_data[key.strftime(TIME_FORMAT)] = period_data[key]

        # Prune old data from the cache
        for key_txt in self.forecast_solar_data:
            key = strptime_aware(key_txt, TIME_FORMAT)
            if key >= self.midnight_utc:
                new_data[key_txt] = self.forecast_solar_data[key_txt]
        self.forecast_solar_data = new_data

        # Save to cache
        if self.storage:
            await self.storage.save("solcast", "forecast_solar_data", self.forecast_solar_data, format="json", expiry=None)

        # Fetch the final cached data as timestamps
        period_data = {}
        for key_txt in self.forecast_solar_data:
            key = strptime_aware(key_txt, TIME_FORMAT)
            period_data[key] = self.forecast_solar_data[key_txt]

        # Sort data and return
        sorted_data = []
        if period_data:
            period_keys = list(period_data.keys())
            period_keys.sort()
            for key in period_keys:
                sorted_data.append(period_data[key])

        self.log("Forecast solar returned {} data points".format(len(sorted_data)))
        return sorted_data, max_kwh

    async def download_solcast_data(self):
        """
        Download solcast data directly from a URL or return from cache if recent.
        """
        host = self.solcast_host
        api_keys = self.solcast_api_key
        if not api_keys or not host:
            self.log("Warn: Solcast API key or host not set")
            return None

        # Remove trailing '/' from host URL if necessary to prevent pathnames becoming e.g. https://api.solcast.com.au//rooftop_sites
        if host[-1] == "/":
            host = host[0:-1]

        self.solcast_data = {}
        if self.storage:
            cached = await self.storage.load("solcast", "solcast_data")
            if isinstance(cached, dict):
                self.solcast_data = cached

        if isinstance(api_keys, str):
            api_keys = [api_keys]

        period_data = {}
        max_age = self.solcast_poll_hours * 60

        for api_key in api_keys:
            params = {"format": "json", "api_key": api_key.strip()}

            site_config = self.solcast_sites
            if site_config:
                sites = []
                for site in site_config:
                    sites.append({"resource_id": site})
            else:
                url = f"{host}/rooftop_sites"
                data = await self.cache_get_url(url, params, max_age=max_age)
                if not data:
                    self.log("Warn: Solcast sites could not be downloaded, try setting solcast_sites in apps.yaml instead")
                    continue
                sites = data.get("sites", [])

            for site in sites:
                resource_id = site.get("resource_id", None)
                if resource_id:
                    self.log("SolarAPI: Fetch data for resource id {}".format(resource_id))

                    # Record every resource id this site loop walks, for the discovery catalogue's
                    # forecasts section (see build_discovery()) - append-only and de-duplicated so
                    # a resource id already known keeps its position across cycles, and a site
                    # returned again is never reported twice. Deliberately NOT the site's own
                    # "name" field: that is user-authored free text (see build_discovery()'s
                    # docstring) and the catalogue must never carry it.
                    if resource_id not in self.discovered_sites:
                        self.discovered_sites.append(resource_id)

                    params = {"format": "json", "api_key": api_key.strip(), "hours": 168}
                    url = f"{host}/rooftop_sites/{resource_id}/forecasts"
                    data = await self.cache_get_url(url, params, max_age=max_age)
                    if not data:
                        self.log("SolarAPI: Warn: Solcast forecast data for site {} could not be downloaded, check your Solcast cloud settings".format(site))
                        continue
                    forecasts = data.get("forecasts", [])

                    for forecast in forecasts:
                        period_end = forecast.get("period_end", None)
                        if period_end:
                            period_end_stamp = strptime_aware(period_end, TIME_FORMAT_SOLCAST)
                            period_period = forecast.get("period", "PT30M")
                            period_minutes = int(period_period[2:-1])
                            period_start_stamp = period_end_stamp - timedelta(minutes=period_minutes)
                            pv50 = forecast.get("pv_estimate", 0) / 60 * period_minutes
                            pv10 = forecast.get("pv_estimate10", forecast.get("pv_estimate", 0)) / 60 * period_minutes
                            pv90 = forecast.get("pv_estimate90", forecast.get("pv_estimate", 0)) / 60 * period_minutes

                            data_item = {"period_start": period_start_stamp.strftime(TIME_FORMAT), "pv_estimate": pv50, "pv_estimate10": pv10, "pv_estimate90": pv90}
                            if period_start_stamp in period_data:
                                period_data[period_start_stamp]["pv_estimate"] += pv50
                                period_data[period_start_stamp]["pv_estimate10"] += pv10
                                period_data[period_start_stamp]["pv_estimate90"] += pv90
                            else:
                                period_data[period_start_stamp] = data_item

        # Merge the new data into the cached data
        new_data = {}
        for key in period_data:
            self.solcast_data[key.strftime(TIME_FORMAT)] = period_data[key]

        # Prune old data from the cache
        for key_txt in self.solcast_data:
            key = strptime_aware(key_txt, TIME_FORMAT)
            if key >= self.midnight_utc:
                new_data[key_txt] = self.solcast_data[key_txt]
        self.solcast_data = new_data

        # Save to cache
        if self.storage:
            await self.storage.save("solcast", "solcast_data", self.solcast_data, format="json", expiry=None)

        # Fetch the final cached data as timestamps
        period_data = {}
        for key_txt in self.solcast_data:
            key = strptime_aware(key_txt, TIME_FORMAT)
            period_data[key] = self.solcast_data[key_txt]

        # Sort data and return
        sorted_data = []
        if period_data:
            period_keys = list(period_data.keys())
            period_keys.sort()
            for key in period_keys:
                sorted_data.append(period_data[key])

        self.log("SolarAPI: Solcast returned {} data points".format(len(sorted_data)))
        return sorted_data

    def _discovery_forecast_entities(self):
        """
        Entity descriptors for the configured pv_forecast_* args that actually exist in the state store.

        Unlike every other discovery reporter's own entity specs, these entity ids are not
        published by this component at all - they are user-configured apps.yaml values naming an
        entity an EXTERNAL integration publishes (see FORECAST_ENTITY_ARGS). "Exists" is still
        checked the same way every other reporter checks it though - discovery_entities() against
        the actual state store - since a configured-but-never-seen entity_id (a stale or mistyped
        apps.yaml value, or an external integration that has not started yet) must not be claimed
        as discovered just because a value is set in apps.yaml. The domain is read back off the
        entity id itself, since - unlike a fixed entity spec - there is no way to know it in advance
        for an arbitrary externally-configured entity.
        """
        descriptors = {}
        for name in FORECAST_ENTITY_ARGS:
            entity_id = getattr(self, name, None)
            if not entity_id:
                continue
            descriptors[name] = {"entity_id": entity_id, "access": "r"}
            if "." in entity_id:
                descriptors[name]["domain"] = entity_id.split(".", 1)[0]
        return self.discovery_entities(descriptors)

    def _discovery_capacity_kw(self, configs):
        """
        Sum the configured kwp across every plane of a forecast.solar/Open-Meteo config, or None if nothing is genuinely known.

        Mirrors the exact per-plane default (3.0) download_forecast_solar_data() and
        download_open_meteo_data() themselves fall back to for a plane with no kwp given, and the
        same "a single dict or a list of dicts" flexibility those two methods already normalise -
        so the reported capacity always matches what a fetch this cycle would actually use. Unlike
        Solcast (whose site payload carries no plane capacity this component ever reads), kwp is a
        real, already-configured fact here - see the design spec's own placement of capacity_kw in
        this section's ratings container.
        """
        if not configs:
            return None
        if not isinstance(configs, list):
            configs = [configs]
        total = sum(config.get("kwp", 3.0) for config in configs if isinstance(config, dict))
        return dp2(total) if total > 0 else None

    def build_discovery(self):
        """
        Describe the solar forecast providers actually used for the discovery catalogue's forecasts section.

        Up to four records, one per provider, each reported independently of the others being
        configured ("when enabled", not "when it wins fetch_pv_forecast()'s own fallback chain" -
        forecast.solar and Open-Meteo can each be configured as the other's fallback source, so
        reporting only the branch that happened to win this particular cycle would make the
        catalogue flicker between what is genuinely a stable, fully-known configuration):

        - One `solar` record per Solcast resource id seen so far (self.discovered_sites, populated
          by download_solcast_data()'s site loop - see that method). device_id "solcast:{resource
          id}"; the resource id goes in account_ids, the container for an id that names the user's
          account or site rather than hardware (published readable, like every identifier); info.vendor
          "Solcast"; coverage describing the
          service itself (the "hours": 168 this component actually requests from Solcast's
          forecasts endpoint, its 30-minute native resolution, and the pv10/pv50/pv90 variants the
          endpoint returns by default - see SOLCAST_DISCOVERY_COVERAGE). Deliberately never the
          site's own "name" field: Solcast site names are user-chosen free text, which the spec
          excludes from the catalogue outright (it can contain anything, a person's name or address
          included) - see the design doc's "Never included" class. No `ratings.capacity_kw` either:
          unlike forecast.solar/Open-Meteo below, nothing this component reads from Solcast's site
          or forecast payloads ever carries a plane's declared capacity, so there is no genuine
          figure to report - see _discovery_capacity_kw()'s own docstring for the contrast.
        - One record each for forecast.solar (device_id "forecast_solar") and Open-Meteo (device_id
          "open_meteo") when their apps.yaml config is set, each with its own coverage: Predbat
          retains/publishes self.forecast_days days of forecast from every source uniformly (see
          fetch_pv_forecast()'s own minute_data() calls), so horizon_hours is that figure for both;
          resolution_minutes is plan_interval_minutes for forecast.solar and a fixed 60 for
          Open-Meteo - both documented, not guessed, by fetch_pv_forecast()'s own comment on why
          divide_by is recalculated per source ("Forecast.Solar uses plan_interval_minutes,
          Open-Meteo is hourly"). ratings.capacity_kw is the sum of each configured plane's own kwp
          (_discovery_capacity_kw()) - a real, already-configured fact (annual.py and web_annual.py
          read the very same field), not a guess.
        - One record (device_id "ha_sensors", matching fetch_pv_forecast()'s own configured_source
          value for this path) carrying whichever of pv_forecast_today/tomorrow/d3/d4 are both
          configured and actually exist in the state store (_discovery_forecast_entities()) - the
          user's own external HA integration, reported independently of whether it is this cycle's
          winning fallback for the same reason as forecast.solar/Open-Meteo above. No vendor is
          claimed for it: unlike the other three providers, Predbat has no way to know what
          published these entities.

        coverage.active: True marks whichever record(s) match self.active_forecast_source - the
        provider that genuinely served the most recent SUCCESSFUL fetch_pv_forecast() call (set
        there, beside its own log_source_change() call, only once pv_forecast_data is non-empty, so
        a failed attempt never overwrites the last known-good answer). Every Solcast record is
        marked together when active_forecast_source is "solcast", since a Solcast fetch aggregates
        every discovered site in one cycle - there is no finer-grained "which site" answer to give.
        This is deliberately independent of "when enabled" above: a record can exist (the provider
        is configured) without being active (it is not the one currently feeding the plan) - e.g.
        leftover pv_forecast_today config alongside a live Solcast setup produces an "ha_sensors"
        record with no coverage.active at all, rather than either vanishing (requirement 2 forbids
        suppressing a real record) or being wrongly marked live. This is exactly the fact the design
        spec calls out this section as needing: "it is invisible which one actually fed the plan
        when several are configured." Carried in coverage, not ratings: ratings is specced for
        physical quantities (capacity, efficiency, ...) and coverage's own container type already
        accepts a boolean fact (see coordinator.py's _clean_measure_or_tokens), so a status flag
        like this belongs there rather than in a container reserved for measurements.

        Reporting is unconditional rather than gated on any automatic-style flag: this component
        has none (solar forecast sourcing is a plain apps.yaml choice between Solcast/forecast.solar
        /Open-Meteo/HA sensors, never something Predbat auto-wires the way Ohme's ohme_automatic or
        GE Cloud's provisioning do), so the report's own "automatic" key is omitted entirely -
        Coordinator.validate_report() only ever carries it through when a component actually
        provides one, rather than defaulting a component with no such concept to `automatic: true`.
        """
        active_source = self.active_forecast_source
        forecasts = []

        for resource_id in self.discovered_sites:
            # dict(...) alone would only shallow-copy SOLCAST_DISCOVERY_COVERAGE, leaving every
            # record's "variants" list pointing at the very same shared list object - harmless
            # today (nothing mutates it), but a deep copy removes the footgun for good.
            coverage = dict(SOLCAST_DISCOVERY_COVERAGE, variants=list(SOLCAST_DISCOVERY_COVERAGE["variants"]))
            if active_source == "solcast":
                coverage["active"] = True
            record = {"device_id": "solcast:{}".format(resource_id), "kind": "solar", "account_ids": {"site_id": resource_id}, "info": {"vendor": "Solcast"}, "coverage": coverage}
            forecasts.append(record)

        if self.forecast_solar:
            ratings = {}
            capacity_kw = self._discovery_capacity_kw(self.forecast_solar)
            if capacity_kw is not None:
                ratings["capacity_kw"] = capacity_kw
            coverage = {"horizon_hours": self.forecast_days * 24, "resolution_minutes": self.plan_interval_minutes}
            if active_source == "forecast_solar":
                coverage["active"] = True
            record = {
                "device_id": "forecast_solar",
                "kind": "solar",
                "info": {"vendor": "Forecast.Solar"},
                "coverage": coverage,
            }
            if ratings:
                record["ratings"] = ratings
            forecasts.append(record)

        if self.open_meteo_forecast:
            ratings = {}
            capacity_kw = self._discovery_capacity_kw(self.open_meteo_forecast)
            if capacity_kw is not None:
                ratings["capacity_kw"] = capacity_kw
            coverage = {"horizon_hours": self.forecast_days * 24, "resolution_minutes": 60}
            if active_source == "open_meteo":
                coverage["active"] = True
            record = {
                "device_id": "open_meteo",
                "kind": "solar",
                "info": {"vendor": "Open-Meteo"},
                "coverage": coverage,
            }
            if ratings:
                record["ratings"] = ratings
            forecasts.append(record)

        ha_entities = self._discovery_forecast_entities()
        if ha_entities:
            record = {"device_id": "ha_sensors", "kind": "solar", "entities": ha_entities}
            if active_source == "ha_sensors":
                record["coverage"] = {"active": True}
            forecasts.append(record)

        return {"forecasts": forecasts}

    def fetch_pv_datapoints(self, argname, entity_id):
        """
        Get some solcast data from argname argument
        """
        data = []
        total_data = 0
        total_sensor = 0

        if entity_id:
            # Found out if detailedForecast is present or not, then set the attribute name
            # in newer solcast plugins only forecast is used
            attribute = "detailedForecast"
            if entity_id:
                result = self.get_state_wrapper(entity_id=entity_id, attribute=attribute)
                if not result:
                    attribute = "forecast"
                try:
                    data = self.get_state_wrapper(entity_id=entity_id, attribute=attribute)
                except (ValueError, TypeError):
                    self.log("Warn: Unable to fetch solar forecast data from sensor {} check your setting of {}".format(entity_id, argname))

            # Solcast new vs old version
            # check the total vs the sum of 30 minute slots and work out scale factor
            if data:
                for entry in data:
                    total_data += entry["pv_estimate"]
                total_data = dp2(total_data)
                total_sensor = self.get_state_wrapper(entity_id=entity_id, default=1.0)
                try:
                    total_sensor = dp2(float(total_sensor))
                except (ValueError, TypeError):
                    total_sensor = 1.0

        return data, total_data, total_sensor

    def publish_pv_stats(self, pv_forecast_data, divide_by, period):
        """
        Publish some PV stats
        """

        total_left_today = 0
        total_left_today10 = 0
        total_left_today90 = 0
        total_left_todayCL = 0
        forecast_day = {}
        total_day = {}
        total_day10 = {}
        total_day90 = {}
        total_dayCL = {}
        days = 0
        for day in range(7):
            total_day[day] = 0
            total_day10[day] = 0
            total_day90[day] = 0
            total_dayCL[day] = 0
            forecast_day[day] = []

        midnight_today = self.midnight_utc
        now = self.now_utc_exact

        power_scale = 60 / period  # Scale kwh to power
        power_now = 0
        power_now10 = 0
        power_now90 = 0
        power_nowCL = 0

        point_gap = period
        for entry in pv_forecast_data:
            if "period_start" not in entry:
                continue
            try:
                this_point = strptime_aware(entry["period_start"], TIME_FORMAT)
            except (ValueError, TypeError):
                continue

            if this_point >= midnight_today:
                day = (this_point - midnight_today).days
                if day not in total_day:
                    total_day[day] = 0
                    total_day10[day] = 0
                    total_day90[day] = 0
                    total_dayCL[day] = 0
                    forecast_day[day] = []
                days = max(days, day + 1)

                pv_estimate = entry.get("pv_estimate", 0)
                pv_estimate10 = entry.get("pv_estimate10", pv_estimate)
                pv_estimate90 = entry.get("pv_estimate90", pv_estimate)
                pv_estimateCL = entry.get("pv_estimateCL", pv_estimate)

                pv_estimate /= divide_by
                pv_estimate10 /= divide_by
                pv_estimate90 /= divide_by
                pv_estimateCL /= divide_by

                total_day[day] += pv_estimate
                total_day10[day] += pv_estimate10
                total_day90[day] += pv_estimate90
                total_dayCL[day] += pv_estimateCL

                if day == 0 and this_point > now:
                    total_left_today += pv_estimate
                    total_left_today10 += pv_estimate10
                    total_left_today90 += pv_estimate90
                    total_left_todayCL += pv_estimateCL

                next_point = this_point + timedelta(minutes=point_gap)
                if this_point <= now and next_point > now:
                    power_now = pv_estimate * power_scale
                    power_now10 = pv_estimate10 * power_scale
                    power_now90 = pv_estimate90 * power_scale
                    power_nowCL = pv_estimateCL * power_scale

                    # Add this slot into the total left today but scaled for the time since this point
                    if day == 0:
                        left_this_slot_scale = (point_gap - ((now - this_point).total_seconds() / 60)) / point_gap
                        total_left_today += pv_estimate * left_this_slot_scale
                        total_left_today10 += pv_estimate10 * left_this_slot_scale
                        total_left_today90 += pv_estimate90 * left_this_slot_scale
                        total_left_todayCL += pv_estimateCL * left_this_slot_scale

                fentry = {
                    "period_start": entry["period_start"],
                    "pv_estimate": dp2(pv_estimate * power_scale),
                    "pv_estimate10": dp2(pv_estimate10 * power_scale),
                    "pv_estimate90": dp2(pv_estimate90 * power_scale),
                    "pv_estimateCL": dp2(pv_estimateCL * power_scale),
                }
                forecast_day[day].append(fentry)

        calibration_on = self.get_arg("metric_pv_calibration_enable", default=True)

        days = min(days, 7)
        for day in range(days):
            if day == 0:
                self.log(
                    "SolarAPI: PV Forecast for today is {} ({} 10%, {} 90%, {} calibrated) kWh, and PV left today is {} ({} 10%, {} 90%, {} calibrated) kWh".format(
                        dp2(total_day[day]),
                        dp2(total_day10[day]),
                        dp2(total_day90[day]),
                        dp2(total_dayCL[day]),
                        dp2(total_left_today),
                        dp2(total_left_today10),
                        dp2(total_left_today90),
                        dp2(total_left_todayCL),
                    )
                )
                self.dashboard_item(
                    "sensor." + self.prefix + "_pv_today",
                    state=dp2(total_dayCL[day] if calibration_on else total_day[day]),
                    attributes={
                        "friendly_name": "PV Forecast Today",
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:solar-power",
                        "device_class": "energy",
                        "total": dp2(total_day[day]),
                        "total10": dp2(total_day10[day]),
                        "total90": dp2(total_day90[day]),
                        "totalCL": dp2(total_dayCL[day]),
                        "remaining": dp2(total_left_today),
                        "remaining10": dp2(total_left_today10),
                        "remaining90": dp2(total_left_today90),
                        "remainingCL": dp2(total_left_todayCL),
                        "detailedForecast": forecast_day[day],
                    },
                    app="solar",
                )
                self.dashboard_item(
                    "sensor." + self.prefix + "_pv_forecast_h0",
                    state=dp2(power_nowCL if calibration_on else power_now),
                    attributes={
                        "friendly_name": "PV Forecast Now",
                        "state_class": "measurement",
                        "unit_of_measurement": "kW",
                        "icon": "mdi:solar-power",
                        "device_class": "power",
                        "now": dp2(power_now),
                        "now10": dp2(power_now10),
                        "now90": dp2(power_now90),
                        "nowCL": dp2(power_nowCL),
                        "remaining": dp2(total_left_today),
                        "remaining10": dp2(total_left_today10),
                        "remaining90": dp2(total_left_today90),
                        "remainingCL": dp2(total_left_todayCL),
                    },
                    app="solar",
                )
                # The provider's forecast for now, before calibration, as a state of its own. It is
                # the same value as h0's "now" attribute, but calibration reads it back as history and
                # Home Assistant's history API only returns the rows where an entity's *state* changed
                # (significant_changes_only), so an attribute moving under a flat calibrated state is
                # lost. It is published whether or not calibration is on, so the history is there when
                # calibration is switched on, and it is not scaled by pv_scaling - see pv_forecast_history.
                self.dashboard_item(
                    "sensor." + self.prefix + "_pv_forecast_h0_uncalibrated",
                    state=dp2(power_now),
                    attributes={
                        "friendly_name": "PV Forecast Now Uncalibrated",
                        "state_class": "measurement",
                        "unit_of_measurement": "kW",
                        "icon": "mdi:solar-power",
                        "device_class": "power",
                    },
                    app="solar",
                )
            else:
                day_name = "tomorrow" if day == 1 else "d{}".format(day)
                day_name_long = day_name if day == 1 else "day {}".format(day)
                self.log("SolarAPI: PV Forecast for day {} is {} ({} 10%, {} 90%, {} calibrated) kWh".format(day_name, dp2(total_day[day]), dp2(total_day10[day]), dp2(total_day90[day]), dp2(total_dayCL[day])))

                self.dashboard_item(
                    "sensor." + self.prefix + "_pv_" + day_name,
                    state=dp2(total_dayCL[day] if calibration_on else total_day[day]),
                    attributes={
                        "friendly_name": "PV Forecast " + day_name_long,
                        "state_class": "measurement",
                        "unit_of_measurement": "kWh",
                        "icon": "mdi:solar-power",
                        "device_class": "energy",
                        "total": dp2(total_day[day]),
                        "total10": dp2(total_day10[day]),
                        "total90": dp2(total_day90[day]),
                        "totalCL": dp2(total_dayCL[day]),
                        "detailedForecast": forecast_day[day],
                    },
                    app="solar",
                )

    def pv_forecast_history(self, days, tracked=True):
        """
        Return the past uncalibrated PV forecast in kW, keyed by timestamp and oldest first, on the same
        pv_scaling basis as pv_forecast_minute.

        Read from the uncalibrated forecast sensor, whose state is the provider's figure. Calibration must
        not measure against the h0 sensor's state: while calibration is on that is the calibrated forecast,
        so calibration would learn from its own output while its factors are applied to the uncalibrated
        series, settling at sqrt(actual / forecast) rather than the true ratio (GH#5116).

        Wherever that sensor's history does not reach back to the start of the window - the first week
        after upgrading to the version that added it, a fresh install, or a purged recorder - the older
        points come from the h0 sensor instead: its "now" attribute (the same raw value) and, for a point
        without one, its state. That has to be done on read, because Home Assistant's recorder cannot be
        back-dated. "now" was added in the same change that made the state calibrated (c448c9ff), so a
        point without it recorded the raw forecast as its state. The h0 history is fetched only when it is
        needed, so once the uncalibrated sensor covers the window this costs nothing.

        The history is scaled by the current pv_scaling rather than stored scaled, so a pv_scaling change
        takes effect over the whole window at once instead of settling in over the following week.
        """
        # tracked=False (a long one-off read) only when asked for, so mocks without it are unchanged
        tracked_kwargs = {} if tracked else {"tracked": False}
        history = history_attribute(self.get_history_wrapper("sensor." + self.prefix + "_pv_forecast_h0_uncalibrated", days, required=False, **tracked_kwargs), scale=self.pv_scaling)

        oldest = None
        for key in history:
            try:
                oldest = str2time(key)
            except (ValueError, TypeError):
                continue
            break

        window_start = self.now_utc_exact - timedelta(days=days)
        if oldest is None or oldest - window_start > timedelta(hours=1):
            legacy = history_attribute(
                self.get_history_wrapper("sensor." + self.prefix + "_pv_forecast_h0", days, required=False, **tracked_kwargs),
                state_key="now",
                attributes=True,
                scale=self.pv_scaling,
                fallback_to_state=True,
            )
            # Only the points before the uncalibrated history starts, so it is never double counted
            # and the result stays oldest first for prune_today.
            merged = {}
            for key, value in legacy.items():
                try:
                    if oldest is not None and str2time(key) >= oldest:
                        continue
                except (ValueError, TypeError):
                    continue
                merged[key] = value
            if merged:
                self.log("SolarAPI: PV Calibration: using {} older forecast history points from sensor.{}_pv_forecast_h0 where sensor.{}_pv_forecast_h0_uncalibrated has no history yet".format(len(merged), self.prefix, self.prefix))
            merged.update(history)
            history = merged

        if not history:
            # Neither sensor had any usable history - e.g. both are excluded from the recorder, or the DB
            # mirror's stored attributes JSON failed to decode for the whole window (db_engine.py).
            self.log("Warn: SolarAPI: PV Calibration: could not read any forecast history from sensor.{}_pv_forecast_h0_uncalibrated or sensor.{}_pv_forecast_h0 - calibration will be disabled until history builds up".format(self.prefix, self.prefix))
        return history

    def pv_calibration_settings(self):
        """
        The pv_calibration_* apps.yaml settings: each the user's value when it is a positive number, otherwise the default
        (with a warning for an invalid value). overridden lists the keys the user set. scan_days is held to history_days.
        """
        specs = (
            ("history_days", "pv_calibration_history_days", PV_CALIBRATION_HISTORY_DAYS, int),
            ("scan_days", "pv_calibration_scan_days", PV_CALIBRATION_SCAN_DAYS, int),
            ("half_life", "pv_calibration_half_life", PV_CALIBRATION_HALF_LIFE_DAYS, float),
            ("shrink", "pv_calibration_shrink", PV_CALIBRATION_SHRINK, float),
            ("shrink_slot", "pv_calibration_shrink_slot", PV_CALIBRATION_SHRINK_SLOT, float),
        )
        settings = {"overridden": set()}
        # This runs twice every forecast refresh, so each problem is warned about once per value rather than every time
        warned = self.__dict__.setdefault("pv_calibration_warned", set())

        def warn_once(arg, value, message):
            """Log message the first time arg has this value."""
            if (arg, str(value)) not in warned:
                warned.add((arg, str(value)))
                self.log(message)

        for key, arg, default, kind in specs:
            value = self.get_arg(arg, None)
            if value is None:
                settings[key] = default
                continue
            try:
                number = kind(float(value))
            except (TypeError, ValueError):
                number = None
            if number is None or number <= 0:
                warn_once(arg, value, "Warn: SolarAPI: PV Calibration: {} is {} - it must be a positive number, using the default {}".format(arg, value, default))
                settings[key] = default
                continue
            settings[key] = number
            settings["overridden"].add(key)
        settings["scan_days"] = min(settings["scan_days"], settings["history_days"])
        if settings["history_days"] < PV_CALIBRATION_MIN_DAYS:
            warn_once(
                "pv_calibration_history_days",
                settings["history_days"],
                "Warn: SolarAPI: PV Calibration: pv_calibration_history_days is {} - calibration needs at least {} days of evidence, so it will stay off".format(settings["history_days"], PV_CALIBRATION_MIN_DAYS),
            )
        return settings

    def minute_curtailed(self, export_rate, import_rate=None):
        """
        Whether a past minute, given its export and import rates then, was curtailed by curtail_on_negative_export_price
        and so must be left out of PV calibration (issue #3986): generation held back on purpose would read as the panels
        underperforming. A negative export rate is curtailed in any mode but off; in curtail_excess_and_negative_buy a
        negative import rate is too (the PV may have been off for a charge window - which windows ran is not recorded, so
        every negative-import minute is left out). An unknown rate (None) is kept, and with the feature off nothing is left out.

        The rates come from the recorded rate entities, which publish 2 decimal places, so a tiny negative rate is recorded as
        "-0.0". The plan curtails on the unrounded rate, so the sign decides here, not a comparison with zero.
        """
        mode = self.curtail_mode
        if mode == CURTAIL_MODE_OFF:
            return False
        if export_rate is not None and math.copysign(1.0, export_rate) < 0:
            return True
        return mode == CURTAIL_MODE_EXCESS_NEGATIVE_BUY and import_rate is not None and math.copysign(1.0, import_rate) < 0

    def rate_history(self, entity_id, days, tracked=True):
        """
        A Predbat rate entity's recorded state (the rate at each point in time) as minute data by minutes ago, for the
        last `days` days, or {} when there is no history.

        Every recorded change is kept. prune_today() thins a history to one point per 15 minutes for the charts, which
        on five-minute rates loses most of the minutes each interval spends at its published price.
        """
        reader_kwargs = {} if tracked else {"tracked": False}
        history = self.get_history_wrapper(entity_id, days, required=False, **reader_kwargs)
        rates, _ = history_attribute_to_minute_data(self.now_utc_exact, history_attribute(history))
        return rates or {}

    def curtail_rate_history(self, entity_id, days, tracked=True):
        """rate_history() for leaving curtailed minutes out of a calibration scan, warning when there is none, as they then stay in."""
        rates = self.rate_history(entity_id, days, tracked=tracked)
        if not rates:
            self.log(
                "Warn: SolarAPI: PV Calibration: no rate history could be read from {} - minutes curtailed on its negative rates (curtail_on_negative_export_price) stay in the calibration and may read as low generation; check your recorder keeps it".format(
                    entity_id
                )
            )
        return rates

    def pv_calibration_scan(self, days, tracked=True):
        """
        The last `days` complete days of history as calibration evidence, {local date: {"slots": {minute of day: [forecast kWh,
        actual kWh]}, "peak_kw", "clipped_minutes"}}, or None when the forecast history or the pv_today history could not be read
        (the forecast is read first, so a site whose forecast sensor is not recorded never pays for the long pv_today read).

        The forecast is the uncalibrated one with pv_scaling taken back out, so a later pv_scaling change applies to the whole
        store at once. The actual is as measured; a slot with minutes at the inverter's clipping ceiling also carries those
        minutes' forecast and measured energy, so the fit imputes them (pv_calibration.slot_actual) at the pv_scaling then
        current. peak_kw is the measured peak. A day is kept only when the pv_today history reaches its start and the
        forecast history spans it, so a partly recorded day cannot read as forecast error.
        """
        if self.pv_scaling <= 0:
            self.log("SolarAPI: PV Calibration: pv_scaling is {} - there is no forecast to calibrate against, so no evidence was scanned".format(self.pv_scaling))
            return {}
        reader_kwargs = {} if tracked else {"tracked": False}
        # The uncalibrated forecast, never the calibrated h0 state (GH#5116), by minutes ago. Read a day further back than the
        # days scanned: the minute data is cut to the whole days its history spans, so days + 1 from mid-day misses part of the oldest day
        pv_forecast, pv_forecast_days = history_attribute_to_minute_data(self.now_utc_exact, prune_today(self.pv_forecast_history(days + 2, tracked=tracked), self.now_utc_exact, self.midnight_utc, prune=False, intermediate=True), whole_span=True)
        if not pv_forecast:
            # A failed read, not an empty one: returning None keeps the first scan's full-length read for the retry. Read first,
            # so a site whose forecast sensor is not recorded does not repeat the long generation read every retry
            self.log("Warn: SolarAPI: PV Calibration: no forecast history could be read, so no evidence was scanned")
            return None
        pv_today_hist = self.base.minute_data_import_export(days + 1, self.now_utc, "pv_today", required_unit="kWh", pad=False, **reader_kwargs)
        if not pv_today_hist:
            self.log("Warn: SolarAPI: PV Calibration: no pv_today history could be read, so no evidence was scanned")
            return None
        oldest_minute = max(pv_today_hist.keys())

        # pv_today (cumulative kWh by minutes ago) into kW for each minute. The 7-day calibration put each 5-minute increment on the
        # 5 minutes before the ones it was measured over; here it is on its own minutes, so generation and forecast line up
        current_value = None
        pv_power_hist = {}
        for minute in range(oldest_minute - 5, -5, -5):
            current_value = pv_today_hist.get(minute, current_value)
            next_value = pv_today_hist.get(minute - 5, current_value)
            if current_value is None or next_value is None:
                continue
            power_amount = max(0, next_value - current_value) * 60.0 / 5.0
            # The increment from `minute` to `minute - 5` minutes ago was generated in the minutes keyed minute .. minute - 4
            for sub_minute in range(0, 5):
                pv_power_hist[minute - sub_minute] = power_amount

        pv_power_hist_calibrate = self.impute_clipped_pv_history(pv_power_hist, pv_forecast)
        oldest_forecast_minute = max(pv_forecast.keys()) if pv_forecast else -1

        # Minutes curtailed under curtail_on_negative_export_price drop out of both the forecast and the actual, so each slot
        # compares the two over the same minutes (issue #3986). The rate history is only read when the feature is on
        curtailed_minutes = set()
        if self.curtail_mode != CURTAIL_MODE_OFF:
            export_rates = self.curtail_rate_history(self.prefix + ".rates_export", days + 2, tracked=tracked)
            import_rates = self.curtail_rate_history(self.prefix + ".rates", days + 2, tracked=tracked) if self.curtail_mode == CURTAIL_MODE_EXCESS_NEGATIVE_BUY else {}
            for minute in set(pv_forecast) | set(pv_power_hist_calibrate):
                if self.minute_curtailed(export_rates.get(minute), import_rates.get(minute)):
                    curtailed_minutes.add(minute)
            if curtailed_minutes:
                self.log("SolarAPI: PV Calibration: leaving out {} curtailed minutes (negative rates, curtail_on_negative_export_price)".format(len(curtailed_minutes)))

        slot_minutes = self.plan_interval_minutes
        per_day = {}
        # minutes_now is local wall-clock time and the history is keyed by real minutes, so a minute's local time is shifted by
        # however much the UTC offset then differs from now's: zero except across a clock change (GH#5760)
        offset_now = self.now_utc.astimezone(self.local_tz).utcoffset() if self.local_tz else None
        offset_cache = {}

        def clock_shift(minutes_ago):
            """Minutes to add to minutes_now - minutes_ago to get the local wall-clock time of that minute."""
            if offset_now is None:
                return 0
            hour = minutes_ago // 60
            if hour not in offset_cache:
                offset_then = (self.now_utc - timedelta(minutes=hour * 60)).astimezone(self.local_tz).utcoffset()
                offset_cache[hour] = int((offset_then - offset_now).total_seconds() // 60)
            return offset_cache[hour]

        def local_midnight_minutes_ago(days_prev):
            """
            Minutes ago of the local midnight that started the day days_prev days ago, on the same minutes_now basis as the
            slots above, with the UTC offset taken at that midnight itself - not at a point an hour either side of it, which
            on a clock-change day can fall on the wrong side of the change.
            """
            minutes_ago = self.minutes_now + days_prev * 24 * 60
            if offset_now is None:
                return minutes_ago
            local_date = self.now_utc.astimezone(self.local_tz).date() - timedelta(days=days_prev)
            naive = datetime.combine(local_date, datetime.min.time())
            midnight = self.local_tz.localize(naive) if hasattr(self.local_tz, "localize") else naive.replace(tzinfo=self.local_tz)
            return minutes_ago + int((midnight.utcoffset() - offset_now).total_seconds() // 60)

        for source, field in ((pv_forecast, "forecast"), (pv_power_hist_calibrate, "actual")):
            for minute, value in source.items():
                minute_absolute = self.minutes_now - minute + clock_shift(minute)
                if minute_absolute >= 0:
                    continue
                days_prev = (-minute_absolute + 24 * 60 - 1) // (24 * 60)  # 00:00 yesterday is day 1, 23:59 two days ago is day 2
                if days_prev > days:
                    continue
                slot = (minute_absolute % (24 * 60)) // slot_minutes * slot_minutes
                record = per_day.setdefault(days_prev, {"forecast": {}, "actual": {}, "clip_forecast": {}, "clip_measured": {}, "peak": 0.0, "clipped": 0, "kept_slots": set(), "curtailed_slots": set()})
                if minute in curtailed_minutes:
                    record["curtailed_slots"].add(slot)
                    continue
                record["kept_slots"].add(slot)
                if field == "forecast":
                    record["forecast"][slot] = record["forecast"].get(slot, 0.0) + value / 60.0
                    continue
                # The measured actual is stored, and a clipped minute's imputed value (the forecast) separately, so the fit can
                # impute again at whatever pv_scaling is current then
                measured = pv_power_hist.get(minute, 0.0)
                record["actual"][slot] = record["actual"].get(slot, 0.0) + measured / 60.0
                if measured > 0:
                    record["first_generation"] = max(record.get("first_generation", -1), minute)
                record["peak"] = max(record["peak"], measured)
                if value != measured:
                    record["clipped"] += 1
                    record["clip_forecast"][slot] = record["clip_forecast"].get(slot, 0.0) + value / 60.0
                    record["clip_measured"][slot] = record["clip_measured"].get(slot, 0.0) + measured / 60.0

        evidence = {}
        for days_prev, record in per_day.items():
            day_start_minutes_ago = local_midnight_minutes_ago(days_prev)
            # The pv_today history must reach the start of the day (a partly recorded day would read as forecast error), and the
            # forecast history must span it; the forecast itself may leave out zero periods, so its slots are not counted
            if oldest_minute < day_start_minutes_ago or days_prev > pv_forecast_days:
                continue
            # Nor a day whose forecast history starts after its generation does (Predbat installed part-way through a day on a
            # system whose generation history is older): only the later slots could be compared, and their ratio is not the day's
            if record.get("first_generation", -1) > oldest_forecast_minute:
                continue
            # Only the slots from the start of the forecast history on, so a day whose forecast history starts part-way through
            # compares its forecast and its generation over the same slots; after that start a slot with no forecast is a zero
            # the sensor did not record
            slots = {}
            for slot in range(0, 24 * 60, slot_minutes):
                if day_start_minutes_ago - slot > oldest_forecast_minute:
                    continue
                # A slot curtailed throughout has nothing left to compare, so it is left out rather than stored as a zero
                if slot in record["curtailed_slots"] and slot not in record["kept_slots"]:
                    continue
                pair = [dp4(record["forecast"].get(slot, 0.0) / self.pv_scaling), dp4(record["actual"].get(slot, 0.0))]
                if slot in record["clip_forecast"]:
                    pair += [dp4(record["clip_forecast"][slot] / self.pv_scaling), dp4(record["clip_measured"][slot])]
                slots[slot] = pair
            if not slots:
                continue
            day = pv_day(self.now_utc, self.minutes_now + (days_prev - 1) * 24 * 60 + 12 * 60, self.local_tz)  # the noon of that day, so DST cannot move it
            evidence[day] = {"slots": slots, "peak_kw": dp4(record["peak"]), "clipped_minutes": record["clipped"]}
        return evidence

    async def pv_calibration_update_evidence(self):
        """
        Keep the calibration evidence (pv_calibration_evidence) up to date: read the store, scan the history when due and
        merge it in, and save. Until a scan has succeeded it reads pv_calibration_history_days; after that it reads the days
        since the last success (at least pv_calibration_scan_days). The last success is saved with the evidence, so a
        restart carries on from it rather than reading the whole history again (unless the store was discarded).

        A scan is due a day after the last success; an hour after a failed read (PV_CALIBRATION_RETRY_MINUTES); just after
        local midnight when yesterday is not stored yet; and at once when the next scan is more than a day ahead, which
        only a host clock moving backwards can cause (daylight saving changes neither now_utc nor the schedule).

        An empty store and a failed read both come back as None, so a store that has never read back is only treated as
        empty once its reads have failed PV_CALIBRATION_LOAD_ATTEMPTS times over PV_CALIBRATION_LOAD_WAIT_MINUTES: until
        then a save waits, so a storage outage cannot replace the evidence with one scan. It is saved at least daily even
        when unchanged, so its expiry keeps moving.
        """
        settings = self.pv_calibration_settings()
        history_days = settings["history_days"]
        today = pv_day(self.now_utc, 0, self.local_tz)
        slot_minutes = self.plan_interval_minutes
        storage = self.storage
        save = self.pv_calibration_pending_save
        merged_on_load = False

        async def load_store():
            """Read the stored evidence into pv_calibration_evidence; True when a read returned data."""
            nonlocal merged_on_load
            if not storage:
                self.pv_calibration_loaded = True
                return False
            data = None
            try:
                data = await storage.load("solcast", PV_CALIBRATION_STORE_KEY)
            except Exception as e:
                self.log("Warn: SolarAPI: PV Calibration: failed to load the stored evidence: {}".format(e))
            if not isinstance(data, dict):
                return False
            self.pv_calibration_loaded = True
            discarded = data.get("slot_minutes") != slot_minutes
            if discarded:
                self.log("SolarAPI: PV Calibration: the stored evidence was recorded in {} minute slots, not {}, so it is discarded and rebuilt from history".format(data.get("slot_minutes"), slot_minutes))
                stored = {}
                merged_on_load = True
            else:
                stored = clean_pv_calibration_evidence(data.get("days"))
            if self.pv_calibration_evidence:
                # Days scanned while the store could not be read are kept, the stored days merged under them, and saved
                stored = merge_pv_calibration_evidence(stored, self.pv_calibration_evidence, today, history_days)
                merged_on_load = True
            self.pv_calibration_evidence = merge_pv_calibration_evidence(stored, {}, today, history_days)
            # The last successful scan, so the first scan after a restart reads only the days since then
            # (not for a discarded store: its last success describes evidence that is gone, and the rebuild must read it all)
            if not discarded and self.pv_calibration_last_success is None and isinstance(data.get("last_success"), str):
                try:
                    self.pv_calibration_last_success = strptime_aware(data["last_success"], TIME_FORMAT)
                except ValueError:
                    pass
            return True

        if not self.pv_calibration_loaded:
            await load_store()
        if self.pv_calibration_evidence is None:
            self.pv_calibration_evidence = {}

        # Due a day after the last success (an hour after a failure), and also once the local date has moved on and yesterday
        # is not stored yet, so a completed day is calibrated from that morning rather than whenever the daily scan falls
        yesterday = (date.fromisoformat(today) - timedelta(days=1)).isoformat()
        new_day = self.pv_calibration_last_success is not None and pv_day(self.pv_calibration_last_success, 0, self.local_tz) < today and yesterday not in self.pv_calibration_evidence
        # A next scan more than a day ahead means the host clock moved back since it was set (NTP on a container with no RTC,
        # a VM restore - not daylight saving, which moves neither now_utc nor the schedule): don't wait for it
        clock_moved_back = self.pv_calibration_next_scan is not None and self.pv_calibration_next_scan - self.now_utc > timedelta(minutes=PV_CALIBRATION_SCAN_MINUTES)
        due = self.pv_calibration_next_scan is None or self.now_utc >= self.pv_calibration_next_scan or new_day or clock_moved_back
        # The scan leaves out curtailed minutes by curtail_mode, which Predbat reads with the rest of its settings after the
        # Solar component has started. Scanned before then (the first cycle after a restart) it would store the recent days
        # with their curtailed minutes in, so it waits for the settings; the stored evidence is used meanwhile (issue #3986)
        if due and not self.curtail_mode_known:
            due = False
            self.pv_calibration_scan_status = "waiting for Predbat's settings"
            self.log("SolarAPI: PV Calibration: history scan waits until Predbat has read its settings (curtailment mode)")
        if due:
            self.pv_calibration_last_scan = self.now_utc
            days = pv_calibration_scan_length(self.pv_calibration_last_success, self.now_utc, history_days, settings["scan_days"])
            try:
                scanned = self.pv_calibration_scan(days, tracked=False)
            except Exception as e:
                self.log("Warn: SolarAPI: PV Calibration: the history scan failed: {}".format(e))
                scanned = None
            if scanned is None:
                # The stored evidence is left alone
                self.pv_calibration_next_scan = self.now_utc + timedelta(minutes=PV_CALIBRATION_RETRY_MINUTES)
                self.pv_calibration_scan_status = "history unavailable, retry at {}".format(self.pv_calibration_next_scan.astimezone(self.local_tz).strftime("%H:%M") if self.local_tz else self.pv_calibration_next_scan.strftime("%H:%M"))
            else:
                self.pv_calibration_last_success = self.now_utc
                self.pv_calibration_next_scan = self.now_utc + timedelta(minutes=PV_CALIBRATION_SCAN_MINUTES)
                merged = merge_pv_calibration_evidence(self.pv_calibration_evidence, scanned, today, history_days)
                save = save or merged != self.pv_calibration_evidence
                self.pv_calibration_evidence = merged
                self.pv_calibration_scan_status = "ok: {} days scanned, {} stored".format(len(scanned), len(merged))
                self.log("SolarAPI: PV Calibration: scanned {} days of history ({} usable), {} days of evidence stored".format(days, len(scanned), len(merged)))
        else:
            # Age out days past the retention even between scans
            self.pv_calibration_evidence = merge_pv_calibration_evidence(self.pv_calibration_evidence, {}, today, history_days)
        save = save or merged_on_load

        failures = self.pv_calibration_load_failures
        if self.pv_calibration_loaded:
            failures.clear()
        else:
            failures.append(self.now_utc)
        last_save = self.pv_calibration_last_save
        if self.pv_calibration_loaded and self.pv_calibration_evidence and (last_save is None or (self.now_utc - last_save) >= timedelta(minutes=PV_CALIBRATION_RESAVE_MINUTES)):
            save = True
        store_ready = self.pv_calibration_loaded or (len(failures) >= PV_CALIBRATION_LOAD_ATTEMPTS and (self.now_utc - failures[0]) >= timedelta(minutes=PV_CALIBRATION_LOAD_WAIT_MINUTES))
        self.pv_calibration_pending_save = bool(save and storage and not store_ready)
        if save and storage and store_ready:
            if not self.pv_calibration_loaded:
                self.log("Info: SolarAPI: PV Calibration: the stored evidence has not read back for {} cycles, treating the store as empty".format(len(failures)))
                self.pv_calibration_loaded = True
                failures.clear()
            document = {
                "slot_minutes": slot_minutes,
                "days": {day: {"slots": {str(minute): pair for minute, pair in record["slots"].items()}, "peak_kw": record.get("peak_kw", 0), "clipped_minutes": record.get("clipped_minutes", 0)} for day, record in self.pv_calibration_evidence.items()},
                "updated": self.now_utc.strftime(TIME_FORMAT),
                "last_scan": self.pv_calibration_last_scan.strftime(TIME_FORMAT) if self.pv_calibration_last_scan else None,
                "last_success": self.pv_calibration_last_success.strftime(TIME_FORMAT) if self.pv_calibration_last_success else None,
            }
            try:
                if await storage.save("solcast", PV_CALIBRATION_STORE_KEY, document, format="json", expiry=self.now_utc + timedelta(days=PV_CALIBRATION_STORE_EXPIRY_DAYS)):
                    self.pv_calibration_last_save = self.now_utc
                else:
                    self.log("Warn: SolarAPI: PV Calibration: failed to save the evidence")
            except Exception as e:
                self.log("Warn: SolarAPI: PV Calibration: failed to save the evidence: {}".format(e))

    def pv_clipping_ceiling_kw(self):
        """
        Return the power in kW above which this system's PV generation is clipped, or 0 if it is not known.

        A hybrid inverter caps PV at its AC limit (inverter_limit, summed across inverters); it can pass
        more while charging the battery from DC, but generation at the limit is where clipping starts. An
        AC-coupled array has its own PV inverter, so the battery inverter's limit says nothing about it and
        only a configured pv_ac_limit applies.

        Only a configured limit counts. Inverter falls back to a standing default when inverter_limit is not
        set, which is fine for the plan but would be a guess here: a larger unconfigured system would have its
        real generation above the guess taken as clipped. So with no inverter_limit the ceiling is unknown.
        """
        if self.get_arg("inverter_hybrid", True):
            limit_w = self.get_arg("inverter_limit", 0.0, combine=True, required_unit="W") or 0
        else:
            limit_w = self.get_arg("pv_ac_limit", 0.0) or 0
        return max(limit_w / 1000.0, 0)

    def impute_clipped_pv_history(self, pv_power_hist, pv_forecast):
        """
        Return a copy of pv_power_hist (kW by minutes ago) in which samples the inverter clipped take the forecast.

        Clipped energy is never generated, so no sensor records it: a sample at the clipping ceiling says only
        that the array made at least that much. Taken as exact, a sunny week on an array that out-produces its
        inverter reads as over-forecast, and calibration scales the next sunny day down - hiding the clipping
        the planner should be making room for in the battery. So a sample at the ceiling (within
        PV_CALIBRATION_CLIP_MARGIN) under a forecast above it is treated as if the forecast had been right.
        Taking the actual as the forecast, rather than the forecast as the actual, keeps the slot and day
        ratios - which are ratios of sums - the same as they would have been without the inverter limit.
        Samples below the ceiling, and those that beat the forecast, are left alone.
        """
        ceiling_kw = self.pv_clipping_ceiling_kw()
        if ceiling_kw <= 0:
            return pv_power_hist
        threshold_kw = ceiling_kw * PV_CALIBRATION_CLIP_MARGIN
        imputed = dict(pv_power_hist)
        clipped_minutes = 0
        for minute, actual_kw in pv_power_hist.items():
            forecast_kw = pv_forecast.get(minute)
            if forecast_kw is not None and actual_kw >= threshold_kw and forecast_kw > actual_kw:
                imputed[minute] = forecast_kw
                clipped_minutes += 1
        if clipped_minutes:
            self.log("SolarAPI: PV Calibration: {} minutes of history at the {}kW clipping ceiling taken as the forecast rather than as forecast error".format(clipped_minutes, dp2(ceiling_kw)))
        return imputed

    def pv_calibration(self, pv_forecast_minute, pv_forecast_minute10, pv_forecast_minute90, pv_forecast_data, create_pv10, divide_by, max_kwh, forecast_days, period=None, calibrate_band=False):
        """
        Perform PV calibration based on historical data and forecast data.
        This will adjust the forecast data based on historical PV production and forecast data.
        It will also create pv_estimate10 and pv_estimate90 data if create_pv10 is True.
        calibrate_band is for a provider that supplies its own pv_estimate10/pv_estimate90 (so
        create_pv10 is False): they are kept, and moved with P50 by whatever calibration and array
        ceiling were applied to it, so they keep the provider's ratio to the P50 that is returned.
        """
        # If no period is given, default to the plan interval (backward-compatible for unit tests).
        if period is None:
            period = self.plan_interval_minutes
        # Number of plan-interval slots that span one forecast entry period.
        # For 30-min plan slots with a 60-min forecast (Open-Meteo) this is 2,
        # for 30-min plan slots with a 30-min forecast (Solcast) this is 1.
        # Use ceiling so partial forecast periods are fully covered rather than rounded down.
        if period % self.plan_interval_minutes != 0:
            self.log("Warn: SolarAPI: PV calibration forecast period {} does not divide evenly into plan interval {} - using ceiling slot coverage".format(period, self.plan_interval_minutes))
        slots_per_period = max(1, int(math.ceil(period / self.plan_interval_minutes)))

        # The factors come from the stored evidence (pv_calibration_update_evidence keeps it up to date). With no store yet,
        # or an empty one, the history is read directly, as calibration always did, so a fresh install still calibrates.
        settings = self.pv_calibration_settings()
        self.pv_calibration_settings_used = settings
        evidence = self.pv_calibration_evidence
        if evidence is None:
            # Only a direct call (no evidence update has run): fetch_pv_forecast always updates the store first, which scans
            # untracked and leaves at least an empty dict, so a forecast refresh never repeats the long read here
            self.log("SolarAPI: PV Calibration: no evidence update has run, reading {} days of history".format(settings["history_days"]))
            try:
                evidence = self.pv_calibration_scan(settings["history_days"]) or {}
            except Exception as e:
                self.log("Warn: SolarAPI: PV Calibration: the history scan failed: {}".format(e))
                evidence = {}
        today = pv_day(self.now_utc, 0, self.local_tz)
        model = fit_pv_calibration(evidence, today, self.pv_scaling, settings["half_life"], settings["shrink"], settings["shrink_slot"], self.plan_interval_minutes)
        self.pv_calibration_model = model
        enabled_calibration = model is not None
        if not enabled_calibration:
            self.log("SolarAPI: PV Calibration: Not enough valid days of evidence for calibration ({} days stored, at least {} valid days needed)".format(len(evidence), PV_CALIBRATION_MIN_DAYS))

        # The P10/P90 band and the observed peak come from the last PV_CALIBRATION_BAND_DAYS days, as they did before the store
        worst_day_scaling, best_day_scaling, average_day_scaling = band_scaling(evidence, today, self.pv_scaling, PV_CALIBRATION_BAND_DAYS, PV_CALIBRATION_MIN_DAYS)
        if worst_day_scaling is None or not enabled_calibration:
            # Fewer than PV_CALIBRATION_MIN_DAYS valid days in the band window (a mostly down week after older good days), or no
            # calibration: the default band, as the 7-day calibration used when it had too few days
            worst_day_scaling = 0.7
            best_day_scaling = 1.3
        max_pv_power_hist = evidence_peak_kw(evidence, today, PV_CALIBRATION_BAND_DAYS, self.pv_scaling)
        self.log(
            "SolarAPI: PV Calibration: Worst day scaling factor {}, best day scaling factor {} average day scaling factor {} max historical power {}".format(dp2(worst_day_scaling), dp2(best_day_scaling), dp2(average_day_scaling), dp2(max_pv_power_hist))
        )
        self.pv_calibration_worst_scaling = worst_day_scaling
        self.pv_calibration_best_scaling = best_day_scaling
        self.pv_calibration_average_scaling = average_day_scaling

        slot_adjustment = {}
        for slot in range(0, 24 * 60, self.plan_interval_minutes):
            slot_adjustment[slot] = dp4(model["adj"].get(slot, model["total"])) if enabled_calibration else 1.0
        total_adjustment = dp4(model["total"]) if enabled_calibration else 1.0
        self.pv_calibration_total_adjustment = total_adjustment
        m = metrics()
        m.pv_scaling_worst.set(worst_day_scaling)
        m.pv_scaling_best.set(best_day_scaling)
        m.pv_scaling_total.set(total_adjustment)
        if enabled_calibration:
            self.log(
                "SolarAPI: PV Calibration: day factor {} (unshrunk {}, se {}) from {} days ({} down), half-life {} days, shrink {}/{}, slot adjustments {}, max_kwh {}, divide_by {}".format(
                    dp4(model["total"]), dp4(model["raw_total"]), dp4(model["se_day"]), len(model["days_used"]), len(model["down_days"]), settings["half_life"], settings["shrink"], settings["shrink_slot"], slot_adjustment, max_kwh, divide_by
                )
            )

        # Work out the total forecast for each future day going forward.
        # Sum unrounded: a dull-day minute is well under 0.01 kWh, so rounding each addition would just count minutes (GH#5690)
        days_forecast_total = {}
        days_forecast_total_scaled_slot = {}
        for minute in range(0, max(pv_forecast_minute.keys()) + 1):
            day = int(minute / (24 * 60))
            if day < forecast_days:
                slot = (int(minute / self.plan_interval_minutes) * self.plan_interval_minutes) % (24 * 60)
                pv_value = pv_forecast_minute.get(minute, 0)
                days_forecast_total[day] = days_forecast_total.get(day, 0) + pv_value
                days_forecast_total_scaled_slot[day] = days_forecast_total_scaled_slot.get(day, 0) + pv_value * slot_adjustment.get(slot, 1.0)

        # Decide on the per day scaling factor
        days_use_scaling = {}
        for day in days_forecast_total:
            total_day = days_forecast_total.get(day, 0)
            total_day_scaled_slot = days_forecast_total_scaled_slot.get(day, 0)
            scaling_applied = dp4(total_day_scaled_slot / total_day if total_day > 0.01 else 1.0)
            days_use_scaling[day] = dp4(total_adjustment / scaling_applied if scaling_applied > 0.01 else 1.0)

        self.log(
            "SolarAPI: PV Calibration: Days forecast total {}, days forecast total scaled by slot adjustments {}, days use scaling {}".format(
                {day: dp2(total) for day, total in days_forecast_total.items()}, {day: dp2(total) for day, total in days_forecast_total_scaled_slot.items()}, days_use_scaling
            )
        )

        pv_forecast_minute_adjusted = {}
        for minute in range(0, max(pv_forecast_minute.keys()) + 1):
            day = int(minute / (24 * 60))
            use_scaling_day = days_use_scaling.get(day, 1.0)
            pv_value = pv_forecast_minute.get(minute, 0)
            slot = (int(minute / self.plan_interval_minutes) * self.plan_interval_minutes) % (24 * 60)
            pv_forecast_minute_adjusted[minute] = pv_value * slot_adjustment.get(slot, 1.0) * use_scaling_day

        pv_estimateCL = {}
        pv_estimate10 = {}
        pv_estimate90 = {}
        # Cap the calibrated forecast so calibration cannot scale it above what the array can
        # physically produce. The ceiling is the declared array capacity (max_kwh, which is
        # kwp * efficiency - NOT the inverter rating) plus 20% headroom, since cloud-edge
        # enhancement and cool cells briefly push an array above its nameplate. The ceiling is
        # never below the observed peak: measured generation is direct evidence and beats a
        # declared figure, which is often understated (users enter the inverter size, or one
        # string of two).
        #
        # Within that ceiling each slot is allowed up to the larger of the observed peak and
        # that slot's own pre-scaling forecast, so the cap only ever limits scaling upwards and
        # never clips the raw forecast itself - otherwise a dull week would suppress the first
        # sunny day. Because the ceiling and the inner max are both >= observed_slot, the cap
        # can never fall below observed generation.
        #
        # max_pv_power_forecast is deliberately NOT used here: it is a past forecast read back from
        # sensor history (pv_forecast_history), not measured generation, so it is no evidence of what the
        # array can actually produce. Until GH#5116 it was worse than that - it was read from h0's state,
        # which is the calibrated forecast, so including it made the cap depend on its own previous result.
        observed_slot = max_pv_power_hist / 60 * self.plan_interval_minutes
        ceiling_slot = max(1.2 * max_kwh, max_pv_power_hist) / 60 * self.plan_interval_minutes
        capped_slots = 0
        raw_exceeds_ceiling_slots = 0
        raw_exceeds_ceiling_peak = 0
        # Per-slot best_day_scaling for the planner's p90 series, held back so the create_pv10 block
        # below can apply the same ceiling this loop applies to the published pv_estimate90.
        slot_best_scaling = {}
        # The user's switch, as opposed to enabled_calibration above which is "enough history to
        # calibrate from". It picks the series returned as P50, and so the one the band is built on.
        calibration_on = self.get_arg("metric_pv_calibration_enable", default=True)
        # The raw forecast as the planner gets it with calibration off: unscaled, but still held to
        # the array ceiling in the loop below. A copy, so the caller's series is left alone.
        pv_forecast_minute_raw = dict(pv_forecast_minute)
        for minute in range(0, max(pv_forecast_minute.keys()) + 1, self.plan_interval_minutes):
            pv_value = 0
            raw_value = 0
            for offset in range(0, self.plan_interval_minutes, 1):
                pv_value += pv_forecast_minute_adjusted.get(minute + offset, 0)
                raw_value += pv_forecast_minute.get(minute + offset, 0)
            if raw_value > ceiling_slot:
                raw_exceeds_ceiling_slots += 1
                raw_exceeds_ceiling_peak = max(raw_exceeds_ceiling_peak, raw_value)
            capped_data = min(ceiling_slot, max(observed_slot, raw_value))
            # Derive all three published series from the capped P50 so they agree with the
            # planner series built below from the (also capped) pv_forecast_minute_adjusted.
            # pv_estimate10 needs no clamp at all: worst_day_scaling is clamped to at most 1.0
            # above, so capped_p50 * worst_day_scaling <= capped_p50 <= capped_data always holds.
            # pv_estimate90 keeps a clamp because best_day_scaling can exceed 1.0 (up to 2.0, and
            # 1.3 by default when calibration is off), so the optimistic case can genuinely exceed
            # what the array can physically produce.
            #
            # That clamp is against ceiling_slot, the physical ceiling, NOT against capped_data.
            # capped_data is min(ceiling_slot, max(observed_slot, raw_value)), so it collapses to the
            # raw forecast itself whenever the raw forecast sits below the ceiling - and capped_p50
            # then equals capped_data, making the clamp bite at exactly 1.0 and erasing the upside
            # entirely. On a system whose forecast is comfortably inside its array limit (the normal
            # case) that would leave pv90 identical to nominal, silently: the scenario would still be
            # simulated and still cost planning time while measuring nothing on the axis it exists
            # for. Only the array limit may cap the upside case.
            capped_p50 = min(pv_value, capped_data)
            pv_estimateCL[minute] = dp4(capped_p50)

            # The 10%/90% band is a scaling of whichever series is handed to the planner as P50:
            # the capped calibrated one, or the raw forecast when the user has switched calibration
            # off. Scaling the calibrated series regardless left the band and its centre line on two
            # different curves, so P10 could sit above P50 and P90 below it (GH#5345).
            #
            # Switching calibration off turns off the scaling, not the array ceiling: a raw forecast
            # above what the array can produce is clipped to ceiling_slot either way (the warning
            # below says as much), so P50 never sits above the ceiling P90 is clamped to.
            band_p50 = capped_p50 if calibration_on else min(raw_value, ceiling_slot)
            pv_estimate10[minute] = dp4(band_p50 * worst_day_scaling)
            pv_estimate90[minute] = dp4(min(band_p50 * best_day_scaling, ceiling_slot))

            # The planner's p90 series (built in the create_pv10 block below from the same
            # per-minute data) must land on the same ceiling as pv_estimate90 above, or the two
            # disagree exactly where the comment above says they must agree. ceiling_slot is kWh per
            # plan interval, so the clamp cannot be applied per minute; record the scaling that
            # holds this slot's p90 total at min(band_p50 * best_day_scaling, ceiling_slot) instead
            # and let the block below scale every minute of the slot by it. An empty slot has no
            # ratio to take, and needs no clamp either - scaling zero by anything stays zero.
            slot_best_scaling[minute] = min(best_day_scaling, ceiling_slot / band_p50) if band_p50 > 0 else best_day_scaling

            # Apply the same cap to the per-minute data the planner consumes. Scale rather than
            # clamp per minute: capped_data is kWh per plan interval, not per minute.
            if pv_value > capped_data and pv_value > 0:
                scale_down = capped_data / pv_value
                for offset in range(0, self.plan_interval_minutes, 1):
                    if (minute + offset) in pv_forecast_minute_adjusted:
                        pv_forecast_minute_adjusted[minute + offset] = dp4(pv_forecast_minute_adjusted[minute + offset] * scale_down)
                capped_slots += 1

            # And the ceiling alone to the raw series used when calibration is switched off.
            if raw_value > ceiling_slot:
                scale_down = ceiling_slot / raw_value
                for offset in range(0, self.plan_interval_minutes, 1):
                    if (minute + offset) in pv_forecast_minute_raw:
                        pv_forecast_minute_raw[minute + offset] = dp4(pv_forecast_minute_raw[minute + offset] * scale_down)

        if capped_slots:
            ceiling_kw = ceiling_slot * 60 / self.plan_interval_minutes
            self.log("SolarAPI: PV Calibration: Capped {} slots to the array ceiling ({}kW observed peak, {}kW ceiling)".format(capped_slots, dp2(max_pv_power_hist), dp2(ceiling_kw)))

        if raw_exceeds_ceiling_slots:
            # The raw forecast (before any calibration scaling) already exceeds the array
            # ceiling on its own - distinct from the capped_slots log above, which can also
            # fire when calibration scaling alone pushes an otherwise-sane raw forecast over
            # the ceiling. This is a config problem: either kwp is under-declared, or
            # pv_scaling has been raised to compensate for an under-declared kwp, which is
            # the wrong knob.
            raw_peak_kw = raw_exceeds_ceiling_peak * 60 / self.plan_interval_minutes
            ceiling_kw = ceiling_slot * 60 / self.plan_interval_minutes
            self.log(
                "Warn: SolarAPI: PV Calibration: Raw forecast exceeds the array ceiling in {} slots (peak {}kW vs {}kW ceiling) - check kwp and pv_scaling (currently {}), forecast is being clipped to the ceiling".format(
                    raw_exceeds_ceiling_slots, dp2(raw_peak_kw), dp2(ceiling_kw), self.pv_scaling
                )
            )

        # Do we use calibrated or raw data? The band below is built from whichever is returned.
        pv_forecast_minute_used = pv_forecast_minute_adjusted if calibration_on else pv_forecast_minute_raw

        # A provider's own band (Open-Meteo's ensemble spread) says how far either side of P50 that
        # particular hour could land, which the flat worst/best day scaling cannot. Keep it, but
        # move it with the P50 it is paired with: calibration says the array produces some multiple
        # of the forecast in this slot, and that holds for the pessimistic and optimistic scenarios
        # as much as the central one. Scaling each minute by used / raw preserves the provider's
        # ratios to P50 and picks up the array cap applied above (the only thing that moves the raw
        # series when calibration is off). P10 is held at or below P50; P90 at or above it and, as
        # for a created P90, no higher than the array ceiling unless P50 itself is.
        if calibrate_band and not create_pv10:
            pv_estimate10 = {}
            pv_estimate90 = {}
            ceiling_minute = ceiling_slot / self.plan_interval_minutes
            for minute in range(0, max(pv_forecast_minute.keys()) + 1):
                raw_minute = pv_forecast_minute.get(minute, 0)
                used_minute = pv_forecast_minute_used.get(minute, 0)
                scale = used_minute / raw_minute if raw_minute > 0 else 1.0
                pv10_minute = dp4(min(pv_forecast_minute10.get(minute, 0) * scale, used_minute))
                pv90_minute = dp4(max(min(pv_forecast_minute90.get(minute, 0) * scale, ceiling_minute), used_minute))
                pv_forecast_minute10[minute] = pv10_minute
                pv_forecast_minute90[minute] = pv90_minute
                slot_start = int(minute / self.plan_interval_minutes) * self.plan_interval_minutes
                pv_estimate10[slot_start] = pv_estimate10.get(slot_start, 0) + pv10_minute
                pv_estimate90[slot_start] = pv_estimate90.get(slot_start, 0) + pv90_minute

        for entry in pv_forecast_data:
            period_start = entry.get("period_start", "")
            if period_start:
                minutes_since_midnight = (strptime_aware(period_start, TIME_FORMAT) - self.midnight_utc).total_seconds() / 60
                slot = int(minutes_since_midnight / self.plan_interval_minutes) * self.plan_interval_minutes

                # Sum all plan-interval slots that fall within this forecast entry's period.
                # When the forecast resolution is coarser than plan_interval_minutes (e.g. 60-min
                # Open-Meteo entries with 30-min plan slots) we must accumulate multiple slots so
                # that the annotated value covers the full entry duration, not just the first half.
                calibrated = 0
                calibrated10 = 0
                calibrated90 = 0
                has_calibrated = False
                has_calibrated10 = False
                has_calibrated90 = False
                for i in range(slots_per_period):
                    s = slot + i * self.plan_interval_minutes
                    v = pv_estimateCL.get(s, None)
                    if v is not None:
                        calibrated += v
                        has_calibrated = True
                    v10 = pv_estimate10.get(s, None)
                    if v10 is not None:
                        calibrated10 += v10
                        has_calibrated10 = True
                    v90 = pv_estimate90.get(s, None)
                    if v90 is not None:
                        calibrated90 += v90
                        has_calibrated90 = True

                # When we store the data we have to reverse the divide_by factor
                if has_calibrated:
                    entry["pv_estimateCL"] = calibrated * divide_by
                if (create_pv10 or calibrate_band) and has_calibrated10:
                    entry["pv_estimate10"] = calibrated10 * divide_by
                if (create_pv10 or calibrate_band) and has_calibrated90:
                    entry["pv_estimate90"] = calibrated90 * divide_by

        # Creation of PV10 data using worst day scaling factor
        if create_pv10:
            capped_best_slots = 0
            for minute in range(0, max(pv_forecast_minute_used.keys()) + 1):
                pv_value = pv_forecast_minute_used.get(minute, 0)
                # Use the worst day scaling factor to create pv_estimate10. No ceiling clamp is
                # needed: worst_day_scaling is capped at 1.0 above, so this can only scale down.
                pv_forecast_minute10[minute] = dp4(pv_value * worst_day_scaling)
                # Use the best day scaling factor to create pv_estimate90, clamped to this slot's
                # array ceiling. best_day_scaling has no floor at 1.0 and reaches 2.0 (1.3 when
                # calibration is disabled), so without the clamp the planner's upside case would
                # predict more solar than the panels can physically produce - and would disagree
                # with the published pv_estimate90 for the very same slot, which is clamped.
                slot_start = int(minute / self.plan_interval_minutes) * self.plan_interval_minutes
                best_scaling_slot = slot_best_scaling.get(slot_start, best_day_scaling)
                if best_scaling_slot < best_day_scaling:
                    capped_best_slots += 1
                pv_forecast_minute90[minute] = dp4(pv_value * best_scaling_slot)
            self.log(
                "SolarAPI: PV Calibration: Created pv_estimate10/pv_estimate90 data using worst day scaling factor {} and best day scaling factor {} ({} minutes held at the array ceiling)".format(
                    dp2(worst_day_scaling), dp2(best_day_scaling), capped_best_slots
                )
            )

        if calibration_on:
            self.log("SolarAPI: PV Calibration: Using calibrated PV data")
        return pv_forecast_minute_used, pv_forecast_minute10, pv_forecast_minute90, pv_forecast_data

    def pack_and_store_forecast(self, pv_forecast_minute, pv_forecast_minute10, pv_forecast_minute90):
        """
        Pack the p50/p10/p90 minute forecast series into sparse minute-keyed dicts and publish them
        as attributes of the raw PV forecast sensor.
        """
        pv_forecast_pack = {}
        pv_forecast_pack10 = {}
        pv_forecast_pack90 = {}

        prev_value = -1
        prev_value10 = -1
        prev_value90 = -1

        for minute in range(0, self.forecast_days * 24 * 60):
            current_value = dp4(pv_forecast_minute.get(minute, 0))
            current_value10 = dp4(pv_forecast_minute10.get(minute, 0))
            current_value90 = dp4(pv_forecast_minute90.get(minute, 0))
            if current_value != prev_value:
                pv_forecast_pack[minute] = current_value
                prev_value = current_value
            if current_value10 != prev_value10:
                pv_forecast_pack10[minute] = current_value10
                prev_value10 = current_value10
            if current_value90 != prev_value90:
                pv_forecast_pack90[minute] = current_value90
                prev_value90 = current_value90

        current_pv_power = dp4(pv_forecast_minute.get(self.minutes_now, 0))

        self.dashboard_item(
            "sensor." + self.prefix + "_pv_forecast_raw",
            state=current_pv_power,
            attributes={
                "friendly_name": "PV Forecast minute data",
                "icon": "mdi:solar-power",
                "relative_time": self.midnight_utc.strftime(TIME_FORMAT),
                "forecast": pv_forecast_pack,
                "forecast10": pv_forecast_pack10,
                "forecast90": pv_forecast_pack90,
                "unit_of_measurement": "kW",
                "device_class": "power",
                "state_class": "measurement",
            },
            app="solar",
        )

    async def log_source_change(self, source):
        """Warn when the configured solar forecast source changes so the PV calibration settling period is visible."""
        if not source:
            return
        if not self.storage:
            return
        stored = await self.storage.load("solcast", "active_forecast_source")
        previous = stored.get("source") if isinstance(stored, dict) else None
        if previous == source:
            return
        if previous:
            self.log("Warn: SolarAPI: Configured solar forecast source changed from {} to {}, PV calibration will settle over the next 7 days".format(previous, source))
        await self.storage.save("solcast", "active_forecast_source", {"source": source}, format="json", expiry=None)

    async def fetch_pv_forecast(self):
        """
        Fetch the PV Forecast data from Solcast
        either via HA or direct to their cloud
        """
        pv_forecast_minute = {}
        pv_forecast_minute10 = {}
        pv_forecast_minute90 = {}
        pv_forecast_data = []
        pv_forecast_total_data = 0
        pv_forecast_total_sensor = 0
        create_pv10 = False
        configured_source = None
        # Which provider genuinely returned pv_forecast_data this call - see the comment where this
        # feeds self.active_forecast_source below. Equal to configured_source in every branch
        # except the two with an internal primary/fallback pair immediately below, where a fallback
        # that actually serves the data must override the primary named by configured_source.
        # configured_source itself is deliberately left untouched by this - it still names the
        # primary for log_source_change()'s settling-period message, a separate, pre-existing
        # concern this task does not change.
        active_source = None
        max_kwh = 9999
        using_ha_data = False
        # Filled by cache_get_url() for every download this call that fell back to an expired cache
        self.stale_forecast_sources = {}
        self.uncached_forecast_sources = []

        if self.forecast_solar and self.forecast_solar_open_meteo_first:
            self.log("SolarAPI: Obtaining solar forecast from Open-Meteo API (primary, Forecast Solar fallback)")
            primary_configs = self.open_meteo_forecast if self.open_meteo_forecast else self.forecast_solar
            pv_forecast_data, max_kwh = await self.download_open_meteo_data(configs=primary_configs)
            divide_by = 30.0
            create_pv10 = True
            configured_source = "open_meteo"
            active_source = "open_meteo"
            if not pv_forecast_data:
                self.log("Warn: SolarAPI: Open-Meteo returned no data, falling back to Forecast Solar")
                pv_forecast_data, max_kwh = await self.download_forecast_solar_data()
                if pv_forecast_data:
                    # The fallback is what actually served this fetch, not the primary named above.
                    active_source = "forecast_solar"
        elif self.forecast_solar:
            self.log("SolarAPI: Obtaining solar forecast from Forecast Solar API")
            pv_forecast_data, max_kwh = await self.download_forecast_solar_data()
            divide_by = 30.0
            create_pv10 = True
            configured_source = "forecast_solar"
            active_source = "forecast_solar"
            if not pv_forecast_data and self.forecast_solar_open_meteo_backup:
                self.log("SolarAPI: Forecast Solar returned no data, falling back to Open-Meteo backup")
                backup_configs = self.open_meteo_forecast if self.open_meteo_forecast else self.forecast_solar
                pv_forecast_data, max_kwh = await self.download_open_meteo_data(configs=backup_configs)
                if pv_forecast_data:
                    # The backup is what actually served this fetch, not the primary named above.
                    active_source = "open_meteo"
        elif self.open_meteo_forecast:
            self.log("SolarAPI: Obtaining solar forecast from Open-Meteo API")
            pv_forecast_data, max_kwh = await self.download_open_meteo_data()
            divide_by = 30.0
            create_pv10 = True
            configured_source = "open_meteo"
            active_source = "open_meteo"
        elif self.solcast_host and self.solcast_api_key:
            self.log("SolarAPI: Obtaining solar forecast from Solcast API")
            pv_forecast_data = await self.download_solcast_data()
            divide_by = 30.0
            configured_source = "solcast"
            active_source = "solcast"
        else:
            self.log("SolarAPI: Using Solcast integration from inside HA for solar forecast")
            using_ha_data = True
            configured_source = "ha_sensors"
            active_source = "ha_sensors"

            # Fetch data from each sensor
            for argname in ["pv_forecast_today", "pv_forecast_tomorrow", "pv_forecast_d3", "pv_forecast_d4"]:
                # We have to re-get the arg here as the regexp wouldn't be resolved earlier
                entity_id = getattr(self, argname, None)

                data, total_data, total_sensor = self.fetch_pv_datapoints(argname, entity_id)
                if data:
                    self.log("SolarAPI: PV Data for {} total {} kWh".format(argname, total_sensor))
                    pv_forecast_data += data

                    if argname == "pv_forecast_today":
                        pv_forecast_total_data += total_data
                        pv_forecast_total_sensor += total_sensor

            # Work out data scale factor so it adds up (New Solcast is in kW but old was kWH)
            factor = 1.0
            if pv_forecast_total_data > 0.0 and pv_forecast_total_sensor > 0.0:
                factor = round((pv_forecast_total_data / pv_forecast_total_sensor), 1)
            # We want to divide the data into single minute slots
            divide_by = dp2(30 * factor)

            # Valid factor values: 1.0 = kWh per slot (any interval), 2.0 = kW per 30-min slot, 4.0 = kW per 15-min slot.
            # Solcast's detailedForecast reports average kW per slot, not kWh, so summing it naively will not equal
            # the sensor's own kWh total by design - factor 2.0/4.0 is the expected, already-compensated-for case,
            # not a data problem (see #2544).
            if factor not in [1.0, 2.0, 4.0]:
                self.log(
                    "Warn: SolarAPI: PV Forecast today adds up to {}, but total sensors add up to {} kWh - this doesn't match either kWh-per-slot or kW-average-per-slot data (factor {}), check your Solcast integration".format(
                        pv_forecast_total_data, pv_forecast_total_sensor, factor
                    )
                )
            else:
                units = "kWh per slot" if factor == 1.0 else "kW average per slot"
                self.log("SolarAPI: PV Forecast today adds up to {} and total sensors add up to {} kWh - detected forecast data is in {} (factor {})".format(pv_forecast_total_data, pv_forecast_total_sensor, units, factor))

        if pv_forecast_data:
            # Recorded only on a successful fetch (this branch), never on the empty-data branch
            # below - a transient failure must not overwrite the last known-good answer to "which
            # provider is actually feeding the plan" - see build_discovery()'s own docstring and
            # this attribute's own comment in initialize(). active_source, not configured_source:
            # in the two primary/fallback branches above, a fallback that actually served the data
            # has already overridden it away from the primary configured_source still names.
            self.active_forecast_source = active_source
            await self.log_source_change(configured_source)

            # Detect the actual period of the forecast data (e.g. 15 or 30 minutes)
            # by examining the time difference between consecutive entries.
            # This ensures 15-minute resolution data is handled correctly.
            period = 30  # Default period in minutes
            if len(pv_forecast_data) >= 2:
                try:
                    t0 = strptime_aware(pv_forecast_data[0]["period_start"], TIME_FORMAT)
                    t1 = strptime_aware(pv_forecast_data[1]["period_start"], TIME_FORMAT)
                    detected_period = int(abs((t1 - t0).total_seconds() / 60))
                    # Sanity-check: only accept periods in the plausible range for forecast data.
                    # Values outside 5–60 minutes (e.g. 1440 if the first two entries span a day
                    # boundary when multiple sensor days are concatenated) are treated as invalid.
                    if 5 <= detected_period <= 60:
                        period = detected_period
                except (ValueError, TypeError, KeyError):
                    pass

            # divide_by was computed assuming 30-minute periods; recalculate it using the actual
            # detected period so that the per-minute kWh values are correctly scaled regardless of
            # the forecast resolution. This applies to every source: the direct API downloaders all
            # emit kWh per slot but the slot length varies (Forecast.Solar uses plan_interval_minutes,
            # Open-Meteo is hourly, Solcast reports PT15M or PT30M), and the HA sensor path carries
            # its own unit factor, which this division preserves.
            factor = divide_by / 30.0
            divide_by = dp2(period * factor)

            if period != 30:
                self.log("SolarAPI: PV Forecast data has {} minute resolution, adjusting calculations".format(period))

            pv_forecast_minute, _ = minute_data(
                pv_forecast_data,
                self.forecast_days,
                self.midnight_utc,
                "pv_estimate",
                "period_start",
                backwards=False,
                divide_by=divide_by,
                scale=self.pv_scaling,
                spreading=period,
            )
            pv_forecast_minute10, _ = minute_data(
                pv_forecast_data,
                self.forecast_days,
                self.midnight_utc,
                "pv_estimate10",
                "period_start",
                backwards=False,
                divide_by=divide_by,
                scale=self.pv_scaling,
                spreading=period,
            )

            # Solcast publishes a real p90; only build the series when at least one entry carries it,
            # otherwise leave it empty so the p50 fallback below applies.
            has_p90 = any("pv_estimate90" in entry for entry in pv_forecast_data)
            if has_p90:
                pv_forecast_minute90, _ = minute_data(
                    pv_forecast_data,
                    self.forecast_days,
                    self.midnight_utc,
                    "pv_estimate90",
                    "period_start",
                    backwards=False,
                    divide_by=divide_by,
                    scale=self.pv_scaling,
                    spreading=period,
                )
            else:
                pv_forecast_minute90 = dict(pv_forecast_minute)

            # Settle the DC array size for the p90 cloud ceiling. max_kwh is already the summed
            # array capacity of whichever provider actually served this fetch, so there is no risk
            # of double-counting a site configured against two providers.
            self.base.resolve_pv_array_kwp(max_kwh)

            # Open-Meteo's ensemble supplies a real spread, so keep the P10 and P90 built from it
            # (calibrated alongside P50) rather than replacing them with ones created from history.
            # active_source, not configured_source: a Forecast.Solar fallback or primary that
            # actually served the data has no band of its own.
            if active_source == "open_meteo" and self.open_meteo_ensemble_band:
                create_pv10 = False
            # Any band the provider supplied (Open-Meteo's ensemble, or Solcast's own P10/P90 from the
            # API or the HA integration) moves with the P50 it was paired with. Left on the raw curve,
            # calibration shifted only P50, so a forecast calibrated down left P90 too high and P10
            # above P50 itself (#5969). A forecast with no band of its own has nothing to move.
            has_band = any("pv_estimate10" in entry or "pv_estimate90" in entry for entry in pv_forecast_data)
            calibrate_band = not create_pv10 and has_band

            # Calibration writes pv_estimateCL and the scaled pv_estimate10/pv_estimate90 back into each
            # entry, so give it copies. The Solcast integration's entries are the HA state cache's own
            # dicts, and left shared every later fetch of the same unchanged forecast started from the
            # band it had already scaled and scaled it again - P90 doubled per fetch (#6049).
            pv_forecast_data = [dict(entry) for entry in pv_forecast_data]

            # Bring the stored calibration evidence up to date (a history scan at most daily), then run calibration on the data
            await self.pv_calibration_update_evidence()
            pv_forecast_minute, pv_forecast_minute10, pv_forecast_minute90, pv_forecast_data = self.pv_calibration(
                pv_forecast_minute, pv_forecast_minute10, pv_forecast_minute90, pv_forecast_data, create_pv10, divide_by / period, max_kwh, self.forecast_days, period, calibrate_band=calibrate_band
            )
            self.publish_pv_stats(pv_forecast_data, divide_by / period, period)
            self.pack_and_store_forecast(pv_forecast_minute, pv_forecast_minute10, pv_forecast_minute90)
            if self.stale_forecast_sources:
                # The plan still gets the cached forecast, but a failed refresh is not a success: leaving the
                # stamp alone lets the component's 60-minute liveness bound report it unhealthy if it persists (#6551).
                self.log("Warn: SolarAPI: {}".format(self.health_message()))
            else:
                self.update_success_timestamp()
            self.last_fetched_timestamp = self.now_utc_exact
            self.empty_ha_read_timestamp = None
        else:
            if using_ha_data:
                self.log("Warn: SolarAPI: No solar forecast data was returned from HA sensors.")
            else:
                self.log("Warn: SolarAPI: No solar data was returned.")
            self.last_fetched_timestamp = self.now_utc_exact
            # A configured HA sensor that is not populated yet (Solcast still loading after a restart) is
            # worth re-reading soon: it is a local read with no API quota. With no source configured at all
            # (battery-only installs) or a cloud API that failed, keep waiting for the normal interval.
            if using_ha_data and any(getattr(self, argname, None) for argname in FORECAST_ENTITY_ARGS):
                self.empty_ha_read_timestamp = self.now_utc_exact
            else:
                self.empty_ha_read_timestamp = None
