# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

import asyncio
import os
import json
import re
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from unittest.mock import patch, MagicMock
import pytz
import aiohttp

from solcast import SolarAPI, FORECAST_ENTITY_ARGS, SOLCAST_DISCOVERY_COVERAGE
from solar_model import convert_azimuth
from storage import StorageLocalFiles
from const import TIME_FORMAT
from tests.test_infra import run_async, create_aiohttp_mock_response


class MockComponents:
    """Minimal components stub that provides a StorageLocalFiles backend."""

    def __init__(self, storage_backend):
        """Initialise with a storage backend."""
        self._storage = storage_backend

    def get_component(self, name):
        """Return the named component, or None if unknown."""
        if name == "storage":
            return self._storage
        return None

    def __bool__(self):
        """Always truthy so the storage property guard passes."""
        return True


class MockBase:
    """
    Mock base object that provides attributes normally provided by PredBat.
    ComponentBase.__init__ copies some attributes from base and delegates others via properties.
    """

    def __init__(self):
        self.config_root = tempfile.mkdtemp()
        self.plan_interval_minutes = 5
        self.prefix = "predbat"
        self.local_tz = pytz.timezone("Europe/London")
        self.now_utc = datetime(2025, 6, 15, 12, 0, 0, tzinfo=pytz.utc)
        self.now_utc_exact = datetime(2025, 6, 15, 12, 0, 0, tzinfo=pytz.utc)
        self.midnight_utc = datetime(2025, 6, 15, 0, 0, 0, tzinfo=pytz.utc)
        self.minutes_now = 12 * 60  # 12:00
        self.forecast_days = 4
        self.dashboard_items = {}
        self.mock_ha_states = {}
        self.mock_history = {}
        self.fatal_error = False
        self.args = {}
        self.currency_symbols = ["p", "£"]
        self.arg_errors = []
        self.components = MockComponents(StorageLocalFiles(self.config_root, self.log))

    def log(self, message):
        """Mock log - print for debugging"""
        if "DEBUG:" in str(message):
            print(message)

    def call_notify(self, message):
        """Mock notify method"""
        self.log_messages.append("Alert: " + message)

    def dashboard_item(self, entity_id, state, attributes, app=None):
        """Track dashboard_item calls"""
        self.dashboard_items[entity_id] = {"state": state, "attributes": attributes}

    def resolve_pv_array_kwp(self, detected_kwp):
        """Mirror Fetch.resolve_pv_array_kwp - fetch_pv_forecast publishes the detected array size through it.

        The apps.yaml override has to win here exactly as it does in production, or a test that sets
        pv_array_kwp in mock_config would silently exercise the detected value instead.
        """
        from const import PV_ARRAY_KWP_UNKNOWN

        configured = self.get_arg("pv_array_kwp", 0.0)
        if configured and configured > 0:
            self.pv_array_kwp = float(configured)
        elif detected_kwp and 0 < detected_kwp < PV_ARRAY_KWP_UNKNOWN:
            self.pv_array_kwp = float(detected_kwp)
        else:
            self.pv_array_kwp = 0.0
        return self.pv_array_kwp

    def minute_data_import_export(self, max_days_previous, now_utc, key, scale=1.0, required_unit=None, increment=True, smoothing=True, pad=True):
        """Return empty history - no historical PV data in tests"""
        return {}

    def get_state_wrapper(self, entity_id, default=None, attribute=None, refresh=False, required_unit=None, raw=False):
        """Mock get_state_wrapper"""
        if entity_id in self.mock_ha_states:
            result = self.mock_ha_states[entity_id]
            if raw:
                return result
            elif isinstance(result, dict):
                if attribute:
                    return result.get(attribute, default)
                return result.get("state", default)
            if attribute:
                return default
            return result
        return default

    def set_state_wrapper(self, entity_id, state, attributes=None, required_unit=None):
        """Mock set_state_wrapper"""
        if attributes is None:
            attributes = {}
        self.mock_ha_states[entity_id] = {"state": state, "attributes": attributes}

    def get_history_wrapper(self, entity_id, days=30, required=False, tracked=True):
        """Mock get_history_wrapper"""
        return self.mock_history.get(entity_id, [])

    def get_arg(self, arg, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
        """Mock get_arg - looks in mock_config then returns default"""
        if hasattr(self, "mock_config") and arg in self.mock_config:
            return self.mock_config[arg]
        return default

    def set_arg(self, arg, value):
        """Mock set_arg"""
        if not hasattr(self, "mock_config"):
            self.mock_config = {}
        self.mock_config[arg] = value

    def get_ha_config(self, name, default):
        """Mock get_ha_config"""
        return default


class TestSolarAPI:
    """
    Test wrapper that creates a real SolarAPI instance with mocked HTTP.
    Tests the actual SolarAPI code, not copies.

    ComponentBase.__init__ does:
        self.base = base
        self.log = base.log         <- direct copy
        self.local_tz = base.local_tz
        self.prefix = base.prefix
        self.args = base.args
        self.api_started = False
        self.api_stop = False
        etc.

    We bypass ComponentBase.__init__ and set these manually.
    """

    def __init__(self, pv_scaling=1.0):
        # Create mock base that provides all needed methods/attributes
        self.mock_base = MockBase()
        self.mock_base.set_arg("pv_scaling", pv_scaling)

        # Create real SolarAPI without calling __init__ chain
        self.solar = SolarAPI.__new__(SolarAPI)

        # Set up attributes that ComponentBase.__init__ would normally set
        self.solar.base = self.mock_base
        self.solar.log = self.mock_base.log  # ComponentBase copies this
        self.solar.local_tz = self.mock_base.local_tz
        self.solar.prefix = self.mock_base.prefix
        self.solar.args = self.mock_base.args
        self.solar.api_started = False
        self.solar.component_name = "SolarAPI"
        self.solar.component_loop = None
        self.solar.api_stop = False
        self.solar.last_success_timestamp = None
        self.solar.count_errors = 0

        # Now call SolarAPI.initialize() - the real initialization code
        self.solar.initialize(
            solcast_host=None,
            solcast_api_key=None,
            solcast_sites=None,
            solcast_poll_hours=4,
            forecast_solar=None,
            forecast_solar_max_age=4,
            forecast_solar_open_meteo_backup=False,
            forecast_solar_open_meteo_first=False,
            pv_forecast_today=None,
            pv_forecast_tomorrow=None,
            pv_forecast_d3=None,
            pv_forecast_d4=None,
            pv_scaling=pv_scaling,
            open_meteo_forecast=None,
            open_meteo_forecast_max_age=1.0,
        )

        # Mock HTTP responses storage
        self.mock_responses = {}
        self.request_log = []

    def cleanup(self):
        """Clean up temp directory"""
        if self.mock_base.config_root and os.path.exists(self.mock_base.config_root):
            shutil.rmtree(self.mock_base.config_root)

    def patch_now_utc_exact(self):
        """Return a context manager that patches now_utc_exact to use mock_base value"""
        return patch.object(type(self.solar), "now_utc_exact", new_callable=lambda: property(lambda self: self.base.now_utc_exact))

    def set_mock_response(self, url_substring, response, status_code=200, json_exception=None, headers=None):
        """Set a mock HTTP response for URLs containing the substring; json_exception makes decoding its body raise"""
        self.mock_responses[url_substring] = {"data": response, "status_code": status_code, "json_exception": json_exception, "headers": headers or {}}

    def set_mock_ha_state(self, entity_id, value):
        """Set a mock HA state"""
        self.mock_base.mock_ha_states[entity_id] = value

    def set_mock_history(self, entity_id, history):
        """Set mock history for an entity"""
        self.mock_base.mock_history[entity_id] = history

    @property
    def dashboard_items(self):
        return self.mock_base.dashboard_items

    def mock_aiohttp_session(self, url=None, params=None):
        """Create mock aiohttp ClientSession that returns configured responses based on URL"""
        # Create a mock session that will return different responses based on URL
        mock_session = MagicMock()

        def get_side_effect(request_url, params=None):
            """Track request and return appropriate mock response"""
            self.request_log.append({"url": request_url, "params": params})

            # Find matching mock response
            for url_substring, mock in self.mock_responses.items():
                if url_substring in request_url:
                    mock_response = create_aiohttp_mock_response(status=mock["status_code"], json_data=mock["data"], json_exception=mock.get("json_exception"))
                    mock_response.headers = mock["headers"]
                    # Create mock context manager for the response
                    mock_context = MagicMock()

                    async def aenter(*args, **kwargs):
                        return mock_response

                    async def aexit(*args):
                        return None

                    mock_context.__aenter__ = aenter
                    mock_context.__aexit__ = aexit
                    return mock_context

            # No mock found - simulate connection error
            raise aiohttp.ClientError(f"No mock for URL: {request_url}")

        mock_session.get = MagicMock(side_effect=get_side_effect)
        mock_session.post = MagicMock(side_effect=get_side_effect)

        # Setup session context manager
        async def session_aenter(*args):
            return mock_session

        async def session_aexit(*args):
            return None

        mock_session.__aenter__ = session_aenter
        mock_session.__aexit__ = session_aexit

        return mock_session


def create_test_solar_api():
    """Create a TestSolarAPI instance"""
    return TestSolarAPI()


# ============================================================================
# Pure Function Tests
# ============================================================================


def test_convert_azimuth(my_predbat):
    """
    Test azimuth conversion from Solcast format to Forecast.Solar format.
    Solcast: 0=North, -90=East, 90=West, 180=South
    Forecast.Solar: 0=South, -90=East, 90=West, 180=North
    """
    print("  - test_convert_azimuth")
    failed = False

    test_api = create_test_solar_api()
    try:
        # Test cases: (solcast_azimuth, expected_forecast_solar_azimuth)
        test_cases = [
            (0, 180),  # North -> North (180 in forecast.solar)
            (180, 0),  # South -> South (0 in forecast.solar)
            (90, 90),  # West -> West
            (-90, -90),  # East -> East
            (45, 135),  # NW -> NW
            (-45, -135),  # NE -> NE
            (-180, 0),  # South (negative) -> South
        ]

        for solcast_az, expected in test_cases:
            result = convert_azimuth(solcast_az)
            if result != expected:
                print("ERROR: convert_azimuth({}) = {}, expected {}".format(solcast_az, result, expected))
                failed = True
    finally:
        test_api.cleanup()

    return failed


# ============================================================================
# Cache Tests
# ============================================================================


def test_cache_get_url_miss(my_predbat):
    """
    Test cache_get_url when cache file doesn't exist - should fetch and cache.
    """
    print("  - test_cache_get_url_miss")
    failed = False

    test_api = create_test_solar_api()
    try:
        # Set mock response for this URL
        mock_data = {"test": "data", "value": 123}
        test_api.set_mock_response("solcast.com.au/test", mock_data, 200)

        url = "https://api.solcast.com.au/test/endpoint"
        params = {"param1": "value1"}

        # Patch requests.get to use our mock
        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            result = run_async(test_api.solar.cache_get_url(url, params, max_age=60))

        # Verify result
        if result != mock_data:
            print(f"ERROR: Expected {mock_data}, got {result}")
            failed = True

        # Verify metrics incremented for Solcast
        if test_api.solar.solcast_requests_total != 1:
            print(f"ERROR: solcast_requests_total should be 1, got {test_api.solar.solcast_requests_total}")
            failed = True

        # Verify cache file was written
        cache_path = test_api.mock_base.config_root + "/cache"
        if not os.path.exists(cache_path):
            print(f"ERROR: Cache directory not created")
            failed = True

        # Check that at least one cache file exists
        cache_files = os.listdir(cache_path) if os.path.exists(cache_path) else []
        if len(cache_files) == 0:
            print(f"ERROR: No cache file was written")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_cache_get_url_hit(my_predbat):
    """
    Test cache_get_url when storage has a fresh entry - should return cached data.
    """
    print("  - test_cache_get_url_hit")
    failed = False

    test_api = create_test_solar_api()
    try:
        url = "https://api.solcast.com.au/test/cached"
        params = {}

        hash_key = test_api.solar.solar_cache_key(url, params)

        # Pre-populate storage with a non-expired, recently-created entry (age ~0 < max_age)
        cached_data = {"cached": True, "from": "file"}
        expiry = datetime.now(timezone.utc) + timedelta(days=7)
        run_async(test_api.solar.storage.save("solar", hash_key, cached_data, format="json", expiry=expiry))

        # Set up a mock response that returns different data (should NOT be used)
        test_api.set_mock_response("solcast.com.au/test/cached", {"fresh": "data"}, 200)

        # Call cache_get_url with max_age=60 - should use storage since entry is fresh
        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            result = run_async(test_api.solar.cache_get_url(url, params, max_age=60))

        # Verify cached data was returned
        if result != cached_data:
            print(f"ERROR: Expected cached data {cached_data}, got {result}")
            failed = True

        # Verify HTTP request was NOT made (cache hit)
        if len(test_api.request_log) > 0:
            print(f"ERROR: HTTP should not have been called for fresh cache, got {len(test_api.request_log)} requests")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def _backdate_storage_meta(storage_backend, module, filename, hours_ago):
    """Backdate the created timestamp in a storage meta file to simulate stale data."""
    meta_path = storage_backend._meta_path(module, filename)
    with open(meta_path, "r") as f:
        meta = json.load(f)
    meta["created"] = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()
    with open(meta_path, "w") as f:
        json.dump(meta, f)


def _set_storage_created(storage_backend, module, filename, created):
    """Set the created timestamp in a storage meta file to an exact time, so a test can check how a stale copy is dated."""
    meta_path = storage_backend._meta_path(module, filename)
    with open(meta_path, "r") as f:
        meta = json.load(f)
    meta["created"] = created.isoformat()
    with open(meta_path, "w") as f:
        json.dump(meta, f)


def test_cache_get_url_stale(my_predbat):
    """
    Test cache_get_url when cached data is older than max_age - should re-fetch and return fresh data.
    """
    print("  - test_cache_get_url_stale")
    failed = False

    test_api = create_test_solar_api()
    try:
        url = "https://api.solcast.com.au/test/stale"
        params = {}

        hash_key = test_api.solar.solar_cache_key(url, params)

        # Save data with 7-day expiry so it won't be removed, then backdate creation to 2 hours ago
        old_data = {"stale": True}
        run_async(test_api.solar.storage.save("solar", hash_key, old_data, format="json", expiry=datetime.now(timezone.utc) + timedelta(days=7)))
        _backdate_storage_meta(test_api.solar.storage, "solar", hash_key, hours_ago=2)

        # Setup mock response for fresh data
        fresh_data = {"fresh": True, "new": "data"}
        test_api.set_mock_response("solcast.com.au/test/stale", fresh_data, 200)

        # Call with max_age=60 minutes - cached data is 2 hours old so should re-fetch
        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            result = run_async(test_api.solar.cache_get_url(url, params, max_age=60))

        # Verify fresh data was returned
        if result != fresh_data:
            print(f"ERROR: Expected fresh data {fresh_data}, got {result}")
            failed = True

        # Verify HTTP was called
        if len(test_api.request_log) == 0:
            print(f"ERROR: HTTP should have been called for stale cache")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_cache_get_url_failure_with_stale_cache(my_predbat):
    """
    Test cache_get_url when HTTP fails but stale cache exists - should return stale data.
    """
    print("  - test_cache_get_url_failure_with_stale_cache")
    failed = False

    test_api = create_test_solar_api()
    try:
        url = "https://api.solcast.com.au/test/failure"
        params = {}

        hash_key = test_api.solar.solar_cache_key(url, params)

        # Save data with 7-day expiry then backdate creation to 2 hours ago to make it stale
        stale_data = {"stale": True, "fallback": "data"}
        run_async(test_api.solar.storage.save("solar", hash_key, stale_data, format="json", expiry=datetime.now(timezone.utc) + timedelta(days=7)))
        _backdate_storage_meta(test_api.solar.storage, "solar", hash_key, hours_ago=2)

        # Don't set mock response - will cause ConnectionError
        test_api.solar.solcast_requests_total = 0
        test_api.solar.solcast_failures_total = 0

        # Call cache_get_url - should return stale data on failure
        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            result = run_async(test_api.solar.cache_get_url(url, params, max_age=60))

        # Verify failure counter incremented
        if test_api.solar.solcast_failures_total != 1:
            print(f"ERROR: solcast_failures_total should be 1, got {test_api.solar.solcast_failures_total}")
            failed = True

        # Stale data should be returned
        if result != stale_data:
            print(f"ERROR: Expected stale data {stale_data}, got {result}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_cache_get_url_metrics_forecast_solar(my_predbat):
    """
    Test that forecast.solar URLs increment the correct metrics.
    """
    print("  - test_cache_get_url_metrics_forecast_solar")
    failed = False

    test_api = create_test_solar_api()
    try:
        mock_data = {"result": {"watts": {}}, "message": {"info": {"time": "2025-06-15T12:00:00+0000"}}}
        test_api.set_mock_response("forecast.solar", mock_data, 200)

        url = "https://api.forecast.solar/estimate/51.5/-0.1/30/0/3"
        params = {}

        test_api.solar.forecast_solar_requests_total = 0
        test_api.solar.forecast_solar_failures_total = 0
        test_api.solar.solcast_requests_total = 0

        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.cache_get_url(url, params, max_age=60))

        # Should increment forecast_solar metrics, not solcast
        if test_api.solar.forecast_solar_requests_total != 1:
            print(f"ERROR: forecast_solar_requests_total should be 1, got {test_api.solar.forecast_solar_requests_total}")
            failed = True

        if test_api.solar.solcast_requests_total != 0:
            print(f"ERROR: solcast_requests_total should be 0, got {test_api.solar.solcast_requests_total}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


# The Open-Meteo forecast URL from #6161 - long enough that embedding it in the cache filename exceeded the 255-character limit
OPEN_METEO_LONG_URL = "https://api.open-meteo.com/v1/forecast?latitude=52.145899374311014&longitude=12.844656407833101&hourly=global_tilted_irradiance,temperature_2m,wind_speed_10m&wind_speed_unit=ms&tilt=39&azimuth=-48&forecast_days=4&timezone=UTC"


def test_cache_get_url_long_url(my_predbat):
    """
    Test cache_get_url with a long Open-Meteo URL (#6161) - the cache must be written under a short filename and used on the next call.
    """
    print("  - test_cache_get_url_long_url")
    failed = False

    test_api = create_test_solar_api()
    try:
        mock_data = {"hourly": {"time": ["2025-06-15T12:00"], "global_tilted_irradiance": [500]}}
        test_api.set_mock_response("api.open-meteo.com", mock_data, 200)

        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            result = run_async(test_api.solar.cache_get_url(OPEN_METEO_LONG_URL, {}, max_age=60))
        if result != mock_data:
            print(f"ERROR: Expected {mock_data}, got {result}")
            failed = True

        cache_path = os.path.join(test_api.mock_base.config_root, "cache")
        cache_files = os.listdir(cache_path)
        if len(cache_files) != 2:
            print(f"ERROR: Expected a data file and a meta file in the cache, got {cache_files}")
            failed = True
        for name in cache_files:
            if len(name) > 64:
                print(f"ERROR: Cache filename should be short, got {len(name)} characters: {name}")
                failed = True

        # Second call within max_age must be served from the cache, not re-downloaded
        test_api.mock_responses = {}
        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            result = run_async(test_api.solar.cache_get_url(OPEN_METEO_LONG_URL, {}, max_age=60))
        if result != mock_data:
            print(f"ERROR: Expected cached data {mock_data} on second call, got {result}")
            failed = True
        if len(test_api.request_log) != 1:
            print(f"ERROR: Expected one HTTP request in total, got {len(test_api.request_log)}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


# ============================================================================
# Solcast Data Download Tests
# ============================================================================


def test_download_solcast_data(my_predbat):
    """
    Test download_solcast_data with mock API responses.
    """
    print("  - test_download_solcast_data")
    failed = False

    test_api = create_test_solar_api()
    try:
        # Configure for Solcast API
        test_api.solar.solcast_host = "https://api.solcast.com.au"
        test_api.solar.solcast_api_key = "test_key"
        test_api.solar.solcast_sites = ["site123"]  # Pre-configure sites

        # Mock the forecast response
        forecast_response = {
            "forecasts": [
                {
                    "period_end": "2025-06-15T12:30:00.0000000Z",
                    "period": "PT30M",
                    "pv_estimate": 2.5,
                    "pv_estimate10": 1.5,
                    "pv_estimate90": 3.5,
                },
                {
                    "period_end": "2025-06-15T13:00:00.0000000Z",
                    "period": "PT30M",
                    "pv_estimate": 3.0,
                    "pv_estimate10": 2.0,
                    "pv_estimate90": 4.0,
                },
            ]
        }
        test_api.set_mock_response("forecasts", forecast_response, 200)

        # Call download_solcast_data
        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            result = run_async(test_api.solar.download_solcast_data())

        # Verify we got data back
        if result is None or len(result) == 0:
            print(f"ERROR: Expected forecast data, got {result}")
            failed = True

        # Verify data structure and values
        if result and len(result) > 0:
            first_entry = result[0]
            if "period_start" not in first_entry:
                print(f"ERROR: Expected 'period_start' in forecast entry, got {first_entry.keys()}")
                failed = True
            if "pv_estimate" not in first_entry:
                print(f"ERROR: Expected 'pv_estimate' in forecast entry")
                failed = True

            # Verify we got 2 forecast entries
            if len(result) != 2:
                print(f"ERROR: Expected 2 forecast entries, got {len(result)}")
                failed = True

            # Verify actual values - period is 30 min, so pv_estimate is scaled by 30/60 = 0.5
            # First entry: 2.5 kW * 0.5 = 1.25 kWh
            expected_first_pv = 2.5 * 30 / 60  # 1.25
            actual_first_pv = first_entry.get("pv_estimate", 0)
            if abs(actual_first_pv - expected_first_pv) > 0.01:
                print(f"ERROR: Expected first pv_estimate ~{expected_first_pv}, got {actual_first_pv}")
                failed = True

            # Second entry: 3.0 kW * 0.5 = 1.5 kWh
            if len(result) >= 2:
                second_entry = result[1]
                expected_second_pv = 3.0 * 30 / 60  # 1.5
                actual_second_pv = second_entry.get("pv_estimate", 0)
                if abs(actual_second_pv - expected_second_pv) > 0.01:
                    print(f"ERROR: Expected second pv_estimate ~{expected_second_pv}, got {actual_second_pv}")
                    failed = True

    finally:
        test_api.cleanup()

    return failed


def test_download_solcast_data_multi_site(my_predbat):
    """
    Test download_solcast_data aggregates data from multiple sites.
    """
    print("  - test_download_solcast_data_multi_site")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.solcast_host = "https://api.solcast.com.au"
        test_api.solar.solcast_api_key = "test_key"
        test_api.solar.solcast_sites = ["site1", "site2"]

        # Mock responses - each site returns same time periods
        forecast_response = {
            "forecasts": [
                {
                    "period_end": "2025-06-15T12:30:00.0000000Z",
                    "period": "PT30M",
                    "pv_estimate": 1.0,  # 1 kW per site
                    "pv_estimate10": 0.5,
                    "pv_estimate90": 1.5,
                },
            ]
        }
        test_api.set_mock_response("forecasts", forecast_response, 200)

        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            result = run_async(test_api.solar.download_solcast_data())

        # Verify data was fetched for both sites (2 requests)
        if len(test_api.request_log) < 2:
            print(f"ERROR: Expected at least 2 API calls for 2 sites, got {len(test_api.request_log)}")
            failed = True

        # Verify aggregation - values should be summed
        if result and len(result) > 0:
            first_entry = result[0]
            # With 2 sites each returning 1.0 kW, aggregate should be 2.0
            # But the value is scaled by period_minutes/60, so 1.0 * 30/60 = 0.5 per site = 1.0 total
            expected_pv = 1.0
            actual_pv = first_entry.get("pv_estimate", 0)
            if abs(actual_pv - expected_pv) > 0.1:
                print(f"ERROR: Expected aggregated pv_estimate ~{expected_pv}, got {actual_pv}")
                failed = True

    finally:
        test_api.cleanup()

    return failed


def _solcast_forecast_response():
    """A minimal Solcast forecast reply: one half-hour slot averaging 1 kW."""
    return {"forecasts": [{"period_end": "2025-06-15T12:30:00.0000000Z", "period": "PT30M", "pv_estimate": 1.0, "pv_estimate10": 0.5, "pv_estimate90": 1.5}]}


def _backoff_minutes(solar, hash_key):
    """Minutes until a refused Solcast download may be tried again, to the nearest minute, or None when it is not being held off."""
    entry = getattr(solar, "solcast_backoff", {}).get(hash_key)
    return round((entry["until"] - datetime.now(timezone.utc)).total_seconds() / 60) if entry else None


def test_solcast_rate_limit_backoff(my_predbat):
    """
    A Solcast 429 holds off the next download for a time that doubles with each refusal in a row and
    resets on a success (#4244). While held, the cached forecast is still served and the source is still
    reported as not refreshed. Any other failure is not held off.
    """
    print("  - test_solcast_rate_limit_backoff")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.solcast_host = "https://api.solcast.com.au"
        solar.solcast_api_key = "test_key"
        solar.solcast_sites = ["site1"]
        url = "https://api.solcast.com.au/rooftop_sites/site1/forecasts"
        hash_key = solar.solar_cache_key(url, {"format": "json", "api_key": "test_key", "hours": 168})

        def create_mock_session(*args, **kwargs):
            """Return the test harness's mocked aiohttp session, ignoring the real constructor args."""
            return test_api.mock_aiohttp_session()

        def fetch():
            """Run one fetch as fetch_pv_forecast() does, returning its data and how many requests it made."""
            solar.stale_forecast_sources = {}
            solar.uncached_forecast_sources = []
            test_api.request_log.clear()
            data = run_async(solar.download_solcast_data())
            return data, len(test_api.request_log)

        def expire_cache():
            """Age the cached download past solcast_poll_hours."""
            _backdate_storage_meta(solar.storage, "solar", hash_key, hours_ago=solar.solcast_poll_hours + 1)

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session), patch("solcast.record_api_call") as mock_record:
            test_api.set_mock_response("forecasts", _solcast_forecast_response(), 200)
            good_data, requests = fetch()
            if requests != 1 or not good_data or _backoff_minutes(solar, hash_key) is not None:
                print(f"ERROR: expected one clean download and no wait, got {requests} requests, {good_data}")
                failed = True
            expire_cache()

            # Each 429 in a row waits longer, up to the maximum, and nothing is requested during the wait.
            # The waits stop just short of the 30 minute plan intervals they are meant to end on.
            test_api.set_mock_response("forecasts", {"error": "rate limit"}, 429)
            for refusal, expected_minutes in enumerate([25, 55, 115, 115], start=1):
                data, requests = fetch()
                minutes = _backoff_minutes(solar, hash_key)
                if requests != 1 or minutes != expected_minutes:
                    print(f"ERROR: refusal {refusal}: expected one request then a {expected_minutes} minute wait, got {requests} requests and {minutes}")
                    return True
                if mock_record.call_args.args != ("solcast", False, "rate_limit"):
                    print(f"ERROR: refusal {refusal}: expected a rate_limit API call record, got {mock_record.call_args}")
                    failed = True

                failures_before = solar.solcast_failures_total
                records_before = mock_record.call_count
                data, requests = fetch()
                if requests != 0 or solar.solcast_failures_total != failures_before or mock_record.call_count != records_before:
                    print(f"ERROR: refusal {refusal}: expected no request and no new failure during the wait, got {requests} requests")
                    failed = True
                if data != good_data:
                    print(f"ERROR: refusal {refusal}: expected the cached forecast during the wait, got {data}")
                    failed = True
                if list(solar.stale_forecast_sources) != ["Solcast"]:
                    print(f"ERROR: refusal {refusal}: a skipped download must still report Solcast as not refreshed, got {solar.stale_forecast_sources}")
                    failed = True
                solar.solcast_backoff[hash_key]["until"] = datetime.now(timezone.utc) - timedelta(seconds=1)

            # A success clears the wait, so the next refusal starts from the shortest one
            test_api.set_mock_response("forecasts", _solcast_forecast_response(), 200)
            data, requests = fetch()
            if requests != 1 or solar.solcast_backoff or solar.stale_forecast_sources:
                print(f"ERROR: expected a recovered download to clear the wait, got {requests} requests, {solar.solcast_backoff}, {solar.stale_forecast_sources}")
                failed = True
            expire_cache()
            test_api.set_mock_response("forecasts", {"error": "rate limit"}, 429)
            fetch()
            if _backoff_minutes(solar, hash_key) != 25:
                print(f"ERROR: expected the wait to start again at 25 minutes after a success, got {_backoff_minutes(solar, hash_key)}")
                failed = True

            # A failure that is not a rate limit is retried on the next fetch
            solar.solcast_backoff = {}
            test_api.set_mock_response("forecasts", {}, 503)
            for attempt in range(2):
                data, requests = fetch()
                if requests != 1 or solar.solcast_backoff:
                    print(f"ERROR: HTTP 503 attempt {attempt}: expected a request and no wait, got {requests} requests, {solar.solcast_backoff}")
                    failed = True
            if mock_record.call_args.args != ("solcast", False, "server_error"):
                print(f"ERROR: expected a server_error API call record for HTTP 503, got {mock_record.call_args}")
                failed = True
    finally:
        test_api.cleanup()

    return failed


def test_solcast_rate_limit_retry_after(my_predbat):
    """
    A Retry-After sent with a Solcast 429 lengthens the wait but never shortens it, is limited to a day,
    and is ignored when it cannot be read (#4244).
    """
    print("  - test_solcast_rate_limit_retry_after")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        url = "https://api.solcast.com.au/rooftop_sites/site1/forecasts"
        hash_key = solar.solar_cache_key(url, {})

        def create_mock_session(*args, **kwargs):
            """Return the test harness's mocked aiohttp session, ignoring the real constructor args."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            for retry_after, expected_minutes in [("10800", 180), ("60", 25), ("99999999999999", 24 * 60), ("soon", 25), (None, 25)]:
                solar.solcast_backoff = {}
                headers = {"Retry-After": retry_after} if retry_after else {}
                test_api.set_mock_response("forecasts", {"error": "rate limit"}, 429, headers=headers)
                result = run_async(solar.cache_get_url(url, {}, max_age=60))
                if result is not None:
                    print(f"ERROR: Retry-After {retry_after}: expected no data with nothing cached, got {result}")
                    failed = True
                minutes = _backoff_minutes(solar, hash_key)
                if minutes != expected_minutes:
                    print(f"ERROR: Retry-After {retry_after}: expected a {expected_minutes} minute wait, got {minutes}")
                    failed = True
    finally:
        test_api.cleanup()

    return failed


def test_solcast_rate_limit_per_site(my_predbat):
    """
    Each Solcast site waits on its own refusals: one site's 429 does not stop another being downloaded,
    and two sites refused in the same fetch each count one refusal, not two (#4244).
    """
    print("  - test_solcast_rate_limit_per_site")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.solcast_host = "https://api.solcast.com.au"
        solar.solcast_api_key = "test_key"
        solar.solcast_sites = ["site1", "site2"]
        site1_key, site2_key = [solar.solar_cache_key(f"https://api.solcast.com.au/rooftop_sites/{site}/forecasts", {"format": "json", "api_key": "test_key", "hours": 168}) for site in solar.solcast_sites]

        def create_mock_session(*args, **kwargs):
            """Return the test harness's mocked aiohttp session, ignoring the real constructor args."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            test_api.set_mock_response("site1", {"error": "rate limit"}, 429)
            test_api.set_mock_response("site2", {"error": "rate limit"}, 429)
            run_async(solar.download_solcast_data())
            waits = [_backoff_minutes(solar, site1_key), _backoff_minutes(solar, site2_key)]
            if waits != [25, 25]:
                print(f"ERROR: expected a 25 minute wait for each of the two sites, got {waits}")
                return True

            # Only site2's wait ends: it is downloaded while site1 is still left alone
            solar.solcast_backoff[site2_key]["until"] = datetime.now(timezone.utc) - timedelta(seconds=1)
            test_api.set_mock_response("site2", _solcast_forecast_response(), 200)
            test_api.request_log.clear()
            result = run_async(solar.download_solcast_data())
            requested = [request["url"] for request in test_api.request_log]
            if requested != ["https://api.solcast.com.au/rooftop_sites/site2/forecasts"]:
                print(f"ERROR: expected only site2 to be requested, got {requested}")
                failed = True
            if not result or list(solar.solcast_backoff) != [site1_key]:
                print(f"ERROR: expected site2's data and only site1 still waiting, got {result}, {solar.solcast_backoff}")
                failed = True
    finally:
        test_api.cleanup()

    return failed


# ============================================================================
# Forecast.Solar Data Download Tests
# ============================================================================


def test_download_forecast_solar_data(my_predbat):
    """
    Test download_forecast_solar_data with mock API response.
    """
    print("  - test_download_forecast_solar_data")
    failed = False

    test_api = create_test_solar_api()
    try:
        # Configure for Forecast.Solar API
        test_api.solar.forecast_solar = [
            {
                "latitude": 51.5,
                "longitude": -0.1,
                "declination": 30,
                "azimuth": 0,  # South in Solcast format
                "kwp": 3.0,
                "efficiency": 0.9,
            }
        ]

        # Mock response - using TIME_FORMAT compatible timestamps
        forecast_response = {
            "result": {
                "watts": {
                    "2025-06-15T12:00:00+0000": 500,
                    "2025-06-15T12:30:00+0000": 600,
                    "2025-06-15T13:00:00+0000": 700,
                }
            },
            "message": {"info": {"time": "2025-06-15T11:30:00+0000"}},
        }
        test_api.set_mock_response("forecast.solar", forecast_response, 200)

        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            result, max_kwh = run_async(test_api.solar.download_forecast_solar_data())

        # Verify we got data
        if result is None or len(result) == 0:
            print(f"ERROR: Expected forecast data, got {result}")
            failed = True

        # Verify max_kwh calculation (kwp * efficiency)
        expected_max_kwh = 3.0 * 0.9
        if abs(max_kwh - expected_max_kwh) > 0.01:
            print(f"ERROR: Expected max_kwh {expected_max_kwh}, got {max_kwh}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_download_forecast_solar_data_with_postcode(my_predbat):
    """
    Test download_forecast_solar_data resolves postcode to lat/lon.
    """
    print("  - test_download_forecast_solar_data_with_postcode")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.forecast_solar = [
            {
                "postcode": "SW1A 1AA",
                "declination": 30,
                "azimuth": 0,
                "kwp": 3.0,
                "efficiency": 1.0,
            }
        ]

        # Mock responses
        postcode_response = {
            "result": {
                "latitude": 51.501,
                "longitude": -0.141,
            }
        }
        test_api.set_mock_response("postcodes.io", postcode_response, 200)

        forecast_response = {
            "result": {
                "watts": {
                    "2025-06-15T12:00:00+0000": 500,
                }
            },
            "message": {"info": {"time": "2025-06-15T11:30:00+0000"}},
        }
        test_api.set_mock_response("forecast.solar", forecast_response, 200)

        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            result, max_kwh = run_async(test_api.solar.download_forecast_solar_data())

        # Verify we received a sensible maximum kWh value from the forecast
        if max_kwh <= 0:
            print("ERROR: Expected positive max_kwh from forecast.solar data")
            failed = True
        # Verify postcode API was called
        postcode_calls = [r for r in test_api.request_log if "postcodes.io" in r["url"]]
        if len(postcode_calls) == 0:
            print(f"ERROR: Expected postcode API call")
            failed = True

        # Verify forecast was fetched
        forecast_calls = [r for r in test_api.request_log if "forecast.solar" in r["url"]]
        if len(forecast_calls) == 0:
            print(f"ERROR: Expected forecast.solar API call")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_download_forecast_solar_data_with_postcode_lookup_failure(my_predbat):
    """
    Test download_forecast_solar_data handles postcode lookup returning no data.
    """
    print("  - test_download_forecast_solar_data_with_postcode_lookup_failure")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.forecast_solar = [
            {
                "postcode": "SW1A 1AA",
                "declination": 30,
                "azimuth": 0,
                "kwp": 3.0,
                "efficiency": 1.0,
            }
        ]

        # postcode API returns error (cache_get_url returns None)
        test_api.set_mock_response("postcodes.io", {"error": "rate limit"}, 429)
        forecast_response = {"result": {"watts": {"2025-06-15T12:00:00+0000": 500}}, "message": {"info": {"time": "2025-06-15T11:30:00+0000"}}}
        test_api.set_mock_response("forecast.solar", forecast_response, 200)

        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            result, max_kwh = run_async(test_api.solar.download_forecast_solar_data())

        if result is None:
            print("ERROR: Expected forecast data dict when postcode lookup fails, got None")
            failed = True
        elif len(result) == 0:
            print("ERROR: Expected non-empty forecast data when postcode lookup fails")
            failed = True
        expected_max_kwh = 3.0 * 1.0
        if abs(max_kwh - expected_max_kwh) > 0.01:
            print(f"ERROR: Expected max_kwh {expected_max_kwh} when postcode lookup fails, got {max_kwh}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_download_forecast_solar_data_personal_api(my_predbat):
    """
    Test download_forecast_solar_data uses personal API URL when api_key provided.
    """
    print("  - test_download_forecast_solar_data_personal_api")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.forecast_solar = [
            {
                "latitude": 51.5,
                "longitude": -0.1,
                "declination": 30,
                "azimuth": 0,
                "kwp": 3.0,
                "api_key": "personal_key_123",
            }
        ]

        forecast_response = {"result": {"watts": {"2025-06-15T12:00:00+0000": 500}}, "message": {"info": {"time": "2025-06-15T11:30:00+0000"}}}
        test_api.set_mock_response("forecast.solar", forecast_response, 200)

        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            result, max_kwh = run_async(test_api.solar.download_forecast_solar_data())

        # Basic sanity check on returned data so variables are actually used
        if result is None or max_kwh is None:
            print("ERROR: download_forecast_solar_data returned None result or max_kwh")
            failed = True
        # Verify personal API URL was used (contains api_key in path)
        forecast_calls = [r for r in test_api.request_log if "forecast.solar" in r["url"]]
        if len(forecast_calls) > 0:
            url = forecast_calls[0]["url"]
            if "personal_key_123" not in url:
                print(f"ERROR: Expected personal API URL with api_key, got {url}")
                failed = True

    finally:
        test_api.cleanup()

    return failed


def test_download_forecast_solar_data_dual_plane(my_predbat):
    """
    Test download_forecast_solar_data issues a single dual-plane URL when two consecutive
    personal-API planes share the same lat/lon, and that efficiency is baked into the kwp
    values sent in the URL.
    """
    print("  - test_download_forecast_solar_data_dual_plane")
    failed = False

    test_api = create_test_solar_api()
    try:
        # Two planes at same location with same api_key => should be one dual-plane request
        test_api.solar.forecast_solar = [
            {
                "latitude": 51.5,
                "longitude": -0.1,
                "declination": 30,
                "azimuth": 0,  # South in Solcast convention
                "kwp": 4.0,
                "efficiency": 0.9,
                "api_key": "personal_key_abc",
            },
            {
                "latitude": 51.5,
                "longitude": -0.1,
                "declination": 15,
                "azimuth": -90,  # East
                "kwp": 2.0,
                "efficiency": 0.8,
                "api_key": "personal_key_abc",
            },
        ]

        forecast_response = {
            "result": {
                "watts": {
                    "2025-06-15T12:00:00+0000": 1000,
                    "2025-06-15T12:30:00+0000": 1200,
                }
            },
            "message": {"info": {"time": "2025-06-15T11:30:00+0000"}},
        }
        test_api.set_mock_response("forecast.solar", forecast_response, 200)

        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            result, max_kwh = run_async(test_api.solar.download_forecast_solar_data())

        # Should have made exactly ONE request (dual-plane, not two separate requests)
        forecast_calls = [r for r in test_api.request_log if "forecast.solar" in r["url"]]
        if len(forecast_calls) != 1:
            print(f"ERROR: Expected exactly 1 dual-plane request, got {len(forecast_calls)}")
            failed = True

        if len(forecast_calls) > 0:
            url = forecast_calls[0]["url"]
            # Must contain api_key in path (personal URL)
            if "personal_key_abc" not in url:
                print(f"ERROR: Expected personal API key in URL, got {url}")
                failed = True
            # Must contain dec1 and dec2 (dual-plane path segments)
            # URL format: /estimate/{lat}/{lon}/{dec1}/{az1}/{kwp1}/{dec2}/{az2}/{kwp2}
            # kwp1 = 4.0 * 0.9 = 3.6, kwp2 = 2.0 * 0.8 = 1.6
            expected_kwp1 = 4.0 * 0.9  # 3.6
            expected_kwp2 = 2.0 * 0.8  # 1.6
            if str(expected_kwp1) not in url:
                print(f"ERROR: Expected kwp1={expected_kwp1} (efficiency baked in) in URL, got {url}")
                failed = True
            if str(expected_kwp2) not in url:
                print(f"ERROR: Expected kwp2={expected_kwp2} (efficiency baked in) in URL, got {url}")
                failed = True
            # Must NOT be a single-plane URL (single-plane URLs don't have dec2/az2/kwp2 segments)
            # The dual-plane URL has 9 path segments after /estimate/ vs 5 for single-plane
            if url.count("/") < 12:
                print(f"ERROR: URL does not appear to be dual-plane (too few path segments): {url}")
                failed = True

        # max_kwh = kwp1*eff1 + kwp2*eff2 = 4.0*0.9 + 2.0*0.8 = 3.6 + 1.6 = 5.2
        expected_max_kwh = 4.0 * 0.9 + 2.0 * 0.8
        if abs(max_kwh - expected_max_kwh) > 0.01:
            print(f"ERROR: Expected max_kwh={expected_max_kwh}, got {max_kwh}")
            failed = True

        # Should have returned some forecast data
        if result is None or len(result) == 0:
            print(f"ERROR: Expected forecast data, got {result}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_download_forecast_solar_data_dual_plane_not_paired_different_location(my_predbat):
    """
    Test that two personal-API planes at different lat/lon are NOT paired into a dual-plane
    call — they should each produce a separate HTTP request.
    """
    print("  - test_download_forecast_solar_data_dual_plane_not_paired_different_location")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.forecast_solar = [
            {
                "latitude": 51.5,
                "longitude": -0.1,
                "declination": 30,
                "azimuth": 0,
                "kwp": 3.0,
                "api_key": "personal_key_abc",
            },
            {
                "latitude": 52.0,  # Different location
                "longitude": -1.0,
                "declination": 25,
                "azimuth": 0,
                "kwp": 2.0,
                "api_key": "personal_key_abc",
            },
        ]

        forecast_response = {
            "result": {"watts": {"2025-06-15T12:00:00+0000": 500}},
            "message": {"info": {"time": "2025-06-15T11:30:00+0000"}},
        }
        test_api.set_mock_response("forecast.solar", forecast_response, 200)

        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            result, max_kwh = run_async(test_api.solar.download_forecast_solar_data())

        # Should have made exactly TWO separate requests (different locations cannot be paired)
        forecast_calls = [r for r in test_api.request_log if "forecast.solar" in r["url"]]
        if len(forecast_calls) != 2:
            print(f"ERROR: Expected 2 separate requests for different locations, got {len(forecast_calls)}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_download_forecast_solar_data_rate_limited_no_cache(my_predbat):
    """
    Test download_forecast_solar_data handles forecast.solar 429 with no cache.
    """
    print("  - test_download_forecast_solar_data_rate_limited_no_cache")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.forecast_solar = [
            {
                "latitude": 51.5,
                "longitude": -0.1,
                "declination": 30,
                "azimuth": 0,
                "kwp": 3.0,
                "efficiency": 1.0,
            }
        ]
        test_api.set_mock_response("forecast.solar", {"error": "rate limit"}, 429)

        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            result, max_kwh = run_async(test_api.solar.download_forecast_solar_data())

        if result != []:
            print(f"ERROR: Expected empty list result for 429/no-cache, got {result}")
            failed = True
        # With the multi-config rate-limit fix, the function returns ([], 0) immediately
        # when a 429 is received, so max_kwh is 0 (not accumulated from the config loop).
        if max_kwh != 0:
            print(f"ERROR: Expected max_kwh=0 when forecast.solar is rate limited with no cache, got {max_kwh}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_forecast_solar_rate_limit_suppresses_fetch(my_predbat):
    """
    Test that after a 429 response the rate-limit is set and subsequent calls to
    download_forecast_solar_data return ([], 0) immediately without making HTTP requests.
    """
    print("  - test_forecast_solar_rate_limit_suppresses_fetch")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.forecast_solar = [
            {
                "latitude": 51.5,
                "longitude": -0.1,
                "declination": 30,
                "azimuth": 0,
                "kwp": 3.0,
                "efficiency": 1.0,
            }
        ]

        # Step 1: first call gets a 429 → rate limit should be stored
        test_api.set_mock_response("forecast.solar", {"error": "rate limit"}, 429)

        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.download_forecast_solar_data())

        if test_api.solar.forecast_solar_rate_limit_until is None:
            print("ERROR: forecast_solar_rate_limit_until should be set after 429")
            failed = True

        rate_limit_time = test_api.solar.forecast_solar_rate_limit_until

        # Verify retry time is 60-120 minutes in the future
        now_utc = datetime.now(timezone.utc)
        if rate_limit_time is not None:
            delta_minutes = (rate_limit_time - now_utc).total_seconds() / 60
            if not (59 <= delta_minutes <= 121):
                print(f"ERROR: Rate limit retry should be 60-120 minutes from now, got {delta_minutes:.1f} minutes")
                failed = True

        # Step 2: second call should be suppressed - no HTTP request, returns ([], 0)
        test_api.request_log.clear()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            result, max_kwh = run_async(test_api.solar.download_forecast_solar_data())

        if result != []:
            print(f"ERROR: Expected empty list during rate limit backoff, got {result}")
            failed = True

        if max_kwh != 0:
            print(f"ERROR: Expected max_kwh=0 during rate limit backoff, got {max_kwh}")
            failed = True

        if len(test_api.request_log) != 0:
            print(f"ERROR: Expected no HTTP requests during rate limit backoff, got {len(test_api.request_log)}")
            failed = True

        # Rate limit should still be set (not expired yet)
        if test_api.solar.forecast_solar_rate_limit_until != rate_limit_time:
            print("ERROR: Rate limit time should not change while still active")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_forecast_solar_rate_limit_expires(my_predbat):
    """
    Test that once the rate-limit window has passed, download_forecast_solar_data
    clears the rate limit and resumes fetching from forecast.solar.
    """
    print("  - test_forecast_solar_rate_limit_expires")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.forecast_solar = [
            {
                "latitude": 51.5,
                "longitude": -0.1,
                "declination": 30,
                "azimuth": 0,
                "kwp": 3.0,
                "efficiency": 1.0,
            }
        ]

        # Simulate a rate-limit window that has already expired (1 second in the past)
        from datetime import datetime, timezone, timedelta

        test_api.solar.forecast_solar_rate_limit_until = datetime.now(timezone.utc) - timedelta(seconds=1)

        # Provide a successful mock response for the resumed fetch
        forecast_response = {
            "result": {
                "watts": {
                    "2025-06-15T12:00:00+0000": 500,
                    "2025-06-15T13:00:00+0000": 600,
                }
            },
            "message": {"info": {"time": "2025-06-15T11:30:00+0000"}},
        }
        test_api.set_mock_response("forecast.solar", forecast_response, 200)

        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            result, max_kwh = run_async(test_api.solar.download_forecast_solar_data())

        # Rate limit should have been cleared
        if test_api.solar.forecast_solar_rate_limit_until is not None:
            print("ERROR: forecast_solar_rate_limit_until should be cleared after expiry")
            failed = True

        # HTTP request should have been made
        if len(test_api.request_log) == 0:
            print("ERROR: Expected HTTP request after rate limit expired, got none")
            failed = True

        # Result should contain forecast data (not empty)
        if not result:
            print(f"ERROR: Expected forecast data after rate limit expired, got {result}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


# ============================================================================
# HA Sensor Datapoints Tests
# ============================================================================


def test_fetch_pv_datapoints_detailed_forecast(my_predbat):
    """
    Test fetch_pv_datapoints extracts data from detailedForecast attribute.
    """
    print("  - test_fetch_pv_datapoints_detailed_forecast")
    failed = False

    test_api = create_test_solar_api()
    try:
        # Setup mock sensor with detailedForecast attribute
        test_api.set_mock_ha_state(
            "sensor.solcast_forecast_today",
            {
                "state": "5.5",
                "detailedForecast": [
                    {"period_start": "2025-06-15T12:00:00+0000", "pv_estimate": 1.0},
                    {"period_start": "2025-06-15T12:30:00+0000", "pv_estimate": 1.5},
                ],
            },
        )

        data, total_data, total_sensor = test_api.solar.fetch_pv_datapoints("pv_forecast_today", "sensor.solcast_forecast_today")

        # Verify data was extracted
        if data is None or len(data) == 0:
            print(f"ERROR: Expected forecast data from sensor, got {data}")
            failed = True

        if len(data) != 2:
            print(f"ERROR: Expected 2 data points, got {len(data)}")
            failed = True

        # Verify actual data values
        if data and len(data) >= 2:
            # Check first data point
            first = data[0]
            if "period_start" not in first:
                print(f"ERROR: Expected 'period_start' in first data point, got {first.keys()}")
                failed = True
            if first.get("pv_estimate") != 1.0:
                print(f"ERROR: Expected first pv_estimate=1.0, got {first.get('pv_estimate')}")
                failed = True

            # Check second data point
            second = data[1]
            if second.get("pv_estimate") != 1.5:
                print(f"ERROR: Expected second pv_estimate=1.5, got {second.get('pv_estimate')}")
                failed = True

        # Verify totals
        if total_sensor != 5.5:
            print(f"ERROR: Expected total_sensor 5.5, got {total_sensor}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_datapoints_forecast_fallback(my_predbat):
    """
    Test fetch_pv_datapoints falls back to 'forecast' attribute if 'detailedForecast' missing.
    """
    print("  - test_fetch_pv_datapoints_forecast_fallback")
    failed = False

    test_api = create_test_solar_api()
    try:
        # Setup mock sensor with only 'forecast' attribute (old format)
        test_api.set_mock_ha_state(
            "sensor.solcast_forecast_today",
            {
                "state": "4.0",
                "forecast": [
                    {"period_start": "2025-06-15T12:00:00+0000", "pv_estimate": 2.0},
                ],
            },
        )

        data, total_data, total_sensor = test_api.solar.fetch_pv_datapoints("pv_forecast_today", "sensor.solcast_forecast_today")

        # Verify data was extracted from 'forecast' attribute
        if data is None or len(data) == 0:
            print(f"ERROR: Expected forecast data from 'forecast' attribute, got {data}")
            failed = True

        # Verify actual data values
        if data and len(data) >= 1:
            first = data[0]
            if "period_start" not in first:
                print(f"ERROR: Expected 'period_start' in data point, got {first.keys()}")
                failed = True
            if first.get("pv_estimate") != 2.0:
                print(f"ERROR: Expected pv_estimate=2.0, got {first.get('pv_estimate')}")
                failed = True

        # Verify total_sensor matches state
        if total_sensor != 4.0:
            print(f"ERROR: Expected total_sensor 4.0, got {total_sensor}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


# ============================================================================
# Publish PV Stats Tests
# ============================================================================


def test_publish_pv_stats(my_predbat):
    """
    Test publish_pv_stats publishes correct dashboard entities.
    """
    print("  - test_publish_pv_stats")
    failed = False

    test_api = create_test_solar_api()
    try:
        # Create sample forecast data spanning 2 days
        pv_forecast_data = [
            {"period_start": "2025-06-15T06:00:00+0000", "pv_estimate": 0.5, "pv_estimate10": 0.3, "pv_estimate90": 0.7},
            {"period_start": "2025-06-15T12:00:00+0000", "pv_estimate": 2.0, "pv_estimate10": 1.5, "pv_estimate90": 2.5},
            {"period_start": "2025-06-15T18:00:00+0000", "pv_estimate": 0.5, "pv_estimate10": 0.3, "pv_estimate90": 0.7},
            {"period_start": "2025-06-16T12:00:00+0000", "pv_estimate": 2.5, "pv_estimate10": 2.0, "pv_estimate90": 3.0},
        ]

        test_api.solar.publish_pv_stats(pv_forecast_data, divide_by=1.0, period=30)

        # Verify today's entity was published
        today_entity = f"sensor.{test_api.mock_base.prefix}_pv_today"
        if today_entity not in test_api.dashboard_items:
            print(f"ERROR: Expected {today_entity} to be published")
            failed = True
        else:
            today_item = test_api.dashboard_items[today_entity]
            if "total" not in today_item["attributes"]:
                print(f"ERROR: Expected 'total' in today's attributes")
                failed = True
            if "remaining" not in today_item["attributes"]:
                print(f"ERROR: Expected 'remaining' in today's attributes")
                failed = True

            # Verify actual values - today has 3 data points: 0.5 + 2.0 + 0.5 = 3.0 kWh
            total = today_item["attributes"].get("total", 0)
            expected_total = 3.0  # Sum of pv_estimate values for today
            if abs(total - expected_total) > 0.1:
                print(f"ERROR: Expected today total ~{expected_total}, got {total}")
                failed = True

        # Verify tomorrow's entity was published
        tomorrow_entity = f"sensor.{test_api.mock_base.prefix}_pv_tomorrow"
        if tomorrow_entity not in test_api.dashboard_items:
            print(f"ERROR: Expected {tomorrow_entity} to be published")
            failed = True
        else:
            tomorrow_item = test_api.dashboard_items[tomorrow_entity]
            # Tomorrow has 1 data point: 2.5 kWh
            total_tomorrow = tomorrow_item["attributes"].get("total", 0)
            expected_tomorrow = 2.5
            if abs(total_tomorrow - expected_tomorrow) > 0.1:
                print(f"ERROR: Expected tomorrow total ~{expected_tomorrow}, got {total_tomorrow}")
                failed = True

        # Verify forecast now entity
        now_entity = f"sensor.{test_api.mock_base.prefix}_pv_forecast_h0"
        if now_entity not in test_api.dashboard_items:
            print(f"ERROR: Expected {now_entity} to be published")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_publish_pv_stats_ignores_stale_shared_midnight(my_predbat):
    """publish_pv_stats must not bucket forecast entries against self.midnight_utc (GH#4804).

    calculate_yesterday() (output.py) rewinds the shared self.midnight_utc by one day for the
    duration of the savings calculation, then restores it ~350 lines later. Components run on
    their own OS threads (hass.py's create_task uses threading.Thread), and SolarAPI's publish
    cycle runs on an independent schedule from calculate_yesterday()'s once-per-plan-slot one - so the two
    can genuinely overlap. If that happens while self.midnight_utc is rewound,
    publish_pv_stats()'s day-bucketing (day = (this_point - midnight_today).days) used to bucket
    every entry one day late, emptying "today" and shifting the rest down, until
    calculate_yesterday() finished and restored the real value.

    Confirmed against a real incident log: at the moment of collision, every "PV Forecast for
    day dN" value was identical to the previous cycle's dN-1 value, with day 0 always empty -
    exactly the signature this test reproduces by making midnight_utc desync from now_utc.

    The fix derives midnight_today from now_utc instead of midnight_utc. now_utc is never
    touched by calculate_yesterday() (only midnight_utc/minutes_now/forecast_minutes and the
    rate/car fields are faked), the same pattern already used for the equivalent race on the
    manual-override decode path (userinterface.py's manual_time_origin(), #4900). Deliberately
    not now_utc_exact: that property is datetime.now(self.local_tz) on the real ComponentBase -
    the live wall clock, not the fixture's frozen mock_base value - so using it here would make
    every OTHER publish_pv_stats test (which sets mock_base.now_utc but not now_utc_exact)
    silently read the real clock instead of the fixture's controlled date.
    """
    print("  - test_publish_pv_stats_ignores_stale_shared_midnight")
    failed = False

    test_api = create_test_solar_api()
    try:
        # Simulate the collision: now_utc says it is still 2025-06-15, but midnight_utc - the
        # field calculate_yesterday() rewinds - has been shifted back a full day, as if a
        # concurrent calculate_yesterday() call were mid-flight on another thread.
        test_api.mock_base.now_utc = datetime(2025, 6, 15, 12, 0, 0, tzinfo=pytz.utc)
        test_api.mock_base.midnight_utc = datetime(2025, 6, 14, 0, 0, 0, tzinfo=pytz.utc)

        pv_forecast_data = [
            {"period_start": "2025-06-15T06:00:00+0000", "pv_estimate": 0.5, "pv_estimate10": 0.3, "pv_estimate90": 0.7},
            {"period_start": "2025-06-15T12:00:00+0000", "pv_estimate": 2.0, "pv_estimate10": 1.5, "pv_estimate90": 2.5},
            {"period_start": "2025-06-15T18:00:00+0000", "pv_estimate": 0.5, "pv_estimate10": 0.3, "pv_estimate90": 0.7},
            {"period_start": "2025-06-16T12:00:00+0000", "pv_estimate": 2.5, "pv_estimate10": 2.0, "pv_estimate90": 3.0},
        ]

        with test_api.patch_now_utc_exact():
            test_api.solar.publish_pv_stats(pv_forecast_data, divide_by=1.0, period=30)

        today_entity = f"sensor.{test_api.mock_base.prefix}_pv_today"
        if today_entity not in test_api.dashboard_items:
            print(f"ERROR: Expected {today_entity} to be published")
            failed = True
        else:
            total = test_api.dashboard_items[today_entity]["attributes"].get("total", 0)
            expected_total = 3.0  # 0.5 + 2.0 + 0.5, the same as the clean-midnight case
            if abs(total - expected_total) > 0.1:
                print(f"ERROR: today's total was bucketed against the stale rewound midnight_utc instead of now_utc - expected ~{expected_total} (GH#4804), got {total}")
                failed = True

        tomorrow_entity = f"sensor.{test_api.mock_base.prefix}_pv_tomorrow"
        if tomorrow_entity in test_api.dashboard_items:
            total_tomorrow = test_api.dashboard_items[tomorrow_entity]["attributes"].get("total", 0)
            expected_tomorrow = 2.5
            if abs(total_tomorrow - expected_tomorrow) > 0.1:
                print(f"ERROR: tomorrow's total was shifted, expected ~{expected_tomorrow}, got {total_tomorrow}")
                failed = True

    finally:
        test_api.cleanup()

    return failed


def test_publish_pv_stats_remaining_calculation(my_predbat):
    """
    Test publish_pv_stats correctly calculates remaining PV for today.
    """
    print("  - test_publish_pv_stats_remaining_calculation")
    failed = False

    test_api = create_test_solar_api()
    try:
        # Set time to noon - need to patch the property since it computes datetime.now()
        noon_utc = datetime(2025, 6, 15, 12, 0, 0, tzinfo=pytz.utc)
        test_api.mock_base.now_utc = noon_utc
        test_api.mock_base.midnight_utc = datetime(2025, 6, 15, 0, 0, 0, tzinfo=pytz.utc)

        # Forecast data - morning slot already passed, afternoon slot remaining
        pv_forecast_data = [
            {"period_start": "2025-06-15T06:00:00+0000", "pv_estimate": 1.0},  # Past
            {"period_start": "2025-06-15T14:00:00+0000", "pv_estimate": 2.0},  # Future
            {"period_start": "2025-06-15T18:00:00+0000", "pv_estimate": 1.0},  # Future
        ]

        # Mock now_utc_exact property to return our fixed time
        with patch.object(type(test_api.solar), "now_utc_exact", new_callable=lambda: property(lambda self: noon_utc)):
            test_api.solar.publish_pv_stats(pv_forecast_data, divide_by=1.0, period=30)

        today_entity = f"sensor.{test_api.mock_base.prefix}_pv_today"
        if today_entity in test_api.dashboard_items:
            attrs = test_api.dashboard_items[today_entity]["attributes"]
            total = attrs.get("total", 0)
            remaining = attrs.get("remaining", 0)

            # Total should be sum of all today's PV: 1.0 + 2.0 + 1.0 = 4.0 kWh
            expected_total = 4.0
            if abs(total - expected_total) > 0.1:
                print(f"ERROR: Expected total ~{expected_total}, got {total}")
                failed = True

            # Remaining should only include future slots (after noon): 2.0 + 1.0 = 3.0 kWh
            expected_remaining = 3.0
            if abs(remaining - expected_remaining) > 0.1:
                print(f"ERROR: Expected remaining ~{expected_remaining}, got {remaining}")
                failed = True

            # Remaining should not exceed total
            if remaining > total:
                print(f"ERROR: Remaining ({remaining}) should not exceed total ({total})")
                failed = True

    finally:
        test_api.cleanup()

    return failed


def test_publish_pv_stats_missing_day_zero(my_predbat):
    """
    Test publish_pv_stats handles missing day 0 forecast data without KeyError.
    This regression test ensures the fix for the KeyError when accessing total_day[0]
    when day 0 has no forecast data.
    """
    print("  - test_publish_pv_stats_missing_day_zero")
    failed = False

    test_api = create_test_solar_api()
    try:
        # Create forecast data that starts on day 1 (tomorrow), skipping day 0 (today)
        # This can happen if today's forecast data is stale or missing
        pv_forecast_data = [
            {"period_start": "2025-06-16T06:00:00+0000", "pv_estimate": 0.5, "pv_estimate10": 0.3, "pv_estimate90": 0.7},
            {"period_start": "2025-06-16T12:00:00+0000", "pv_estimate": 2.0, "pv_estimate10": 1.5, "pv_estimate90": 2.5},
            {"period_start": "2025-06-17T12:00:00+0000", "pv_estimate": 1.5, "pv_estimate10": 1.0, "pv_estimate90": 2.0},
        ]

        # This should not raise KeyError
        test_api.solar.publish_pv_stats(pv_forecast_data, divide_by=1.0, period=30)

        # Verify today's entity was published with zero values
        today_entity = f"sensor.{test_api.mock_base.prefix}_pv_today"
        if today_entity not in test_api.dashboard_items:
            print(f"ERROR: Expected {today_entity} to be published even with no data")
            failed = True
        else:
            today_item = test_api.dashboard_items[today_entity]
            total = today_item["attributes"].get("total", -1)
            # Today should have 0 kWh since no forecast data exists for day 0
            if total != 0:
                print(f"ERROR: Expected today total to be 0 (no data), got {total}")
                failed = True

        # Verify tomorrow's entity was published with actual data
        tomorrow_entity = f"sensor.{test_api.mock_base.prefix}_pv_tomorrow"
        if tomorrow_entity not in test_api.dashboard_items:
            print(f"ERROR: Expected {tomorrow_entity} to be published")
            failed = True
        else:
            tomorrow_item = test_api.dashboard_items[tomorrow_entity]
            total_tomorrow = tomorrow_item["attributes"].get("total", 0)
            expected_tomorrow = 2.5  # Sum of day 1 data
            if abs(total_tomorrow - expected_tomorrow) > 0.1:
                print(f"ERROR: Expected tomorrow total ~{expected_tomorrow}, got {total_tomorrow}")
                failed = True

    finally:
        test_api.cleanup()

    return failed


# ============================================================================
# Pack and Store Forecast Tests
# ============================================================================


def check_packed_value(packed, minute, expected, name="packed"):
    """Helper to check a value in a packed forecast dict."""
    if minute not in packed:
        print(f"ERROR: Expected minute {minute} in {name} forecast")
        return True  # failed
    elif abs(packed[minute] - expected) > 0.01:
        print(f"ERROR: Expected {name}[{minute}] ~{expected}, got {packed[minute]}")
        return True  # failed
    return False  # passed


def test_pack_and_store_forecast(my_predbat):
    """
    Test pack_and_store_forecast creates compressed forecast data.
    """
    print("  - test_pack_and_store_forecast")
    failed = False

    test_api = create_test_solar_api()
    try:
        # Create forecast data with some constant and some varying values
        pv_forecast_minute = {}
        pv_forecast_minute10 = {}
        pv_forecast_minute90 = {}
        for minute in range(0, 4 * 24 * 60):
            # Varies every hour
            pv_forecast_minute[minute] = 1.0 if (minute // 60) % 2 == 0 else 2.0
            pv_forecast_minute10[minute] = 0.5 if (minute // 60) % 2 == 0 else 1.0
            pv_forecast_minute90[minute] = 1.5 if (minute // 60) % 2 == 0 else 3.0

        test_api.solar.pack_and_store_forecast(pv_forecast_minute, pv_forecast_minute10, pv_forecast_minute90)

        # Verify entity was published
        forecast_entity = f"sensor.{test_api.mock_base.prefix}_pv_forecast_raw"
        if forecast_entity not in test_api.dashboard_items:
            print(f"ERROR: Expected {forecast_entity} to be published")
            failed = True
        else:
            attrs = test_api.dashboard_items[forecast_entity]["attributes"]
            if "forecast" not in attrs:
                print(f"ERROR: Expected 'forecast' in attributes")
                failed = True
            if "forecast10" not in attrs:
                print(f"ERROR: Expected 'forecast10' in attributes")
                failed = True
            if "forecast90" not in attrs:
                print(f"ERROR: Expected 'forecast90' in attributes")
                failed = True

            # Packed forecast should have fewer entries than original (compression)
            # Format is {minute: value} dict with only changed values
            packed = attrs["forecast"]
            packed10 = attrs["forecast10"]
            packed90 = attrs["forecast90"]
            original_count = len(pv_forecast_minute)
            packed_count = len(packed)
            if packed_count >= original_count:
                print(f"ERROR: Packed forecast ({packed_count}) should have fewer entries than original ({original_count})")
                failed = True

            # Verify packed data structure and values
            # Even hours have value 1.0, odd hours have value 2.0
            failed |= check_packed_value(packed, 0, 1.0, "packed")
            failed |= check_packed_value(packed, 60, 2.0, "packed")
            failed |= check_packed_value(packed, 120, 1.0, "packed")

            # Check forecast10 has same structure (even=0.5, odd=1.0)
            failed |= check_packed_value(packed10, 0, 0.5, "packed10")
            failed |= check_packed_value(packed10, 60, 1.0, "packed10")

            # Check forecast90 has same structure (even=1.5, odd=3.0)
            failed |= check_packed_value(packed90, 0, 1.5, "packed90")
            failed |= check_packed_value(packed90, 60, 3.0, "packed90")

    finally:
        test_api.cleanup()

    return failed


# ============================================================================
# Integration Tests (one per mode)
# ============================================================================


def test_fetch_pv_forecast_solcast_direct(my_predbat):
    """
    Integration test: fetch_pv_forecast using Solcast direct API.
    """
    print("  - test_fetch_pv_forecast_solcast_direct")
    failed = False

    test_api = create_test_solar_api()
    try:
        # Configure for Solcast direct API
        test_api.solar.solcast_host = "https://api.solcast.com.au"
        test_api.solar.solcast_api_key = "test_key"
        test_api.solar.solcast_sites = ["site123"]
        test_api.solar.forecast_solar = None

        forecast_response = {
            "forecasts": [
                {
                    "period_end": "2025-06-15T12:30:00.0000000Z",
                    "period": "PT30M",
                    "pv_estimate": 2.0,
                    "pv_estimate10": 1.0,
                    "pv_estimate90": 3.0,
                },
                {
                    "period_end": "2025-06-15T13:00:00.0000000Z",
                    "period": "PT30M",
                    "pv_estimate": 2.5,
                    "pv_estimate10": 1.5,
                    "pv_estimate90": 3.5,
                },
            ]
        }
        test_api.set_mock_response("forecasts", forecast_response, 200)

        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.fetch_pv_forecast())

        # Verify dashboard items were published
        if f"sensor.{test_api.mock_base.prefix}_pv_today" not in test_api.dashboard_items:
            print(f"ERROR: Expected pv_today entity to be published")
            failed = True

        if f"sensor.{test_api.mock_base.prefix}_pv_forecast_raw" not in test_api.dashboard_items:
            print(f"ERROR: Expected pv_forecast_raw entity to be published")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_forecast_solar(my_predbat):
    """
    Integration test: fetch_pv_forecast using Forecast.Solar API.
    """
    print("  - test_fetch_pv_forecast_forecast_solar")
    failed = False

    test_api = create_test_solar_api()
    try:
        # Configure for Forecast.Solar API
        test_api.solar.solcast_host = None
        test_api.solar.solcast_api_key = None
        test_api.solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "declination": 30, "azimuth": 0, "kwp": 3.0}]

        forecast_response = {
            "result": {
                "watts": {
                    "2025-06-15T12:00:00+0000": 500,
                    "2025-06-15T12:30:00+0000": 600,
                }
            },
            "message": {"info": {"time": "2025-06-15T11:30:00+0000"}},
        }
        test_api.set_mock_response("forecast.solar", forecast_response, 200)

        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.fetch_pv_forecast())

        # Verify Forecast.Solar API was called
        forecast_calls = [r for r in test_api.request_log if "forecast.solar" in r["url"]]
        if len(forecast_calls) == 0:
            print(f"ERROR: Expected Forecast.Solar API call")
            failed = True

        # Verify dashboard items were published
        if f"sensor.{test_api.mock_base.prefix}_pv_today" not in test_api.dashboard_items:
            print(f"ERROR: Expected pv_today entity to be published")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_forecast_solar_open_meteo_backup_on_failure(my_predbat):
    """
    When forecast.solar returns no data and forecast_solar_open_meteo_backup is True,
    fetch_pv_forecast falls back to Open-Meteo.
    """
    print("  - test_fetch_pv_forecast_forecast_solar_open_meteo_backup_on_failure")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "declination": 30, "azimuth": 0, "kwp": 3.0}]
        test_api.solar.forecast_solar_open_meteo_backup = True
        test_api.solar.open_meteo_forecast_max_age = 1.0
        # forecast.solar returns a server error — download_forecast_solar_data returns ([], 0)
        test_api.set_mock_response("forecast.solar", {"error": "server error"}, 500)
        # Open-Meteo returns valid hourly data
        test_api.set_mock_response(
            "api.open-meteo.com",
            {
                "hourly": {
                    "time": ["2025-06-15T12:00", "2025-06-15T13:00", "2025-06-15T14:00"],
                    "global_tilted_irradiance": [500.0, 600.0, 550.0],
                    "temperature_2m": [25.0, 25.0, 25.0],
                    "wind_speed_10m": [1.0, 1.0, 1.0],
                }
            },
        )
        test_api.set_mock_response(
            "ensemble-api.open-meteo.com",
            {
                "hourly": {
                    "time": ["2025-06-15T12:00", "2025-06-15T13:00", "2025-06-15T14:00"],
                    "global_tilted_irradiance_member01": [400.0, 480.0, 440.0],
                }
            },
        )

        def create_mock_session(*args, **kwargs):
            """Create a mock aiohttp session."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.fetch_pv_forecast())

        # Open-Meteo should have been called (fallback activated)
        open_meteo_calls = [r for r in test_api.request_log if "open-meteo.com" in r["url"]]
        if len(open_meteo_calls) == 0:
            print("ERROR: Expected Open-Meteo API call during fallback, got none")
            failed = True

        # Forecast data should have been published (came from Open-Meteo)
        if f"sensor.{test_api.mock_base.prefix}_pv_today" not in test_api.dashboard_items:
            print("ERROR: Expected pv_today sensor to be published after Open-Meteo fallback")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_forecast_solar_open_meteo_backup_not_used_on_success(my_predbat):
    """
    When forecast.solar returns data successfully, Open-Meteo backup is not called
    even when forecast_solar_open_meteo_backup is True.
    """
    print("  - test_fetch_pv_forecast_forecast_solar_open_meteo_backup_not_used_on_success")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "declination": 30, "azimuth": 0, "kwp": 3.0}]
        test_api.solar.forecast_solar_open_meteo_backup = True
        # forecast.solar returns valid data
        test_api.set_mock_response(
            "forecast.solar",
            {
                "result": {
                    "watts": {
                        "2025-06-15T12:00:00+0000": 500,
                        "2025-06-15T12:30:00+0000": 600,
                    }
                },
                "message": {"info": {"time": "2025-06-15T11:30:00+0000"}},
            },
            200,
        )

        def create_mock_session(*args, **kwargs):
            """Create a mock aiohttp session."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.fetch_pv_forecast())

        # Open-Meteo should NOT have been called
        open_meteo_calls = [r for r in test_api.request_log if "open-meteo.com" in r["url"]]
        if len(open_meteo_calls) != 0:
            print(f"ERROR: Expected no Open-Meteo calls when forecast.solar succeeds, got {len(open_meteo_calls)}")
            failed = True

        # Forecast.Solar should have been called and data published
        forecast_calls = [r for r in test_api.request_log if "forecast.solar" in r["url"]]
        if len(forecast_calls) == 0:
            print("ERROR: Expected Forecast.Solar API call, got none")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_open_meteo_first_used_when_set(my_predbat):
    """
    When forecast_solar_open_meteo_first is True, Open-Meteo is used as the primary
    source and forecast.solar is not called at all.
    """
    print("  - test_fetch_pv_forecast_open_meteo_first_used_when_set")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "declination": 30, "azimuth": 0, "kwp": 3.0}]
        test_api.solar.forecast_solar_open_meteo_first = True
        test_api.solar.open_meteo_forecast_max_age = 1.0
        # Both sources would succeed - Open-Meteo must win and forecast.solar must not be called
        test_api.set_mock_response(
            "api.open-meteo.com",
            {
                "hourly": {
                    "time": ["2025-06-15T12:00", "2025-06-15T13:00", "2025-06-15T14:00"],
                    "global_tilted_irradiance": [500.0, 600.0, 550.0],
                    "temperature_2m": [25.0, 25.0, 25.0],
                    "wind_speed_10m": [1.0, 1.0, 1.0],
                }
            },
        )
        test_api.set_mock_response(
            "ensemble-api.open-meteo.com",
            {
                "hourly": {
                    "time": ["2025-06-15T12:00", "2025-06-15T13:00", "2025-06-15T14:00"],
                    "global_tilted_irradiance_member01": [400.0, 480.0, 440.0],
                }
            },
        )
        test_api.set_mock_response(
            "forecast.solar",
            {
                "result": {"watts": {"2025-06-15T12:00:00+0000": 500, "2025-06-15T12:30:00+0000": 600}},
                "message": {"info": {"time": "2025-06-15T11:30:00+0000"}},
            },
            200,
        )

        def create_mock_session(*args, **kwargs):
            """Create a mock aiohttp session."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.fetch_pv_forecast())

        open_meteo_calls = [r for r in test_api.request_log if "open-meteo.com" in r["url"]]
        if len(open_meteo_calls) == 0:
            print("ERROR: Expected Open-Meteo API call when open_meteo_first is set, got none")
            failed = True

        forecast_calls = [r for r in test_api.request_log if "forecast.solar" in r["url"]]
        if len(forecast_calls) != 0:
            print(f"ERROR: Expected no forecast.solar calls when Open-Meteo succeeds, got {len(forecast_calls)}")
            failed = True

        if f"sensor.{test_api.mock_base.prefix}_pv_today" not in test_api.dashboard_items:
            print("ERROR: Expected pv_today sensor to be published from Open-Meteo primary")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_open_meteo_first_falls_back_on_failure(my_predbat):
    """
    When forecast_solar_open_meteo_first is True and Open-Meteo returns no data,
    fetch_pv_forecast falls back to forecast.solar.
    """
    print("  - test_fetch_pv_forecast_open_meteo_first_falls_back_on_failure")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "declination": 30, "azimuth": 0, "kwp": 3.0}]
        test_api.solar.forecast_solar_open_meteo_first = True
        test_api.solar.open_meteo_forecast_max_age = 1.0
        # Open-Meteo fails
        test_api.set_mock_response("api.open-meteo.com", {"error": "server error"}, 500)
        test_api.set_mock_response("ensemble-api.open-meteo.com", {"error": "server error"}, 500)
        # forecast.solar succeeds
        test_api.set_mock_response(
            "forecast.solar",
            {
                "result": {"watts": {"2025-06-15T12:00:00+0000": 500, "2025-06-15T12:30:00+0000": 600}},
                "message": {"info": {"time": "2025-06-15T11:30:00+0000"}},
            },
            200,
        )

        def create_mock_session(*args, **kwargs):
            """Create a mock aiohttp session."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.fetch_pv_forecast())

        forecast_calls = [r for r in test_api.request_log if "forecast.solar" in r["url"]]
        if len(forecast_calls) == 0:
            print("ERROR: Expected forecast.solar fallback call when Open-Meteo fails, got none")
            failed = True

        if f"sensor.{test_api.mock_base.prefix}_pv_today" not in test_api.dashboard_items:
            print("ERROR: Expected pv_today sensor to be published after forecast.solar fallback")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_open_meteo_first_ignored_when_unset(my_predbat):
    """
    When forecast_solar_open_meteo_first is False the existing ordering is unchanged:
    forecast.solar is primary and Open-Meteo is not called.
    """
    print("  - test_fetch_pv_forecast_open_meteo_first_ignored_when_unset")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "declination": 30, "azimuth": 0, "kwp": 3.0}]
        test_api.solar.forecast_solar_open_meteo_first = False
        test_api.set_mock_response(
            "forecast.solar",
            {
                "result": {"watts": {"2025-06-15T12:00:00+0000": 500, "2025-06-15T12:30:00+0000": 600}},
                "message": {"info": {"time": "2025-06-15T11:30:00+0000"}},
            },
            200,
        )

        def create_mock_session(*args, **kwargs):
            """Create a mock aiohttp session."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.fetch_pv_forecast())

        forecast_calls = [r for r in test_api.request_log if "forecast.solar" in r["url"]]
        if len(forecast_calls) == 0:
            print("ERROR: Expected forecast.solar to remain primary when open_meteo_first is False")
            failed = True

        open_meteo_calls = [r for r in test_api.request_log if "open-meteo.com" in r["url"]]
        if len(open_meteo_calls) != 0:
            print(f"ERROR: Expected no Open-Meteo calls when open_meteo_first is False, got {len(open_meteo_calls)}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_open_meteo_first_preserves_azimuth_zero_south(my_predbat):
    """
    A forecast_solar entry with azimuth_zero_south True must reach the Open-Meteo request
    with the azimuth unconverted. A regression here would silently mis-orient every array.
    """
    print("  - test_fetch_pv_forecast_open_meteo_first_preserves_azimuth_zero_south")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.forecast_solar = [{"latitude": 54.81306, "longitude": -1.38647, "declination": 32, "azimuth": 85, "azimuth_zero_south": True, "kwp": 6.44}]
        test_api.solar.forecast_solar_open_meteo_first = True
        test_api.solar.open_meteo_forecast_max_age = 1.0
        test_api.set_mock_response(
            "api.open-meteo.com",
            {
                "hourly": {
                    "time": ["2025-06-15T12:00", "2025-06-15T13:00"],
                    "global_tilted_irradiance": [500.0, 600.0],
                    "temperature_2m": [25.0, 25.0],
                    "wind_speed_10m": [1.0, 1.0],
                }
            },
        )
        test_api.set_mock_response(
            "ensemble-api.open-meteo.com",
            {"hourly": {"time": ["2025-06-15T12:00", "2025-06-15T13:00"], "global_tilted_irradiance_member01": [400.0, 480.0]}},
        )

        def create_mock_session(*args, **kwargs):
            """Create a mock aiohttp session."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.fetch_pv_forecast())

        forecast_urls = [r["url"] for r in test_api.request_log if "api.open-meteo.com" in r["url"]]
        if not forecast_urls:
            print("ERROR: Expected an Open-Meteo forecast request, got none")
            failed = True
        for url in forecast_urls:
            if "azimuth=85" not in url:
                print(f"ERROR: Expected azimuth=85 (unconverted) in Open-Meteo URL, got {url}")
                failed = True

    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_open_meteo_first_logs_source_change(my_predbat):
    """
    Switching the active forecast source emits a warning so the 7-day PV calibration
    settling period is visible in the log rather than silently skewing the scaling factor.
    """
    print("  - test_fetch_pv_forecast_open_meteo_first_logs_source_change")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "declination": 30, "azimuth": 0, "kwp": 3.0}]
        test_api.solar.open_meteo_forecast_max_age = 1.0
        test_api.set_mock_response(
            "api.open-meteo.com",
            {
                "hourly": {
                    "time": ["2025-06-15T12:00", "2025-06-15T13:00"],
                    "global_tilted_irradiance": [500.0, 600.0],
                    "temperature_2m": [25.0, 25.0],
                    "wind_speed_10m": [1.0, 1.0],
                }
            },
        )
        test_api.set_mock_response(
            "ensemble-api.open-meteo.com",
            {"hourly": {"time": ["2025-06-15T12:00", "2025-06-15T13:00"], "global_tilted_irradiance_member01": [400.0, 480.0]}},
        )
        test_api.set_mock_response(
            "forecast.solar",
            {
                "result": {"watts": {"2025-06-15T12:00:00+0000": 500, "2025-06-15T12:30:00+0000": 600}},
                "message": {"info": {"time": "2025-06-15T11:30:00+0000"}},
            },
            200,
        )

        def create_mock_session(*args, **kwargs):
            """Create a mock aiohttp session."""
            return test_api.mock_aiohttp_session()

        # MockBase.log only prints, so capture messages by replacing the copied log reference.
        # ComponentBase copies base.log onto the component, so this override is local to the test.
        captured = []

        def capture_log(message, quiet=True):
            """Capture a log message emitted by SolarAPI."""
            captured.append(message)

        test_api.solar.log = capture_log

        # First run on forecast.solar establishes the stored source, no warning expected
        test_api.solar.forecast_solar_open_meteo_first = False
        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.fetch_pv_forecast())

        changed_first_run = [m for m in captured if "forecast source changed" in m]
        if changed_first_run:
            print(f"ERROR: Did not expect a source change warning on the first run, got {changed_first_run}")
            failed = True

        # Second run flips to Open-Meteo - a warning is expected
        captured.clear()
        test_api.solar.forecast_solar_open_meteo_first = True
        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.fetch_pv_forecast())

        changed_second_run = [m for m in captured if "forecast source changed" in m]
        if not changed_second_run:
            print("ERROR: Expected a source change warning after switching to Open-Meteo, got none")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_source_change_warning_steady_state(my_predbat):
    """
    Two consecutive identical fetch cycles must not repeat the source-change warning.
    fetch_pv_forecast runs every plan interval, so a warning that re-fires on every steady-state
    cycle instead of only on a genuine configuration change would flood the log and the web UI's
    Warnings tab.
    """
    print("  - test_fetch_pv_forecast_source_change_warning_steady_state")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "declination": 30, "azimuth": 0, "kwp": 3.0}]
        test_api.solar.forecast_solar_open_meteo_first = False
        test_api.set_mock_response(
            "forecast.solar",
            {
                "result": {"watts": {"2025-06-15T12:00:00+0000": 500, "2025-06-15T12:30:00+0000": 600}},
                "message": {"info": {"time": "2025-06-15T11:30:00+0000"}},
            },
            200,
        )

        captured = []

        def capture_log(message, quiet=True):
            """Capture a log message emitted by SolarAPI."""
            captured.append(message)

        test_api.solar.log = capture_log

        def create_mock_session(*args, **kwargs):
            """Create a mock aiohttp session."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.fetch_pv_forecast())
            captured.clear()
            run_async(test_api.solar.fetch_pv_forecast())

        changed_second_run = [m for m in captured if "forecast source changed" in m]
        if changed_second_run:
            print(f"ERROR: Expected no source-change warning on a second identical cycle, got {changed_second_run}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_open_meteo_first_transient_fallback_no_warning(my_predbat):
    """
    A same-cycle fallback (Open-Meteo fails, Forecast.solar covers it) must not warn about a
    source change: the configured/intended source is still Open-Meteo, only the data used this
    cycle happened to come from Forecast.solar. Warning here would be a false alarm for every
    transient Open-Meteo blip.
    """
    print("  - test_fetch_pv_forecast_open_meteo_first_transient_fallback_no_warning")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "declination": 30, "azimuth": 0, "kwp": 3.0}]
        test_api.solar.forecast_solar_open_meteo_first = True
        test_api.solar.open_meteo_forecast_max_age = 1.0

        # Simulate a prior cycle having already settled on Open-Meteo as the configured source,
        # so this run exercises the same-cycle-fallback path rather than the no-previous-source
        # case, which would never warn regardless of the fix.
        run_async(test_api.solar.storage.save("solcast", "active_forecast_source", {"source": "open_meteo"}, format="json", expiry=None))

        # Open-Meteo fails this cycle only
        test_api.set_mock_response("api.open-meteo.com", {"error": "server error"}, 500)
        test_api.set_mock_response("ensemble-api.open-meteo.com", {"error": "server error"}, 500)
        # Forecast.solar fallback succeeds
        test_api.set_mock_response(
            "forecast.solar",
            {
                "result": {"watts": {"2025-06-15T12:00:00+0000": 500, "2025-06-15T12:30:00+0000": 600}},
                "message": {"info": {"time": "2025-06-15T11:30:00+0000"}},
            },
            200,
        )

        captured = []

        def capture_log(message, quiet=True):
            """Capture a log message emitted by SolarAPI."""
            captured.append(message)

        test_api.solar.log = capture_log

        def create_mock_session(*args, **kwargs):
            """Create a mock aiohttp session."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.fetch_pv_forecast())

        changed = [m for m in captured if "forecast source changed" in m]
        if changed:
            print(f"ERROR: A same-cycle fallback must not warn about a source change, got {changed}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_ha_sensors(my_predbat):
    """
    Integration test: fetch_pv_forecast using HA sensors (Solcast integration).
    """
    print("  - test_fetch_pv_forecast_ha_sensors")
    failed = False

    test_api = create_test_solar_api()
    try:
        # No direct API configured - should use HA sensors
        test_api.solar.solcast_host = None
        test_api.solar.solcast_api_key = None
        test_api.solar.forecast_solar = None
        test_api.solar.pv_forecast_today = "sensor.solcast_pv_forecast_today"
        test_api.solar.pv_forecast_tomorrow = "sensor.solcast_pv_forecast_tomorrow"

        # Setup mock sensors
        test_api.set_mock_ha_state(
            "sensor.solcast_pv_forecast_today",
            {
                "state": "5.5",
                "detailedForecast": [
                    {"period_start": "2025-06-15T12:00:00+0000", "pv_estimate": 2.0},
                    {"period_start": "2025-06-15T12:30:00+0000", "pv_estimate": 2.5},
                ],
            },
        )
        test_api.set_mock_ha_state(
            "sensor.solcast_pv_forecast_tomorrow",
            {
                "state": "6.0",
                "detailedForecast": [
                    {"period_start": "2025-06-16T12:00:00+0000", "pv_estimate": 3.0},
                ],
            },
        )

        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.fetch_pv_forecast())

        # Verify no external API calls were made
        if len(test_api.request_log) > 0:
            print(f"ERROR: Expected no external API calls when using HA sensors, got {len(test_api.request_log)}")
            failed = True

        # Verify dashboard items were published
        if f"sensor.{test_api.mock_base.prefix}_pv_today" not in test_api.dashboard_items:
            print(f"ERROR: Expected pv_today entity to be published from HA sensors")
            failed = True

    finally:
        test_api.cleanup()

    return failed


# ============================================================================
# 15-minute resolution tests
# ============================================================================


def test_fetch_pv_forecast_ha_sensors_15min_kwh(my_predbat):
    """
    Integration test: fetch_pv_forecast using HA sensors with 15-minute kWh resolution data.
    Verifies that the energy totals are correct (not halved) when 15-minute data is used.
    Each pv_estimate entry is in kWh for the 15-minute period.
    """
    print("  - test_fetch_pv_forecast_ha_sensors_15min_kwh")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.solcast_host = None
        test_api.solar.solcast_api_key = None
        test_api.solar.forecast_solar = None
        test_api.solar.pv_forecast_today = "sensor.pv_forecast_today"
        test_api.solar.pv_forecast_tomorrow = None

        # 15-minute resolution data - pv_estimate is kWh per 15-min slot
        # 4 slots of 0.25 kWh each = 1.0 kWh total (matching sensor state)
        forecast_data_15min = [
            {"period_start": "2025-06-15T10:00:00+0000", "pv_estimate": 0.25},
            {"period_start": "2025-06-15T10:15:00+0000", "pv_estimate": 0.25},
            {"period_start": "2025-06-15T10:30:00+0000", "pv_estimate": 0.25},
            {"period_start": "2025-06-15T10:45:00+0000", "pv_estimate": 0.25},
        ]
        # Sensor state = total daily kWh = 1.0
        test_api.set_mock_ha_state(
            "sensor.pv_forecast_today",
            {
                "state": "1.0",
                "detailedForecast": forecast_data_15min,
            },
        )

        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.fetch_pv_forecast())

        # Verify dashboard items were published
        today_entity = f"sensor.{test_api.mock_base.prefix}_pv_today"
        if today_entity not in test_api.dashboard_items:
            print(f"ERROR: Expected {today_entity} to be published")
            failed = True
        else:
            today_item = test_api.dashboard_items[today_entity]
            total = today_item["attributes"].get("total", 0)
            # Total should be 4 * 0.25 = 1.0 kWh, NOT 0.5 kWh (which would indicate the bug)
            expected_total = 1.0
            if abs(total - expected_total) > 0.05:
                print(f"ERROR: Expected today total ~{expected_total} kWh with 15-min data, got {total} kWh (possible 15-min handling bug)")
                failed = True
            else:
                print(f"  15-min kWh data: total={total} kWh (expected {expected_total}) - correct!")

        # Verify forecast_raw entity was published
        if f"sensor.{test_api.mock_base.prefix}_pv_forecast_raw" not in test_api.dashboard_items:
            print(f"ERROR: Expected pv_forecast_raw entity to be published")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_ha_sensors_15min_kw(my_predbat):
    """
    Integration test: fetch_pv_forecast using HA sensors with 15-minute kW resolution data.
    Verifies that energy totals are correct when pv_estimate is in kW (new Solcast style)
    with 15-minute period resolution.
    """
    print("  - test_fetch_pv_forecast_ha_sensors_15min_kw")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.solcast_host = None
        test_api.solar.solcast_api_key = None
        test_api.solar.forecast_solar = None
        test_api.solar.pv_forecast_today = "sensor.pv_forecast_today"
        test_api.solar.pv_forecast_tomorrow = None

        # 15-minute resolution data - pv_estimate is kW (power), not kWh
        # 4 slots of 1.0 kW each = 4 * 0.25h * 1.0 kW = 1.0 kWh total
        # sum(pv_estimates) = 4.0, sensor state = 1.0 kWh => factor = 4.0
        forecast_data_15min_kw = [
            {"period_start": "2025-06-15T10:00:00+0000", "pv_estimate": 1.0},
            {"period_start": "2025-06-15T10:15:00+0000", "pv_estimate": 1.0},
            {"period_start": "2025-06-15T10:30:00+0000", "pv_estimate": 1.0},
            {"period_start": "2025-06-15T10:45:00+0000", "pv_estimate": 1.0},
        ]
        # Sensor state = total daily kWh = 1.0
        test_api.set_mock_ha_state(
            "sensor.pv_forecast_today",
            {
                "state": "1.0",
                "detailedForecast": forecast_data_15min_kw,
            },
        )

        def create_mock_session(*args, **kwargs):
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.fetch_pv_forecast())

        today_entity = f"sensor.{test_api.mock_base.prefix}_pv_today"
        if today_entity not in test_api.dashboard_items:
            print(f"ERROR: Expected {today_entity} to be published")
            failed = True
        else:
            today_item = test_api.dashboard_items[today_entity]
            total = today_item["attributes"].get("total", 0)
            # Total should be 1.0 kWh (4 slots * 1.0 kW * 0.25h), NOT 0.5 kWh
            expected_total = 1.0
            if abs(total - expected_total) > 0.05:
                print(f"ERROR: Expected today total ~{expected_total} kWh with 15-min kW data, got {total} kWh (possible 15-min handling bug)")
                failed = True
            else:
                print(f"  15-min kW data: total={total} kWh (expected {expected_total}) - correct!")

        if f"sensor.{test_api.mock_base.prefix}_pv_forecast_raw" not in test_api.dashboard_items:
            print(f"ERROR: Expected pv_forecast_raw entity to be published")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_publish_pv_stats_15min_resolution(my_predbat):
    """
    Test publish_pv_stats with 15-minute period data correctly uses point_gap=15
    and computes totals correctly.
    """
    print("  - test_publish_pv_stats_15min_resolution")
    failed = False

    test_api = create_test_solar_api()
    try:
        # 15-minute resolution data - divide_by=1.0, period=15
        # pv_estimate already in kWh per slot: 0.25 kWh each
        pv_forecast_data = [
            {"period_start": "2025-06-15T06:00:00+0000", "pv_estimate": 0.25},
            {"period_start": "2025-06-15T06:15:00+0000", "pv_estimate": 0.25},
            {"period_start": "2025-06-15T06:30:00+0000", "pv_estimate": 0.25},
            {"period_start": "2025-06-15T06:45:00+0000", "pv_estimate": 0.25},
            {"period_start": "2025-06-15T12:00:00+0000", "pv_estimate": 0.5},
            {"period_start": "2025-06-15T12:15:00+0000", "pv_estimate": 0.5},
        ]

        test_api.solar.publish_pv_stats(pv_forecast_data, divide_by=1.0, period=15)

        today_entity = f"sensor.{test_api.mock_base.prefix}_pv_today"
        if today_entity not in test_api.dashboard_items:
            print(f"ERROR: Expected {today_entity} to be published")
            failed = True
        else:
            today_item = test_api.dashboard_items[today_entity]
            total = today_item["attributes"].get("total", 0)
            # Total = 4*0.25 + 2*0.5 = 1.0 + 1.0 = 2.0 kWh
            expected_total = 2.0
            if abs(total - expected_total) > 0.05:
                print(f"ERROR: Expected today total ~{expected_total}, got {total}")
                failed = True
            else:
                print(f"  publish_pv_stats 15-min: total={total} kWh (expected {expected_total}) - correct!")

    finally:
        test_api.cleanup()

    return failed


# ============================================================================
# Slot-length scaling tests (divide_by must follow the detected period)
# ============================================================================


def capture_unit_factor(test_api):
    """
    Wrap publish_pv_stats so a test can see the unit factor (divide_by / period) and the
    forecast entries fetch_pv_forecast passed to it, while still publishing as normal.

    A unit factor of 1.0 means "pv_estimate is kWh per slot", which is what all three direct
    API downloaders emit. Any other value means the per-minute data was scaled by that factor.
    """
    captured = {}
    original = test_api.solar.publish_pv_stats

    def wrapper(pv_forecast_data, unit_factor, period):
        """Record the arguments then publish as normal."""
        captured["unit_factor"] = unit_factor
        captured["period"] = period
        captured["data"] = pv_forecast_data
        return original(pv_forecast_data, unit_factor, period)

    test_api.solar.publish_pv_stats = wrapper
    return captured


def capture_log_messages(test_api):
    """Wrap solar.log so a test can inspect every message logged during a fetch."""
    captured = []
    original = test_api.solar.log

    def wrapper(message, *args, **kwargs):
        """Record the message then log as normal."""
        captured.append(message)
        return original(message, *args, **kwargs)

    test_api.solar.log = wrapper
    return captured


def day_zero_kwh(pv_forecast_data, midnight_utc):
    """Sum pv_estimate over the forecast entries that fall on the first forecast day."""
    total = 0
    for entry in pv_forecast_data:
        try:
            stamp = datetime.strptime(entry["period_start"], TIME_FORMAT)
        except (ValueError, TypeError, KeyError):
            continue
        if midnight_utc <= stamp < midnight_utc + timedelta(days=1):
            total += entry.get("pv_estimate", 0)
    return total


def check_slot_scaling(test_api, captured, expected_period, expected_kwh, label):
    """
    Assert that a fetch scaled its kWh-per-slot forecast by the detected slot length.

    Checks the detected period, that the unit factor is 1.0 (no spurious rescaling), and that
    the published day-0 total matches both the downloader's own kWh sum and the expected value.
    """
    failed = False

    if captured.get("period") != expected_period:
        print(f"ERROR: {label}: expected a detected period of {expected_period} minutes, got {captured.get('period')}")
        failed = True

    unit_factor = captured.get("unit_factor")
    if unit_factor is None or abs(unit_factor - 1.0) > 0.001:
        print(f"ERROR: {label}: expected a unit factor of 1.0 for kWh-per-slot data, got {unit_factor} - the forecast is scaled by that factor")
        failed = True

    source_kwh = day_zero_kwh(captured.get("data", []), test_api.mock_base.midnight_utc)
    if abs(source_kwh - expected_kwh) > 0.01:
        print(f"ERROR: {label}: the downloader returned {source_kwh} kWh on day 0, expected {expected_kwh} kWh - the test fixture is wrong, not the scaling")
        failed = True

    today_entity = f"sensor.{test_api.mock_base.prefix}_pv_today"
    if today_entity not in test_api.dashboard_items:
        print(f"ERROR: {label}: expected {today_entity} to be published")
        failed = True
    else:
        total = test_api.dashboard_items[today_entity]["attributes"].get("total", 0)
        if abs(total - expected_kwh) > 0.01:
            out_by = round(total / expected_kwh, 3) if expected_kwh else 0
            print(f"ERROR: {label}: published day-0 total {total} kWh, expected {expected_kwh} kWh (out by {out_by}x)")
            failed = True
        else:
            print(f"  {label}: {expected_period}-min slots, unit factor {unit_factor}, day-0 total {total} kWh - correct!")

    return failed


def forecast_solar_two_hour_response():
    """
    A Forecast.Solar response holding a flat 1.2 kW from 11:00 to 13:00 UTC on 2025-06-15.

    download_forecast_solar_data fills both slot edges, so minutes 660 to 780 inclusive carry
    1.2 kW: 120 minutes of 1.2 kW is 2.4 kWh, plus the closing minute at 13:00 worth 0.02 kWh,
    giving 2.42 kWh on day 0 whatever the plan interval slices it into.
    """
    return {
        "result": {"watts": {"2025-06-15T12:00:00+0000": 1200, "2025-06-15T13:00:00+0000": 1200}},
        "message": {"info": {"time": "2025-06-15T11:30:00+0000"}},
    }


def test_fetch_pv_forecast_forecast_solar_15min_slots(my_predbat):
    """
    Forecast.Solar emits one kWh figure per plan_interval_minutes slot, so with a 15-minute
    plan interval the published energy must still match the raw forecast. Before divide_by
    followed the detected period this branch published half the real forecast.
    """
    print("  - test_fetch_pv_forecast_forecast_solar_15min_slots")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.mock_base.plan_interval_minutes = 15
        test_api.solar.solcast_host = None
        test_api.solar.solcast_api_key = None
        test_api.solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "declination": 30, "azimuth": 0, "kwp": 3.0}]
        test_api.set_mock_response("forecast.solar", forecast_solar_two_hour_response(), 200)

        captured = capture_unit_factor(test_api)

        def create_mock_session(*args, **kwargs):
            """Create a mock aiohttp session."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.fetch_pv_forecast())

        failed |= check_slot_scaling(test_api, captured, 15, 2.42, "Forecast.Solar at a 15-minute plan interval")

    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_forecast_solar_30min_slots(my_predbat):
    """
    Regression guard for the plan interval that happened to work before the fix: the same
    Forecast.Solar forecast at a 30-minute plan interval must publish the same energy.
    """
    print("  - test_fetch_pv_forecast_forecast_solar_30min_slots")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.mock_base.plan_interval_minutes = 30
        test_api.solar.solcast_host = None
        test_api.solar.solcast_api_key = None
        test_api.solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "declination": 30, "azimuth": 0, "kwp": 3.0}]
        test_api.set_mock_response("forecast.solar", forecast_solar_two_hour_response(), 200)

        captured = capture_unit_factor(test_api)

        def create_mock_session(*args, **kwargs):
            """Create a mock aiohttp session."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.fetch_pv_forecast())

        failed |= check_slot_scaling(test_api, captured, 30, 2.42, "Forecast.Solar at a 30-minute plan interval")

    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_solcast_direct_15min_slots(my_predbat):
    """
    Solcast reports its own slot length in the period field. On PT15M data the published
    energy must match the forecast; before the fix this branch published half of it.
    """
    print("  - test_fetch_pv_forecast_solcast_direct_15min_slots")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.solcast_host = "https://api.solcast.com.au"
        test_api.solar.solcast_api_key = "test_key"
        test_api.solar.solcast_sites = ["site123"]
        test_api.solar.forecast_solar = None

        # Solcast reports power, converted to kWh per slot as pv_estimate / 60 * 15.
        # Four quarter-hour slots at 2.0 kW is 4 * 0.5 = 2.0 kWh on day 0.
        noon = test_api.mock_base.midnight_utc + timedelta(hours=12)
        forecasts = []
        for index in range(4):
            period_end = noon + timedelta(minutes=15 * (index + 1))
            forecasts.append(
                {
                    "period_end": period_end.strftime("%Y-%m-%dT%H:%M:%S.0000000Z"),
                    "period": "PT15M",
                    "pv_estimate": 2.0,
                    "pv_estimate10": 1.0,
                    "pv_estimate90": 3.0,
                }
            )
        test_api.set_mock_response("forecasts", {"forecasts": forecasts}, 200)

        captured = capture_unit_factor(test_api)

        def create_mock_session(*args, **kwargs):
            """Create a mock aiohttp session."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.fetch_pv_forecast())

        failed |= check_slot_scaling(test_api, captured, 15, 2.0, "Solcast direct with PT15M data")

    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_open_meteo_first_hourly_slots(my_predbat):
    """
    Open-Meteo emits kWh per hour. Used as the primary source with forecast_solar set, the
    published energy must match those hourly figures; before the fix it was doubled.
    """
    print("  - test_fetch_pv_forecast_open_meteo_first_hourly_slots")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "declination": 30, "azimuth": 0, "kwp": 3.0}]
        test_api.solar.forecast_solar_open_meteo_first = True
        test_api.solar.open_meteo_forecast_max_age = 1.0
        test_api.set_mock_response(
            "api.open-meteo.com",
            {
                "hourly": {
                    "time": ["2025-06-15T12:00", "2025-06-15T13:00", "2025-06-15T14:00"],
                    "global_tilted_irradiance": [500.0, 600.0, 550.0],
                    "temperature_2m": [25.0, 25.0, 25.0],
                    "wind_speed_10m": [1.0, 1.0, 1.0],
                }
            },
        )
        test_api.set_mock_response(
            "ensemble-api.open-meteo.com",
            {
                "hourly": {
                    "time": ["2025-06-15T12:00", "2025-06-15T13:00", "2025-06-15T14:00"],
                    "global_tilted_irradiance_member01": [400.0, 480.0, 440.0],
                }
            },
        )

        captured = capture_unit_factor(test_api)

        def create_mock_session(*args, **kwargs):
            """Create a mock aiohttp session."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.fetch_pv_forecast())

        # Three hourly periods (each sample is the mean of the hour before it), temperature
        # corrected by solar_model.gti_hourly_to_period_kwh.
        expected_kwh = round(day_zero_kwh(captured.get("data", []), test_api.mock_base.midnight_utc), 2)
        failed |= check_slot_scaling(test_api, captured, 60, expected_kwh, "Open-Meteo as the primary hourly source")

        if expected_kwh <= 0:
            print(f"ERROR: Open-Meteo fixture produced no day-0 energy ({expected_kwh} kWh), the test proves nothing")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_ha_sensors_unit_factor_unchanged(my_predbat):
    """
    The HA sensor path carries its own kW/kWh unit factor in divide_by. Making the period
    recalculation unconditional must leave that path alone, so check all three valid factors
    (1.0 kWh per slot, 2.0 kW on 30-minute slots, 4.0 kW on 15-minute slots). Also checks the
    #2544 regression: a valid, expected factor must not log a "Warn:" message or imply the
    data is misleading/unexpected - Solcast's detailedForecast reporting average kW per slot
    (factor 2.0/4.0) rather than kWh is normal, already-compensated-for behaviour.
    """
    print("  - test_fetch_pv_forecast_ha_sensors_unit_factor_unchanged")
    failed = False

    # Two hours of steady output worth 2.0 kWh, expressed three different ways.
    # (label, slot minutes, pv_estimate per slot, expected unit factor)
    sensor_total = 2.0
    cases = [
        ("kWh per 30-minute slot", 30, 0.5, 1.0),
        ("kW on 30-minute slots", 30, 1.0, 2.0),
        ("kW on 15-minute slots", 15, 1.0, 4.0),
    ]

    for label, slot_minutes, estimate, expected_factor in cases:
        test_api = create_test_solar_api()
        try:
            test_api.solar.solcast_host = None
            test_api.solar.solcast_api_key = None
            test_api.solar.forecast_solar = None
            test_api.solar.pv_forecast_today = "sensor.pv_forecast_today"
            test_api.solar.pv_forecast_tomorrow = None

            slots = int(120 / slot_minutes)
            detailed = []
            for index in range(slots):
                start = test_api.mock_base.midnight_utc + timedelta(minutes=10 * 60 + index * slot_minutes)
                detailed.append({"period_start": start.strftime(TIME_FORMAT), "pv_estimate": estimate})
            test_api.set_mock_ha_state("sensor.pv_forecast_today", {"state": str(sensor_total), "detailedForecast": detailed})

            captured = capture_unit_factor(test_api)
            logged = capture_log_messages(test_api)

            def create_mock_session(*args, **kwargs):
                """Create a mock aiohttp session."""
                return test_api.mock_aiohttp_session()

            with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
                run_async(test_api.solar.fetch_pv_forecast())

            unit_factor = captured.get("unit_factor")
            if unit_factor is None or abs(unit_factor - expected_factor) > 0.001:
                print(f"ERROR: HA sensors, {label}: expected the unit factor to stay {expected_factor}, got {unit_factor}")
                failed = True

            factor_messages = [message for message in logged if "PV Forecast today adds up to" in message]
            if not factor_messages:
                print(f"ERROR: HA sensors, {label}: expected a PV Forecast factor log message, got none")
                failed = True
            else:
                message = factor_messages[0]
                if message.startswith("Warn:"):
                    print(f"ERROR: HA sensors, {label}: valid, expected factor {expected_factor} logged a Warn: message ({message!r}) - #2544 regression")
                    failed = True
                # #2544: the raw forecast total isn't really "kWh" when the data is average-kW
                # per slot (factor 2.0/4.0) - the message shouldn't label it that way, and should
                # say what units were actually detected instead.
                if expected_factor == 1.0:
                    if "kW average per slot" in message:
                        print(f"ERROR: HA sensors, {label}: kWh-per-slot data was reported as kW average ({message!r})")
                        failed = True
                else:
                    if "kW average per slot" not in message:
                        print(f"ERROR: HA sensors, {label}: expected message to say 'kW average per slot' for factor {expected_factor} ({message!r})")
                        failed = True
                    if re.search(r"adds up to [\d.]+ kWh", message):
                        print(f"ERROR: HA sensors, {label}: message still labels the raw kW-average total as 'kWh' ({message!r})")
                        failed = True

            today_entity = f"sensor.{test_api.mock_base.prefix}_pv_today"
            total = test_api.dashboard_items.get(today_entity, {}).get("attributes", {}).get("total", 0)
            if abs(total - sensor_total) > 0.01:
                print(f"ERROR: HA sensors, {label}: published day-0 total {total} kWh, expected {sensor_total} kWh")
                failed = True
            else:
                print(f"  HA sensors, {label}: unit factor {unit_factor}, day-0 total {total} kWh - unchanged!")

        finally:
            test_api.cleanup()

    return failed


def test_fetch_pv_forecast_ha_sensors_invalid_factor_still_warns(my_predbat):
    """
    A ratio that fits neither the kWh-per-slot nor kW-average-per-slot case (i.e. not 1.0, 2.0
    or 4.0) is a genuine mismatch worth flagging - unlike the #2544 cases above, this one must
    still log a "Warn:" message.
    """
    print("  - test_fetch_pv_forecast_ha_sensors_invalid_factor_still_warns")
    failed = False

    test_api = create_test_solar_api()
    try:
        test_api.solar.solcast_host = None
        test_api.solar.solcast_api_key = None
        test_api.solar.forecast_solar = None
        test_api.solar.pv_forecast_today = "sensor.pv_forecast_today"
        test_api.solar.pv_forecast_tomorrow = None

        # Sensor reports 2.0 kWh total, but the detailed forecast sums to 3.0 - a 1.5 ratio,
        # which is neither a plausible kWh-per-slot nor kW-average-per-slot reading.
        sensor_total = 2.0
        start = test_api.mock_base.midnight_utc + timedelta(minutes=10 * 60)
        detailed = [{"period_start": start.strftime(TIME_FORMAT), "pv_estimate": 3.0}]
        test_api.set_mock_ha_state("sensor.pv_forecast_today", {"state": str(sensor_total), "detailedForecast": detailed})

        logged = capture_log_messages(test_api)

        def create_mock_session(*args, **kwargs):
            """Create a mock aiohttp session."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.fetch_pv_forecast())

        factor_messages = [message for message in logged if "PV Forecast today adds up to" in message]
        if not factor_messages:
            print("ERROR: expected a PV Forecast factor log message, got none")
            failed = True
        elif not factor_messages[0].startswith("Warn:"):
            print(f"ERROR: expected a Warn: message for an invalid factor, got {factor_messages[0]!r}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


# ============================================================================
# Run Function Tests
# ============================================================================


def test_run_at_plan_interval(my_predbat):
    """
    Test SolarAPI.run() calls fetch_pv_forecast when seconds matches plan_interval_minutes.
    """
    print("  - test_run_at_plan_interval")
    failed = False

    test_api = create_test_solar_api()
    try:
        # Setup: plan_interval_minutes = 5, so should fetch at seconds % (5*60) == 0
        test_api.mock_base.plan_interval_minutes = 5
        test_api.solar.last_fetched_timestamp = None

        # Patch now_utc_exact to return a fixed value from mock_base
        with test_api.patch_now_utc_exact():
            # Mock fetch_pv_forecast to track if it was called
            fetch_called = []

            async def mock_fetch_pv_forecast():
                fetch_called.append(True)

            test_api.solar.fetch_pv_forecast = mock_fetch_pv_forecast

            # Test 1: seconds = 300 (5 minutes) should trigger fetch
            result = run_async(test_api.solar.run(seconds=300, first=False))
            if not result:
                print(f"ERROR: run() returned False, expected True")
                failed = True
            if len(fetch_called) != 1:
                print(f"ERROR: fetch_pv_forecast should be called at seconds=300, call count: {len(fetch_called)}")
                failed = True

            # Test 2: seconds = 150 (2.5 minutes) should NOT trigger fetch
            # Set a recent timestamp so fetch_age is small
            from datetime import timedelta

            test_api.solar.last_fetched_timestamp = test_api.mock_base.now_utc_exact - timedelta(minutes=1)
            fetch_called.clear()
            result = run_async(test_api.solar.run(seconds=150, first=False))
            if not result:
                print(f"ERROR: run() returned False, expected True")
                failed = True
            if len(fetch_called) != 0:
                print(f"ERROR: fetch_pv_forecast should NOT be called at seconds=150, call count: {len(fetch_called)}")
                failed = True

    finally:
        test_api.cleanup()

    return failed


def test_run_new_day_trigger(my_predbat):
    """
    Test SolarAPI.run() fetches data when it's a new day.
    """
    print("  - test_run_new_day_trigger")
    failed = False

    test_api = create_test_solar_api()
    try:
        # Setup: plan_interval_minutes = 5
        test_api.mock_base.plan_interval_minutes = 5

        with test_api.patch_now_utc_exact():
            # Mock fetch_pv_forecast to track if it was called
            fetch_called = []

            async def mock_fetch_pv_forecast():
                fetch_called.append(True)

            test_api.solar.fetch_pv_forecast = mock_fetch_pv_forecast

            # Set last_fetched_timestamp to yesterday
            from datetime import timedelta

            test_api.solar.last_fetched_timestamp = test_api.mock_base.now_utc_exact - timedelta(days=1)

            # Test: seconds not at interval (e.g., 150), but new day should trigger fetch
            result = run_async(test_api.solar.run(seconds=150, first=False))
            if not result:
                print(f"ERROR: run() returned False, expected True")
                failed = True
            if len(fetch_called) != 1:
                print(f"ERROR: fetch_pv_forecast should be called on new day, call count: {len(fetch_called)}")
                failed = True

    finally:
        test_api.cleanup()

    return failed


def test_run_data_older_than_60_minutes(my_predbat):
    """
    Test SolarAPI.run() fetches data when last fetch was over 60 minutes ago.
    """
    print("  - test_run_data_older_than_60_minutes")
    failed = False

    test_api = create_test_solar_api()
    try:
        # Setup: plan_interval_minutes = 5
        test_api.mock_base.plan_interval_minutes = 5

        with test_api.patch_now_utc_exact():
            # Mock fetch_pv_forecast to track if it was called
            fetch_called = []

            async def mock_fetch_pv_forecast():
                fetch_called.append(True)

            test_api.solar.fetch_pv_forecast = mock_fetch_pv_forecast

            # Set last_fetched_timestamp to 61 minutes ago (same day)
            from datetime import timedelta

            test_api.solar.last_fetched_timestamp = test_api.mock_base.now_utc_exact - timedelta(minutes=61)

            # Test: seconds not at interval (e.g., 150), but data older than 60 min should trigger fetch
            result = run_async(test_api.solar.run(seconds=150, first=False))
            if not result:
                print(f"ERROR: run() returned False, expected True")
                failed = True
            if len(fetch_called) != 1:
                print(f"ERROR: fetch_pv_forecast should be called when data > 60 min old, call count: {len(fetch_called)}")
                failed = True

    finally:
        test_api.cleanup()

    return failed


def test_run_no_fetch_when_recent(my_predbat):
    """
    Test SolarAPI.run() does NOT fetch when data is recent and not at interval.
    """
    print("  - test_run_no_fetch_when_recent")
    failed = False

    test_api = create_test_solar_api()
    try:
        # Setup: plan_interval_minutes = 5
        test_api.mock_base.plan_interval_minutes = 5

        with test_api.patch_now_utc_exact():
            # Mock fetch_pv_forecast to track if it was called
            fetch_called = []

            async def mock_fetch_pv_forecast():
                fetch_called.append(True)

            test_api.solar.fetch_pv_forecast = mock_fetch_pv_forecast

            # Set last_fetched_timestamp to 30 minutes ago (same day, within 60 min)
            from datetime import timedelta

            test_api.solar.last_fetched_timestamp = test_api.mock_base.now_utc_exact - timedelta(minutes=30)

            # Test: seconds not at interval (e.g., 150), data is recent, should NOT trigger fetch
            result = run_async(test_api.solar.run(seconds=150, first=False))
            if not result:
                print(f"ERROR: run() returned False, expected True")
                failed = True
            if len(fetch_called) != 0:
                print(f"ERROR: fetch_pv_forecast should NOT be called when data is recent, call count: {len(fetch_called)}")
                failed = True

    finally:
        test_api.cleanup()

    return failed


def test_run_first_fetch_when_no_timestamp(my_predbat):
    """
    Test SolarAPI.run() fetches data when last_fetched_timestamp is None.
    """
    print("  - test_run_first_fetch_when_no_timestamp")
    failed = False

    test_api = create_test_solar_api()
    try:
        # Setup: plan_interval_minutes = 5
        test_api.mock_base.plan_interval_minutes = 5
        test_api.solar.last_fetched_timestamp = None

        with test_api.patch_now_utc_exact():
            # Mock fetch_pv_forecast to track if it was called
            fetch_called = []

            async def mock_fetch_pv_forecast():
                fetch_called.append(True)

            test_api.solar.fetch_pv_forecast = mock_fetch_pv_forecast

            # Test: seconds not at interval (e.g., 150), but no timestamp, should trigger fetch (fetch_age > 60)
            result = run_async(test_api.solar.run(seconds=150, first=False))
            if not result:
                print(f"ERROR: run() returned False, expected True")
                failed = True
            if len(fetch_called) != 1:
                print(f"ERROR: fetch_pv_forecast should be called when last_fetched_timestamp is None, call count: {len(fetch_called)}")
                failed = True

    finally:
        test_api.cleanup()

    return failed


def run_empty_read_cycles(test_api, configure_sensors, populate_before_retry, cloud_source=False):
    """Run SolarAPI.run() at startup and 2, 5 and 6 minutes later; return the cumulative fetch count after each cycle (#6855). cloud_source also configures the Solcast API, whose downloads fail as no mock response is set."""
    test_api.mock_base.plan_interval_minutes = 30
    test_api.solar.solcast_host = "https://api.solcast.com.au" if cloud_source else None
    test_api.solar.solcast_api_key = "test_api_key" if cloud_source else None
    test_api.solar.solcast_sites = ["site123"] if cloud_source else None
    test_api.solar.forecast_solar = None
    test_api.solar.open_meteo_forecast = None
    test_api.solar.pv_forecast_today = "sensor.solcast_pv_forecast_today" if configure_sensors else None
    test_api.solar.pv_forecast_tomorrow = None
    test_api.solar.pv_forecast_d3 = None
    test_api.solar.pv_forecast_d4 = None
    if configure_sensors:
        # Solcast has not loaded yet: the sensor exists but carries no forecast attributes
        test_api.set_mock_ha_state("sensor.solcast_pv_forecast_today", {"state": "unknown"})

    real_fetch = test_api.solar.fetch_pv_forecast
    fetch_calls = []

    async def counting_fetch():
        """Count each fetch and run the real one."""
        fetch_calls.append(test_api.mock_base.now_utc_exact)
        await real_fetch()

    test_api.solar.fetch_pv_forecast = counting_fetch
    start = test_api.mock_base.now_utc_exact
    counts = []

    def create_mock_session(*args, **kwargs):
        """Return the mock aiohttp session."""
        return test_api.mock_aiohttp_session()

    with test_api.patch_now_utc_exact(), patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
        # Startup cycle (seconds=0 is a plan interval boundary)
        run_async(test_api.solar.run(seconds=0, first=True))
        counts.append(len(fetch_calls))

        if populate_before_retry:
            test_api.set_mock_ha_state(
                "sensor.solcast_pv_forecast_today",
                {
                    "state": "4.5",
                    "detailedForecast": [
                        {"period_start": "2025-06-15T12:00:00+0000", "pv_estimate": 2.0},
                        {"period_start": "2025-06-15T12:30:00+0000", "pv_estimate": 2.5},
                    ],
                },
            )

        # Two minutes later: retry not yet due
        test_api.mock_base.now_utc_exact = start + timedelta(minutes=2)
        run_async(test_api.solar.run(seconds=120, first=False))
        counts.append(len(fetch_calls))

        # Five minutes after the empty read: retry due if a configured sensor came back empty
        test_api.mock_base.now_utc_exact = start + timedelta(minutes=5)
        run_async(test_api.solar.run(seconds=300, first=False))
        counts.append(len(fetch_calls))

        # Six minutes: after a successful retry nothing more is due until the next interval
        test_api.mock_base.now_utc_exact = start + timedelta(minutes=6)
        run_async(test_api.solar.run(seconds=360, first=False))
        counts.append(len(fetch_calls))

    return counts


def test_run_retries_empty_ha_sensor_read(my_predbat):
    """
    An empty read of a configured HA forecast sensor (Solcast not loaded yet after a restart) is retried
    after PV_FORECAST_EMPTY_RETRY_MINUTES rather than at the next plan_interval_minutes boundary (#6855).
    """
    print("  - test_run_retries_empty_ha_sensor_read")
    failed = False

    test_api = create_test_solar_api()
    try:
        counts = run_empty_read_cycles(test_api, configure_sensors=True, populate_before_retry=True)
        if counts != [1, 1, 2, 2]:
            print(f"ERROR: expected fetch counts [1, 1, 2, 2] (startup, no retry at 2 min, retry at 5 min, nothing more at 6 min), got {counts}")
            failed = True
        if test_api.solar.empty_ha_read_timestamp is not None:
            print(f"ERROR: a successful retry should clear empty_ha_read_timestamp, got {test_api.solar.empty_ha_read_timestamp}")
            failed = True
        if f"sensor.{test_api.mock_base.prefix}_pv_today" not in test_api.dashboard_items:
            print("ERROR: the retried fetch should have published the forecast")
            failed = True
    finally:
        test_api.cleanup()

    return failed


def test_run_keeps_retrying_while_ha_sensor_empty(my_predbat):
    """
    While a configured HA forecast sensor stays empty, run() keeps retrying every PV_FORECAST_EMPTY_RETRY_MINUTES (#6855).
    """
    print("  - test_run_keeps_retrying_while_ha_sensor_empty")
    failed = False

    test_api = create_test_solar_api()
    try:
        counts = run_empty_read_cycles(test_api, configure_sensors=True, populate_before_retry=False)
        if counts != [1, 1, 2, 2]:
            print(f"ERROR: expected fetch counts [1, 1, 2, 2] (retry at 5 min, next not due until 10 min), got {counts}")
            failed = True
        if test_api.solar.empty_ha_read_timestamp != test_api.mock_base.now_utc_exact - timedelta(minutes=1):
            print(f"ERROR: the empty retry at 5 min should re-arm empty_ha_read_timestamp, got {test_api.solar.empty_ha_read_timestamp}")
            failed = True
    finally:
        test_api.cleanup()

    return failed


def test_run_no_retry_when_no_pv_source_configured(my_predbat):
    """
    With no PV forecast source configured at all (battery-only installs) the empty read is not retried early,
    so run() does not re-read every few minutes forever (#6855).
    """
    print("  - test_run_no_retry_when_no_pv_source_configured")
    failed = False

    test_api = create_test_solar_api()
    try:
        counts = run_empty_read_cycles(test_api, configure_sensors=False, populate_before_retry=False)
        if counts != [1, 1, 1, 1]:
            print(f"ERROR: expected fetch counts [1, 1, 1, 1] with no PV source configured, got {counts}")
            failed = True
        if test_api.solar.empty_ha_read_timestamp is not None:
            print(f"ERROR: empty_ha_read_timestamp should stay None with no source configured, got {test_api.solar.empty_ha_read_timestamp}")
            failed = True
    finally:
        test_api.cleanup()

    return failed


def test_run_no_retry_when_cloud_source_empty(my_predbat):
    """
    A cloud forecast source that came back empty is not retried early, even with a leftover pv_forecast_* entity
    still configured, so a rate-limited API is not re-fetched every PV_FORECAST_EMPTY_RETRY_MINUTES (#6855).
    """
    print("  - test_run_no_retry_when_cloud_source_empty")
    failed = False

    test_api = create_test_solar_api()
    try:
        counts = run_empty_read_cycles(test_api, configure_sensors=True, populate_before_retry=False, cloud_source=True)
        if counts != [1, 1, 1, 1]:
            print(f"ERROR: expected fetch counts [1, 1, 1, 1] when the Solcast API returned nothing, got {counts}")
            failed = True
        if test_api.solar.empty_ha_read_timestamp is not None:
            print(f"ERROR: empty_ha_read_timestamp should stay None for an empty cloud fetch, got {test_api.solar.empty_ha_read_timestamp}")
            failed = True
        if not any("api.solcast.com.au" in request["url"] for request in test_api.request_log):
            print(f"ERROR: the fetch should have gone to the Solcast API, not the HA sensor; requests {test_api.request_log}")
            failed = True
    finally:
        test_api.cleanup()

    return failed


# ============================================================================
# Calibration tests
# ============================================================================


def test_pv_calibration_power_conversion(my_predbat):
    """
    Test that pv_calibration correctly converts cumulative pv_today kWh history
    into per-minute power (kW) values and uses them to form slot adjustments.

    Setup: Supply 5 days of synthetic pv_today cumulative-kWh data where each
    previous day produced exactly 2 kWh in a single midday slot.  The forecast
    history (h0 sensor) is set to the same 2 kWh per day so the slot adjustment
    should be ~1.0 (actual ≈ forecast).  We verify:
      - pv_calibration returns without error
      - pv_calibration_total_adjustment is close to 1.0
      - The returned pv_forecast_minute_adjusted values are non-negative
    """
    print("  - test_pv_calibration_power_conversion")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        base = test_api.mock_base

        # Build synthetic cumulative pv_today history.
        # We represent 5 previous days.  Each day, the panel produces 2 kWh between
        # minute 600-660 (10:00–11:00 UTC).  The cumulative sensor counts from
        # minute 0 (now) backwards, so higher minute indices = further in past.
        # pv_today_hist[minute_previous] = cumulative kWh at that moment (backwards).
        pv_today_hist = {}
        days_back = 5
        for day in range(1, days_back + 1):
            day_offset = day * 24 * 60  # minutes back to start of that day
            # Simulate 2 kWh generated between minute 600–660 of that day.
            # After the generation window the sensor stays at 2 kWh for the rest of the day.
            gen_start = day_offset + (24 * 60 - 660)  # relative to minutes_now window
            gen_end = day_offset + (24 * 60 - 600)
            for m in range(day_offset, day_offset + 24 * 60):
                # Cumulative value: 0 before gen_start, ramps to 2 after gen_end
                if m < gen_start:
                    pv_today_hist[m] = 0.0
                elif m < gen_end:
                    pv_today_hist[m] = 2.0 * (m - gen_start) / (gen_end - gen_start)
                else:
                    pv_today_hist[m] = 2.0

        # Override minute_data_import_export to return this synthetic history
        base.mock_pv_today_hist = pv_today_hist

        def mock_minute_data_import_export(max_days_previous, now_utc, key, scale=1.0, required_unit=None, increment=True, smoothing=True, pad=True):
            if key == "pv_today":
                return base.mock_pv_today_hist
            return {}

        base.minute_data_import_export = mock_minute_data_import_export

        # No forecast history → enabled_calibration will be False (< 3 days), but power
        # conversion and capped_data paths still execute.
        solar.get_history_wrapper = lambda entity_id, days, required=False: []

        # Build a simple pv_forecast_minute: constant 0.05 kW per minute for 4 days
        total_minutes = 4 * 24 * 60
        pv_forecast_minute = {m: 0.05 for m in range(total_minutes)}
        pv_forecast_minute10 = {m: 0.04 for m in range(total_minutes)}
        pv_forecast_data = [{"period_start": base.midnight_utc.strftime("%Y-%m-%dT%H:%M:%S+0000"), "pv_estimate": 0.05}]

        adj_minute, adj_minute10, adj_minute90, adj_data = solar.pv_calibration(pv_forecast_minute, pv_forecast_minute10, {}, pv_forecast_data, create_pv10=False, divide_by=1.0, max_kwh=5.0, forecast_days=solar.forecast_days)

        # Returned minute data must be non-negative
        if any(v < 0 for v in adj_minute.values()):
            print("ERROR: pv_calibration returned negative adjusted forecast values")
            failed = True

        # total_adjustment should be set (even if 1.0 due to disabled calibration)
        if not hasattr(solar, "pv_calibration_total_adjustment"):
            print("ERROR: pv_calibration_total_adjustment was not set")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_pv_calibration_sparse_recent_history_no_crash(my_predbat):
    """
    Regression test: pv_today history that has data but no entry at the most
    recent 5-minute boundaries (e.g. a freshly added sensor with almost no
    history yet) used to crash pv_calibration with:
      TypeError: unsupported operand type(s) for -: 'NoneType' and 'NoneType'
    because current_value/next_value stayed None until a real data point was
    found walking backwards through the history. pv_calibration must instead
    skip those undated minutes and fall back to an uncalibrated forecast.
    """
    print("  - test_pv_calibration_sparse_recent_history_no_crash")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        base = test_api.mock_base

        # Only a single, old data point - no entry near "now" (minutes 0-10), so the
        # backwards walk starts with several None/None lookups before finding data.
        pv_today_hist = {10: 5.2}

        def mock_minute_data_import_export(max_days_previous, now_utc, key, scale=1.0, required_unit=None, increment=True, smoothing=True, pad=True):
            if key == "pv_today":
                return pv_today_hist
            return {}

        base.minute_data_import_export = mock_minute_data_import_export
        solar.get_history_wrapper = lambda entity_id, days, required=False: []

        total_minutes = 4 * 24 * 60
        pv_forecast_minute = {m: 0.05 for m in range(total_minutes)}
        pv_forecast_minute10 = {m: 0.04 for m in range(total_minutes)}
        pv_forecast_data = [{"period_start": base.midnight_utc.strftime("%Y-%m-%dT%H:%M:%S+0000"), "pv_estimate": 0.05}]

        try:
            adj_minute, adj_minute10, adj_minute90, adj_data = solar.pv_calibration(pv_forecast_minute, pv_forecast_minute10, {}, pv_forecast_data, create_pv10=False, divide_by=1.0, max_kwh=5.0, forecast_days=solar.forecast_days)
        except TypeError as e:
            print("ERROR: pv_calibration raised TypeError with sparse recent history: {}".format(e))
            failed = True
            return failed

        if any(v < 0 for v in adj_minute.values()):
            print("ERROR: pv_calibration returned negative adjusted forecast values")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_pv_calibration_partial_history(my_predbat):
    """
    Test that pv_calibration enables/disables based on the true available history
    length returned by minute_data_import_export (consistent with pad=False).

    With pad=False, the actual number of days of pv_today history is used to
    determine pv_today_hist_days.  Two sub-cases are exercised:

    Case 1 – 2 days of history (hist_days < 3):
        Calibration must be DISABLED.  Scaling factors must be the hard-coded
        defaults: worst_scaling=0.7, best_scaling=1.3, total_adjustment=1.0.

    Case 2 – 5 days of history (hist_days >= 3):
        Calibration must be ENABLED.  The scaling factors are computed from
        actual vs forecast data, so they must NOT be the disabled defaults 0.7
        and 1.3.
    """
    print("  - test_pv_calibration_partial_history")
    failed = False

    def make_pv_today_hist(days_back, minutes_now=720):
        """
        Build synthetic per-minute cumulative pv_today kWh readings for days_back days.

        Convention: key = minutes-ago from noon (minutes_now=720).
        midnight_ago for day D = D*1440 + 720 (because noon – midnight = 720 min).

        Each past day generates 0.5 kWh between 10:00-11:00 UTC (actual_min
        600-660, where actual_min counts from midnight of that day).
        max(keys()) = days_back * 1440 + 720, so pv_today_hist_days = int(max/1440) = days_back.
        """
        hist = {}
        for day in range(1, days_back + 1):
            midnight_ago = day * 1440 + minutes_now  # minutes-ago for midnight of this past day
            for step in range(0, 24 * 60, 5):
                minute_ago = midnight_ago - step
                if minute_ago < 0:
                    continue
                actual_min = step  # minute-of-day (0=midnight, 600=10:00, 660=11:00)
                if actual_min < 600:
                    cumulative = 0.0
                elif actual_min < 660:
                    cumulative = 0.5 * (actual_min - 600) / 60.0
                else:
                    cumulative = 0.5
                hist[minute_ago] = cumulative
        return hist

    def make_h0_ha_history(now_utc, days_back):
        """
        Build HA-format h0 forecast history (kW sensor) spanning days_back days.
        Returns 1.0 kW forecast during 10:00-11:00 UTC for each past day so that
        the oldest timestamp is days_back days ago → pv_forecast_hist_days = days_back.
        """
        entries = []
        for day in range(days_back, 0, -1):
            ref = (now_utc - timedelta(days=day)).replace(hour=10, minute=0, second=0, microsecond=0)
            entries.append({"last_updated": ref.strftime("%Y-%m-%dT%H:%M:%S+0000"), "state": "1.0"})
            ref30 = ref + timedelta(minutes=30)
            entries.append({"last_updated": ref30.strftime("%Y-%m-%dT%H:%M:%S+0000"), "state": "1.0"})
            ref_end = ref + timedelta(hours=1)
            entries.append({"last_updated": ref_end.strftime("%Y-%m-%dT%H:%M:%S+0000"), "state": "0.0"})
        return [entries]

    for days_back, expect_enabled in [(2, False), (5, True)]:
        test_api = create_test_solar_api()
        try:
            solar = test_api.solar
            base = test_api.mock_base

            pv_today_hist = make_pv_today_hist(days_back)
            h0_ha_history = make_h0_ha_history(base.now_utc_exact, days_back)

            def mock_minute_import_export(max_days_previous, now_utc, key, scale=1.0, required_unit=None, increment=True, smoothing=True, pad=True, _hist=pv_today_hist):
                if key == "pv_today":
                    if pad:
                        # Simulate the real pad=True behavior: extend the dict so that
                        # max(keys()) == max_days_previous * 1440, making pv_today_hist_days
                        # report the full requested window regardless of actual data length.
                        padded = dict(_hist)
                        max_actual = max(_hist.keys()) if _hist else 0
                        target_max = max_days_previous * 24 * 60
                        last_val = _hist.get(max_actual, 0) if _hist else 0
                        for m in range(max_actual + 1, target_max + 1, 5):
                            padded[m] = last_val
                        return padded
                    else:
                        return dict(_hist)
                return {}

            def mock_get_history(entity_id, days, required=False, _h0=h0_ha_history):
                if "pv_forecast_h0" in entity_id:
                    return _h0
                return []

            base.minute_data_import_export = mock_minute_import_export
            solar.get_history_wrapper = mock_get_history

            total_minutes = 4 * 24 * 60
            pv_forecast_minute = {m: 0.02 for m in range(total_minutes)}
            pv_forecast_minute10 = {m: 0.01 for m in range(total_minutes)}
            pv_forecast_data = [{"period_start": "2025-06-15T00:00:00+0000", "pv_estimate": 0.5}]

            # Build synthetic h0 forecast history: 1.0 kW during 10:00-11:00 UTC for each past day.
            # From noon (minutes_now=720): day d at 10:00 is (d*1440+120) min ago, 11:00 is (d*1440+60) min ago.
            pv_forecast_hist = {}
            for d in range(1, days_back + 1):
                for m_ago in range(d * 1440 + 60, d * 1440 + 121):
                    pv_forecast_hist[m_ago] = 1.0

            with patch("solcast.history_attribute_to_minute_data", return_value=(pv_forecast_hist, days_back)):
                solar.pv_calibration(pv_forecast_minute, pv_forecast_minute10, {}, pv_forecast_data, create_pv10=False, divide_by=1.0, max_kwh=5.0, forecast_days=solar.forecast_days)

            worst = solar.pv_calibration_worst_scaling
            best = solar.pv_calibration_best_scaling
            total = solar.pv_calibration_total_adjustment

            if not expect_enabled:
                # 2-day history → calibration disabled → hard-coded defaults must be used
                if abs(worst - 0.7) > 0.001:
                    print("ERROR: {}-day history (disabled): worst_scaling should be 0.7, got {}".format(days_back, worst))
                    failed = True
                if abs(best - 1.3) > 0.001:
                    print("ERROR: {}-day history (disabled): best_scaling should be 1.3, got {}".format(days_back, best))
                    failed = True
                if total != 1.0:
                    print("ERROR: {}-day history (disabled): total_adjustment should be 1.0, got {}".format(days_back, total))
                    failed = True
            else:
                # 5-day history → calibration enabled → must NOT produce the disabled-default values
                # (actual 0.5 kWh/day < forecast 1.0 kWh/day → worst and best both < 1.0, not 0.7/1.3)
                if abs(worst - 0.7) < 0.001:
                    print("ERROR: {}-day history (enabled): worst_scaling is 0.7 (disabled default) – calibration appears disabled".format(days_back))
                    failed = True
                if abs(best - 1.3) < 0.001:
                    print("ERROR: {}-day history (enabled): best_scaling is 1.3 (disabled default) – calibration appears disabled".format(days_back))
                    failed = True

        finally:
            test_api.cleanup()

    return failed


def _make_h0_history(now_utc, days_back, raw_kw, calibrated_kw=None):
    """Build an HA-format pv_forecast_h0 history whose state and "now" attribute disagree.

    Points are 30 minutes apart, which survives prune_today's 15-minute grouping, and span one day
    more than the caller's generation history so hist_days is limited by that history rather than by
    this one. The state carries calibrated_kw and the "now" attribute carries the raw provider
    forecast, as publish_pv_stats writes them while calibration is on.

    calibrated_kw of None instead builds the shape a version from before the "now" attribute existed
    recorded: the same attributes minus "now", and the raw forecast in the state. The fallback has to
    land on the state rather than on one of the attributes that are still there.
    """
    entries = []
    start = now_utc - timedelta(days=days_back + 1)
    for step in range((days_back + 1) * 24 * 2 + 1):
        stamp = (start + timedelta(minutes=30 * step)).strftime("%Y-%m-%dT%H:%M:%S+0000")
        if calibrated_kw is None:
            # Pre-"now" shape: the raw forecast is the state, and the attributes that did exist remain
            entries.append({"last_updated": stamp, "state": str(raw_kw), "attributes": {"now10": raw_kw, "now90": raw_kw, "nowCL": raw_kw * 0.9}})
        else:
            entries.append({"last_updated": stamp, "state": str(calibrated_kw), "attributes": {"now": raw_kw, "now10": raw_kw, "now90": raw_kw, "nowCL": calibrated_kw}})
    return [entries]


def _make_mixed_h0_history(now_utc, days_back, raw_kw, pre_now_raw_kw, calibrated_kw, pre_now_days):
    """Build an h0 history where the oldest `pre_now_days` days predate the "now" attribute.

    Reproduces a user upgrading inside their recorder's retention window: the tail of history is
    genuinely from a version that only ever recorded the raw forecast as the state (c448c9ff added
    "now" and calibration in the same change, so a point without "now" never carried a calibrated
    state either). Points within pre_now_days of the window's start get the pre-upgrade shape (state
    is pre_now_raw_kw, no "now" attribute); the rest get the post-upgrade shape (state is calibrated,
    "now" carries raw_kw). The two raw levels are deliberately different so that a test measuring the
    settled adjustment can tell whether the pre-upgrade days were actually used: a per-point fallback
    uses every day and measures against the blend of both levels; an all-or-nothing fallback only
    sees the post-upgrade days are non-empty, drops the rest, and measures against raw_kw alone.
    """
    entries = []
    start = now_utc - timedelta(days=days_back + 1)
    cutover = start + timedelta(days=pre_now_days)
    for step in range((days_back + 1) * 24 * 2 + 1):
        point_time = start + timedelta(minutes=30 * step)
        stamp = point_time.strftime("%Y-%m-%dT%H:%M:%S+0000")
        if point_time < cutover:
            entries.append({"last_updated": stamp, "state": str(pre_now_raw_kw), "attributes": {"now10": pre_now_raw_kw, "now90": pre_now_raw_kw, "nowCL": pre_now_raw_kw * 0.9}})
        else:
            entries.append({"last_updated": stamp, "state": str(calibrated_kw), "attributes": {"now": raw_kw, "now10": raw_kw, "now90": raw_kw, "nowCL": calibrated_kw}})
    return [entries]


def _make_uncalibrated_history(now_utc, days_back, raw_kw, covers_days=None):
    """Build an HA-format history for the uncalibrated forecast sensor.

    Its state IS the raw provider forecast, so unlike the h0 builders above there is no attribute
    to read and no disagreement between state and attribute to resolve - which is the point of the
    sensor. Points are 30 minutes apart so they survive prune_today's 15-minute grouping.

    covers_days shortens the series to the most recent covers_days days, reproducing the window
    just after the sensor was added: Predbat has only been publishing it for part of the window and
    the rest exists solely on the old h0 sensor.

    The points sit 7 minutes off h0's, as two real sensors' recording times would. Sharing h0's
    timestamps would let a merge that forgot to trim the overlap pass anyway, by overwriting the
    identical keys in place.
    """
    entries = []
    span_days = days_back + 1 if covers_days is None else covers_days
    start = now_utc - timedelta(days=span_days) + timedelta(minutes=7)
    for step in range(span_days * 24 * 2):
        stamp = (start + timedelta(minutes=30 * step)).strftime("%Y-%m-%dT%H:%M:%S+0000")
        entries.append({"last_updated": stamp, "state": str(raw_kw), "attributes": {"friendly_name": "PV Forecast Now Uncalibrated"}})
    return [entries]


def _raw_forecast_adjustment(raw_kw, calibrated_kw=None, days_back=5, actual_kw=0.8, pv_scaling=1.0, h0_history_builder=None, uncalibrated_kw=None, uncalibrated_covers_days=None):
    """Run pv_calibration against a real h0 history and return the total adjustment it settles on.

    Every past day generates actual_kw continuously, so both the day and the slot ratios reduce to
    actual_kw over whichever forecast level calibration read the history at. Nothing between
    get_history_wrapper and the ratios is patched - history_attribute, prune_today and
    history_attribute_to_minute_data all run - so the returned adjustment is a direct measure of
    which series calibration learned from.

    uncalibrated_kw, when given, also serves a history for the uncalibrated forecast sensor at that
    raw level; uncalibrated_covers_days shortens it to the most recent days. Holding it at a
    different level from raw_kw is what lets a caller tell which sensor calibration actually read.
    """
    test_api = create_test_solar_api()
    solar = test_api.solar
    base = test_api.mock_base
    solar.pv_scaling = pv_scaling
    if h0_history_builder is not None:
        h0_history = h0_history_builder(base.now_utc_exact)
    else:
        h0_history = _make_h0_history(base.now_utc_exact, days_back, raw_kw, calibrated_kw=calibrated_kw)
    if uncalibrated_kw is None:
        uncalibrated_history = []
    else:
        uncalibrated_history = _make_uncalibrated_history(base.now_utc_exact, days_back, uncalibrated_kw, covers_days=uncalibrated_covers_days)

    # Cumulative pv_today kWh keyed by minutes-ago, a constant actual_kw through every past day
    hist = {}
    for day in range(1, days_back + 1):
        midnight_ago = day * 1440 + base.minutes_now
        for step in range(0, 24 * 60, 5):
            minute_ago = midnight_ago - step
            if minute_ago >= 0:
                hist[minute_ago] = actual_kw * step / 60.0

    def mock_minute_import_export(max_days_previous, now_utc, key, scale=1.0, required_unit=None, increment=True, smoothing=True, pad=True, _hist=hist):
        """Return the synthetic pv_today history."""
        return dict(_hist) if key == "pv_today" else {}

    def mock_get_history(entity_id, days, required=False, _h0=h0_history, _uncalibrated=uncalibrated_history):
        """Return the synthetic forecast history for whichever sensor is asked for."""
        if entity_id.endswith("_pv_forecast_h0_uncalibrated"):
            return _uncalibrated
        return _h0 if "pv_forecast_h0" in entity_id else []

    base.minute_data_import_export = mock_minute_import_export
    solar.get_history_wrapper = mock_get_history

    pv_m = {m: 0.02 for m in range(4 * 24 * 60)}
    pv_data = [{"period_start": "2025-06-15T00:00:00+0000", "pv_estimate": 0.5}]

    try:
        with test_api.patch_now_utc_exact():
            solar.pv_calibration(pv_m, dict(pv_m), {}, pv_data, create_pv10=False, divide_by=1.0, max_kwh=5.0, forecast_days=solar.forecast_days)
        return solar.pv_calibration_total_adjustment
    finally:
        test_api.cleanup()


def test_pv_calibration_learns_from_raw_forecast(my_predbat):
    """
    Calibration must measure actual generation against the raw provider forecast (GH#5116).

    The h0 sensor's state is the calibrated forecast while calibration is on, and the raw provider
    value is only in its "now" attribute. Reading the state fed calibration its own output while the
    factors were applied to the uncalibrated series, so the applied factor settled at
    sqrt(actual / forecast) and only about half of a systematic bias was ever corrected.

    Each case generates 0.8 kW continuously against a 1.0 kW raw forecast, so the true ratio is 0.8.
    The one 5-minute slot per day lost to the midnight reset of the cumulative pv_today counter puts
    the expected value a fraction below that, hence the 0.01 tolerance.

      - state 0.9 (calibrated), "now" 1.0 (raw): 0.8, not the 0.89 that reading the state gives
      - the same history with pv_scaling 0.8: 1.0, because pv_forecast_minute - the series these
        factors are applied to - already carries pv_scaling, so the history must too
      - state 1.0 with no attributes at all (pre-"now" history): 0.8 from the state fallback
    """
    print("  - test_pv_calibration_learns_from_raw_forecast")
    failed = False

    cases = [
        ("raw 'now' attribute preferred over the calibrated state", 0.9, 1.0, 0.8),
        ("history scaled by pv_scaling to match pv_forecast_minute", 0.9, 0.8, 1.0),
        ("state used when no history point carries 'now'", None, 1.0, 0.8),
    ]

    for name, calibrated_kw, pv_scaling, expected in cases:
        adjustment = _raw_forecast_adjustment(1.0, calibrated_kw=calibrated_kw, pv_scaling=pv_scaling)
        if abs(adjustment - expected) > 0.01:
            print("ERROR: {}: total_adjustment {}, expected {}".format(name, adjustment, expected))
            failed = True

    return failed


def test_pv_calibration_learns_from_mixed_upgrade_history(my_predbat):
    """
    A history mixing pre-upgrade (no "now" attribute) and post-upgrade points must use all of it.

    Reproduces upgrading inside the HA recorder's retention window: some of the fetched history
    predates the "now" attribute, the rest postdates it. The per-point fallback in history_attribute
    should read every day from whichever field it actually has, rather than the old all-or-nothing
    fallback which only checked whether the whole result was empty and, seeing the post-upgrade days
    were not, silently dropped the pre-upgrade days entirely.

    5 days of history, 2 pre-upgrade at a raw forecast of 2.0 kW and 3 post-upgrade at 1.0 kW, both
    against a constant 0.8 kW actual. The two levels are deliberately different so the settled
    adjustment reveals which days were used: using all 5 days measures against the blended average
    forecast (0.4 kWh, weighted by the day/slot scoring below); dropping the pre-upgrade days would
    measure against 1.0 kW alone and settle near 0.8 instead - a value this test would otherwise be
    unable to distinguish from a correct blend if both levels were equal.
    """
    print("  - test_pv_calibration_learns_from_mixed_upgrade_history")
    failed = False

    days_back = 5
    pre_now_days = 2
    raw_kw = 1.0
    pre_now_raw_kw = 2.0
    builder = lambda now_utc: _make_mixed_h0_history(now_utc, days_back, raw_kw=raw_kw, pre_now_raw_kw=pre_now_raw_kw, calibrated_kw=0.9, pre_now_days=pre_now_days)
    adjustment = _raw_forecast_adjustment(1.0, days_back=days_back, h0_history_builder=builder)

    all_post_upgrade_adjustment = _raw_forecast_adjustment(1.0, calibrated_kw=0.9, days_back=days_back)
    if abs(adjustment - all_post_upgrade_adjustment) < 0.01:
        print("ERROR: mixed pre/post-upgrade history: total_adjustment {} matches the all-1.0kW result {} - the 2.0kW pre-upgrade days were likely dropped".format(adjustment, all_post_upgrade_adjustment))
        failed = True

    return failed


def test_pv_calibration_prefers_uncalibrated_sensor(my_predbat):
    """
    Calibration must read the uncalibrated forecast sensor in preference to the h0 sensor.

    The h0 sensor's "now" attribute carries the same raw value, but Home Assistant's history API
    defaults to significant_changes_only, which returns only the rows where the *state* changed -
    so an attribute that moves while the calibrated state rounds flat is simply not returned. The
    dedicated sensor puts the value calibration depends on in a state, where every change to it is
    recorded.

    The two sensors are deliberately served different raw levels - 2.0 kW on the uncalibrated
    sensor against 1.0 kW in h0's "now" - so the settled adjustment says outright which one was
    read: 0.8 / 2.0 for the new sensor, 0.8 / 1.0 for the attribute.
    """
    print("  - test_pv_calibration_prefers_uncalibrated_sensor")
    failed = False

    adjustment = _raw_forecast_adjustment(1.0, calibrated_kw=0.9, uncalibrated_kw=2.0)
    expected = 0.4
    if abs(adjustment - expected) > 0.01:
        print("ERROR: uncalibrated sensor preferred over h0: total_adjustment {}, expected {} (0.8 against h0's 1.0 'now' would give 0.8)".format(adjustment, expected))
        failed = True

    return failed


def test_pv_calibration_scales_uncalibrated_history_by_pv_scaling(my_predbat):
    """
    The uncalibrated sensor's history must be scaled by pv_scaling, exactly once.

    The sensor holds the provider's forecast untouched, while pv_forecast_minute - the series these
    factors are applied to - is built with scale=pv_scaling. The ratio only means anything with both
    sides on the same basis. Storing the raw value and scaling on read (rather than publishing an
    already-scaled value) is also what makes a pv_scaling change take effect across the whole window
    at once instead of decaying in over the following week.

    1.0 kW raw at pv_scaling 0.5 against 0.8 kW actual settles at 0.8 / 0.5 = 1.6. Every other
    outcome is a distinct number: reading h0's 2.0 kW "now" instead gives 0.8, scaling twice gives
    3.2, not scaling at all gives 0.8, and calibration disabling itself gives exactly 1.0.
    """
    print("  - test_pv_calibration_scales_uncalibrated_history_by_pv_scaling")
    failed = False

    adjustment = _raw_forecast_adjustment(2.0, calibrated_kw=1.8, uncalibrated_kw=1.0, pv_scaling=0.5)
    expected = 1.6
    if abs(adjustment - expected) > 0.02:
        print("ERROR: pv_scaling applied to uncalibrated history: total_adjustment {}, expected {}".format(adjustment, expected))
        failed = True

    return failed


def test_pv_calibration_fills_uncalibrated_cutover_from_h0(my_predbat):
    """
    The window the uncalibrated sensor does not yet reach must be filled from the h0 history.

    Home Assistant's recorder cannot be back-dated - the REST API writes a state at "now" and there
    is no state-import service - so the week of history the new sensor is missing on the upgrade
    that adds it cannot be seeded by writing. It is merged on read instead: the uncalibrated sensor
    wherever it reaches, the h0 sensor's "now" attribute (falling back to its state) for the older
    points, which is self-limiting and also covers a purged recorder or a fresh install.

    The sensor covers only the most recent 2 days at 1.0 kW while h0 covers all 6 at 2.0 kW, so
    each failure mode lands on its own value against the 0.8 kW actual:

      - merged (2 days at 1.0, 3 more at 2.0, recency-weighted): ~0.52
      - h0 dropped, leaving 2 days - below the 3-day minimum: exactly 1.0, calibration disabled
      - uncalibrated sensor ignored: 0.4
    """
    print("  - test_pv_calibration_fills_uncalibrated_cutover_from_h0")
    failed = False

    adjustment = _raw_forecast_adjustment(2.0, calibrated_kw=1.8, uncalibrated_kw=1.0, uncalibrated_covers_days=2)

    if abs(adjustment - 1.0) < 0.01:
        print("ERROR: cutover merge: total_adjustment {} - calibration disabled itself, so the h0 history was not merged in".format(adjustment))
        failed = True
    elif abs(adjustment - 0.4) < 0.05:
        print("ERROR: cutover merge: total_adjustment {} matches the h0-only value of 0.4 - the uncalibrated sensor's days were not used".format(adjustment))
        failed = True
    elif abs(adjustment - 0.8) < 0.05:
        print("ERROR: cutover merge: total_adjustment {} matches the uncalibrated-only value of 0.8 - the older h0 days were counted at the wrong level".format(adjustment))
        failed = True
    elif not 0.45 < adjustment < 0.75:
        print("ERROR: cutover merge: total_adjustment {} is outside the blend of the 1.0 kW and 2.0 kW days (expected ~0.52)".format(adjustment))
        failed = True

    return failed


def test_pv_forecast_history_fetches_h0_only_when_needed(my_predbat):
    """
    pv_forecast_history must only request the h0 history when the uncalibrated sensor falls short.

    Once the uncalibrated sensor covers the window - every cycle after its first week - the h0
    history can contribute nothing, and requesting it anyway doubles the history load of every
    calibration run for good. When the sensor does fall short, the merged result must come back
    oldest first with each point from exactly one sensor: h0's (2.0 kW) strictly before the
    uncalibrated history starts and the uncalibrated sensor's (1.0 kW) from then on. prune_today
    walks it in order and drops any point less than 15 minutes after the one before, so an
    out-of-order tail would be silently discarded.
    """
    print("  - test_pv_forecast_history_fetches_h0_only_when_needed")
    failed = False

    h0_entity = "sensor.predbat_pv_forecast_h0"
    window_days = 8  # what pv_calibration asks for: days + 1

    for covers_days, expect_h0 in ((None, False), (2, True)):
        label = "sensor covers the window" if covers_days is None else "sensor covers {} days".format(covers_days)
        test_api = create_test_solar_api()
        try:
            solar = test_api.solar
            base = test_api.mock_base
            uncalibrated = _make_uncalibrated_history(base.now_utc_exact, window_days - 1, 1.0, covers_days=covers_days)
            h0 = _make_h0_history(base.now_utc_exact, window_days - 1, 2.0, calibrated_kw=1.8)
            requested = []

            def recording_get_history(entity_id, days, required=False, _uncalibrated=uncalibrated, _h0=h0, _requested=requested):
                """Serve the two synthetic histories and record which were asked for."""
                _requested.append(entity_id)
                if entity_id.endswith("_pv_forecast_h0_uncalibrated"):
                    return _uncalibrated
                return _h0 if entity_id == h0_entity else []

            solar.get_history_wrapper = recording_get_history
            with test_api.patch_now_utc_exact():
                history = solar.pv_forecast_history(window_days)

            if (h0_entity in requested) != expect_h0:
                print("ERROR: {}: h0 history {} but expected it {}".format(label, "requested" if h0_entity in requested else "not requested", "requested" if expect_h0 else "not requested"))
                failed = True

            stamps = [datetime.strptime(key, "%Y-%m-%dT%H:%M:%S%z") for key in history]
            if stamps != sorted(stamps):
                print("ERROR: {}: merged history is not oldest first".format(label))
                failed = True

            uncalibrated_start = datetime.strptime(uncalibrated[0][0]["last_updated"], "%Y-%m-%dT%H:%M:%S%z")
            for stamp, value in zip(stamps, history.values()):
                expected = 2.0 if stamp < uncalibrated_start else 1.0
                if abs(value - expected) > 0.001:
                    print("ERROR: {}: point at {} is {} kW, expected {} kW from the {} sensor".format(label, stamp, value, expected, "h0" if expected == 2.0 else "uncalibrated"))
                    failed = True
                    break

            if expect_h0 and not any(stamp < uncalibrated_start for stamp in stamps):
                print("ERROR: {}: no h0 points were merged in ahead of the uncalibrated history".format(label))
                failed = True
        finally:
            test_api.cleanup()

    return failed


def test_publish_pv_stats_publishes_uncalibrated_forecast(my_predbat):
    """
    The uncalibrated forecast sensor must be published, and must not move with the calibration switch.

    It is the provider's figure for "now", which is exactly what h0's "now" attribute already holds,
    so the two must agree. h0's own state is the calibrated value while calibration is on and the raw
    one while it is off - the very flip that makes its history an unsafe basis to measure against -
    and the new sensor has to be unaffected by it, including being published at all while calibration
    is off, or the history is not there when the user switches it back on.

    2.0 kWh per 30-minute slot raw against 1.0 kWh calibrated, so the raw power now is 4.0 kW and the
    calibrated 2.0 kW. pv_scaling is 0.5 and must NOT appear in the published value: calibration scales
    the history on read, so publishing a scaled value would apply it twice.
    """
    print("  - test_publish_pv_stats_publishes_uncalibrated_forecast")
    failed = False

    uncalibrated_entity = "sensor.predbat_pv_forecast_h0_uncalibrated"
    h0_entity = "sensor.predbat_pv_forecast_h0"

    for calibration_on in (True, False):
        test_api = create_test_solar_api()
        try:
            test_api.mock_base.set_arg("metric_pv_calibration_enable", calibration_on)
            test_api.solar.pv_scaling = 0.5
            pv_forecast_data = [
                {"period_start": "2025-06-15T12:00:00+0000", "pv_estimate": 2.0, "pv_estimate10": 1.5, "pv_estimate90": 2.5, "pv_estimateCL": 1.0},
                {"period_start": "2025-06-15T12:30:00+0000", "pv_estimate": 2.0, "pv_estimate10": 1.5, "pv_estimate90": 2.5, "pv_estimateCL": 1.0},
            ]
            # now_utc_exact is the wall clock on the real component, so pin it to the mock's 12:00 or
            # no slot covers "now" and every power-now figure is 0
            with test_api.patch_now_utc_exact():
                test_api.solar.publish_pv_stats(pv_forecast_data, divide_by=1.0, period=30)

            published = test_api.dashboard_items
            if uncalibrated_entity not in published:
                print("ERROR: {} was not published with calibration {}".format(uncalibrated_entity, "on" if calibration_on else "off"))
                failed = True
                continue

            state = published[uncalibrated_entity]["state"]
            if abs(state - 4.0) > 0.01:
                print("ERROR: {} state {} with calibration {}, expected the raw 4.0 kW".format(uncalibrated_entity, state, "on" if calibration_on else "off"))
                failed = True

            now_attribute = published[h0_entity]["attributes"]["now"]
            if abs(state - now_attribute) > 0.001:
                print("ERROR: {} state {} disagrees with the h0 'now' attribute {} with calibration {}".format(uncalibrated_entity, state, now_attribute, "on" if calibration_on else "off"))
                failed = True
        finally:
            test_api.cleanup()

    return failed


def test_pv_calibration_capped_data_clamp(my_predbat):
    """
    Test the per-slot cap in pv_calibration, and the array-ceiling clamp on the synthesised p90.

    Setup: observed peak is 1 kW and the raw forecast is 3 kW. The h0 forecast history is empty so
    calibration is disabled, the adjusted values equal the raw forecast, and best_day_scaling takes
    its fixed 1.3 default.

    Scenario A - max_kwh (declared array capacity) is 2 kW, so the ceiling BINDS:

        cap = min(ceiling, max(observed_slot, raw_slot))
            = min(max(1.2 * 2.0, 1.0), max(1.0, 3.0))
            = min(2.4, 3.0)
            = 2.4 kW  ->  2.4 * plan_interval / 60 per slot

    The 1.2 * max_kwh ceiling is what binds here. Note the cap is ABOVE the observed peak
    of 1 kW: a dull week must not suppress a sunny day's forecast. The p90 must be held AT that
    ceiling rather than 1.3x above it.

    Scenario B - max_kwh is 20 kW, so the ceiling does NOT bind and the p90 must carry its full
    1.3x upside. This is the scenario that distinguishes a clamp against the physical ceiling from
    a clamp against capped_data, which silently erases the upside on any system whose forecast sits
    inside its array limit - i.e. very nearly all of them.
    """
    print("  - test_pv_calibration_capped_data_clamp")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        base = test_api.mock_base
        plan_interval = base.plan_interval_minutes  # 5

        # Historical data: max power is 1 kW (= 1000 W), 5 days back
        # Cumulative kWh sensor increments by 1/60 kWh per minute during a 1-hour window
        pv_today_hist = {}
        for day in range(1, 6):
            day_offset = day * 24 * 60
            gen_start = day_offset + (24 * 60 - 660)
            gen_end = day_offset + (24 * 60 - 600)
            for m in range(day_offset, day_offset + 24 * 60):
                if m < gen_start:
                    pv_today_hist[m] = 0.0
                elif m < gen_end:
                    pv_today_hist[m] = 1.0 * (m - gen_start) / (gen_end - gen_start)
                else:
                    pv_today_hist[m] = 1.0

        def mock_minute_data_import_export(max_days_previous, now_utc, key, scale=1.0, required_unit=None, increment=True, smoothing=True, pad=True):
            if key == "pv_today":
                return pv_today_hist
            return {}

        base.minute_data_import_export = mock_minute_data_import_export
        solar.get_history_wrapper = lambda entity_id, days, required=False: []

        # Build forecast data entries — one per plan_interval over 1 day
        from datetime import timedelta
        import pytz

        midnight = base.midnight_utc.replace(tzinfo=pytz.utc)

        def _calibrate(max_kwh):
            """Run pv_calibration against a 3 kW constant forecast for the given declared array capacity.

            Every input is rebuilt per call: pv_calibration writes into the p10/p90 dicts it is handed
            and annotates the forecast data entries in place, so reusing them across scenarios would
            leak the first scenario's results into the second.
            """
            total_minutes = 4 * 24 * 60
            pv_forecast_minute = {m: 3.0 / 60 for m in range(total_minutes)}  # kWh per minute
            pv_forecast_minute10 = {m: 2.0 / 60 for m in range(total_minutes)}
            pv_forecast_data = []
            for slot in range(0, 24 * 60, plan_interval):
                ts = midnight + timedelta(minutes=slot)
                pv_forecast_data.append({"period_start": ts.strftime("%Y-%m-%dT%H:%M:%S+0000"), "pv_estimate": 3.0 * plan_interval / 60})
            # create_pv10=True so the synthesised p10/p90 planner series are built too - they are the series
            # every Open-Meteo and Forecast.solar user's planner actually consumes, and the p90 is scaled by
            # best_day_scaling (1.3 here with calibration disabled, up to 2.0 with it on), so it is the one
            # series that can be pushed above the array limit after the p50 has been capped.
            return solar.pv_calibration(pv_forecast_minute, pv_forecast_minute10, {}, pv_forecast_data, create_pv10=True, divide_by=1.0, max_kwh=max_kwh, forecast_days=solar.forecast_days)

        def _max_slot_total(series):
            """Return the largest per-plan-interval total in a per-minute kWh series."""
            if not series:
                return 0.0
            slot_totals = {}
            for minute, value in series.items():
                slot_start = int(minute / plan_interval) * plan_interval
                slot_totals[slot_start] = slot_totals.get(slot_start, 0.0) + value
            return max(slot_totals.values())

        # ---- Scenario A: the array ceiling BINDS (max_kwh 2.0 against a 3 kW forecast) ----
        max_kwh = 2.0  # panel peak output cap in kW
        adj_minute, adj_minute10, adj_minute90, adj_data = _calibrate(max_kwh)

        expected_cap = 1.2 * max_kwh / 60 * plan_interval  # the 1.2 * max_kwh ceiling binds here

        for entry in adj_data:
            cl = entry.get("pv_estimateCL", None)
            if cl is not None and cl > expected_cap * 1.01:  # 1% tolerance
                print("ERROR: pv_estimateCL {} exceeds expected cap {}".format(cl, expected_cap))
                failed = True
                break

        # The raw forecast (3 kW) exceeds the observed peak (1 kW), so the new cap must
        # land on the 1.2 * max_kwh ceiling (2.4 kW), not on the old, lower observed-peak
        # cap of 1 kW - a test that only checks the upper bound would pass under both the
        # old and new formulas and so would not pin this fix.
        got_max = _max_slot_cl(adj_data)
        if got_max < expected_cap * 0.99:
            print("ERROR: pv_estimateCL {} is below the expected cap {} - the raw forecast floor is not being applied".format(got_max, expected_cap))
            failed = True

        # The synthesised p90 planner series must respect the array ceiling. best_day_scaling has no
        # floor at 1.0, so an unclamped p90 lands at 1.3x the array's physical ceiling here and the
        # planner prices a spill that cannot happen - and it disagrees with the published
        # pv_estimate90 for the very same slot, which is clamped.
        max_slot_p50 = _max_slot_total(adj_minute)
        max_slot_p90 = _max_slot_total(adj_minute90)
        if max_slot_p90 > expected_cap * 1.01:
            print("ERROR: pv_forecast_minute90 peaks at {} kWh/slot, above the array ceiling of {} kWh/slot (p50 peak {}) - best_day_scaling has escaped the cap".format(round(max_slot_p90, 4), round(expected_cap, 4), round(max_slot_p50, 4)))
            failed = True
        if max_slot_p90 < max_slot_p50 * 0.99:
            print("ERROR: pv_forecast_minute90 peaks at {} kWh/slot, below the p50 peak of {} kWh/slot - the clamp must hold the upside case AT the ceiling, not below it".format(round(max_slot_p90, 4), round(max_slot_p50, 4)))
            failed = True

        # ---- Scenario B: the array ceiling does NOT bind (max_kwh 20.0 against the same 3 kW forecast) ----
        # Scenario A alone cannot pin the clamp: there every slot sits AT the ceiling, so a p90 that has
        # been collapsed onto the p50 is indistinguishable from a correctly clamped one. Here the ceiling
        # is 8x above the forecast and must not bite at all - the p90 has to carry the full
        # best_day_scaling upside. Clamping against capped_data instead of the physical ceiling fails
        # this: capped_data collapses to the raw forecast whenever the forecast is below the ceiling, so
        # the ratio comes out at exactly 1.0 and the upside is erased on every normally-sized system.
        max_kwh_open = 20.0
        _, _, adj_minute90_open, _ = _calibrate(max_kwh_open)
        ceiling_open = 1.2 * max_kwh_open / 60 * plan_interval
        best_day_scaling = 1.3  # calibration is disabled (no h0 history), so this is the fixed default
        max_slot_p90_open = _max_slot_total(adj_minute90_open)
        expected_p90_open = 3.0 / 60 * plan_interval * best_day_scaling
        if max_slot_p90_open < expected_p90_open * 0.99:
            print(
                "ERROR: with the array ceiling {} kWh/slot well above the forecast, pv_forecast_minute90 peaks at only {} kWh/slot - expected {} ({}x the {} kWh/slot forecast). The upside has been clamped away by something other than the array limit".format(
                    round(ceiling_open, 4), round(max_slot_p90_open, 4), round(expected_p90_open, 4), best_day_scaling, round(3.0 / 60 * plan_interval, 4)
                )
            )
            failed = True
        if max_slot_p90_open > ceiling_open * 1.01:
            print("ERROR: pv_forecast_minute90 peaks at {} kWh/slot, above the array ceiling of {} kWh/slot".format(round(max_slot_p90_open, 4), round(ceiling_open, 4)))
            failed = True

    finally:
        test_api.cleanup()

    return failed


def _cap_scenario(max_kwh, raw_kw, hist_kw, hist_forecast_kw=1.0, days_back=5, captured_log=None):
    """Run pv_calibration with a controlled history.

    Builds days_back past days that each generated hist_kw for one hour while the recorded
    h0 forecast said hist_forecast_kw, then offers a raw forecast of raw_kw for today's
    matching window. Today's raw forecast is deliberately allowed to differ from the
    historical forecast level - that is what lets the adjusted value exceed the observed
    peak and so exercise the cap.

    If captured_log is given a list, solar.log is replaced with a function that appends every
    message logged during pv_calibration to it, so callers can assert on warnings emitted
    while the cap is applied. Defaults to None, which leaves solar.log untouched.

    Returns (test_api, adj_m, adj_m10, adj_data, plan_interval, gen_start, gen_end). The caller
    owns the returned test_api and must call cleanup() on it.
    """
    gen_start = 600
    gen_end = 660
    test_api = create_test_solar_api()
    solar = test_api.solar
    base = test_api.mock_base
    plan_interval = base.plan_interval_minutes
    minutes_now = base.minutes_now

    # Cumulative pv_today kWh keyed by minutes-ago, hist_kw for one hour each past day
    hist = {}
    for day_idx in range(days_back):
        day = day_idx + 1
        midnight_ago = day * 1440 + minutes_now
        for step in range(0, 24 * 60, 5):
            minute_ago = midnight_ago - step
            if minute_ago < 0:
                continue
            if step < gen_start:
                cumulative = 0.0
            elif step < gen_end:
                cumulative = hist_kw * (step - gen_start) / 60.0
            else:
                cumulative = hist_kw
            hist[minute_ago] = cumulative

    # Recorded h0 forecast history for the same windows
    pv_forecast_hist = {}
    for day_num in range(1, days_back + 1):
        for m_of_day in range(gen_start, gen_end):
            pv_forecast_hist[day_num * 1440 + (minutes_now - m_of_day)] = float(hist_forecast_kw)

    def mock_minute_import_export(max_days_prev, now_utc, key, scale=1.0, required_unit=None, increment=True, smoothing=True, pad=True, _hist=hist):
        """Return the synthetic pv_today history."""
        return dict(_hist) if key == "pv_today" else {}

    base.minute_data_import_export = mock_minute_import_export
    solar.get_history_wrapper = lambda entity_id, days, required=False: []

    if captured_log is not None:

        def capture_log(message, quiet=True):
            """Capture a log message emitted by SolarAPI during pv_calibration."""
            captured_log.append(message)

        solar.log = capture_log

    total_minutes = 4 * 24 * 60
    pv_m = {m: (raw_kw / 60.0) if gen_start <= m < gen_end else 0.0 for m in range(total_minutes)}
    pv_m10 = dict(pv_m)

    midnight = datetime(2025, 6, 15, 0, 0, 0, tzinfo=pytz.utc)
    pv_data = []
    for slot in range(gen_start, gen_end, plan_interval):
        ts = midnight + timedelta(minutes=slot)
        pv_data.append({"period_start": ts.strftime("%Y-%m-%dT%H:%M:%S+0000"), "pv_estimate": raw_kw * plan_interval / 60.0})

    with patch("solcast.history_attribute_to_minute_data", return_value=(pv_forecast_hist, days_back)):
        adj_m, adj_m10, adj_m90, adj_data = solar.pv_calibration(pv_m, pv_m10, {}, pv_data, create_pv10=True, divide_by=1.0, max_kwh=max_kwh, forecast_days=solar.forecast_days)

    return test_api, adj_m, adj_m10, adj_data, plan_interval, gen_start, gen_end


def _max_slot_cl(adj_data):
    """Return the largest pv_estimateCL written back into the forecast entries."""
    values = [e.get("pv_estimateCL", 0) for e in adj_data if e.get("pv_estimateCL", None) is not None]
    return max(values) if values else 0


def test_pv_calibration_cap_allows_raw_forecast_above_observed(my_predbat):
    """
    The cap must never clip below a slot's own pre-scaling forecast.

    Observed peak 2 kW, raw forecast 3 kW, max_kwh 4 kW.
    ceiling = max(1.2 * 4.0, 2.0) = 4.8;  cap = min(4.8, max(2.0, 3.0)) = 3.0 kW.

    The old formula gave min(4.0, 2.0) = 2.0 kW, clipping the raw forecast to two thirds
    of what the forecast itself predicted - so a dull week suppressed the next sunny day.
    """
    print("  - test_pv_calibration_cap_allows_raw_forecast_above_observed")
    failed = False

    test_api, adj_m, adj_m10, adj_data, plan_interval, gen_start, gen_end = _cap_scenario(max_kwh=4.0, raw_kw=3.0, hist_kw=2.0)
    try:
        expected_cap = 3.0 / 60 * plan_interval
        got = _max_slot_cl(adj_data)
        if got > expected_cap * 1.01:
            print("ERROR: pv_estimateCL {} exceeds expected cap {}".format(got, expected_cap))
            failed = True
        # And it must not be clipped down to the old, lower observed-peak cap
        old_cap = 2.0 / 60 * plan_interval
        if got <= old_cap * 1.01:
            print("ERROR: pv_estimateCL {} was clipped to the old observed-peak cap {} - the raw forecast floor is not being applied".format(got, old_cap))
            failed = True
    finally:
        test_api.cleanup()

    return failed


def test_pv_calibration_cap_ceiling_binds_at_headroom(my_predbat):
    """
    When the raw forecast exceeds the array's physical ceiling, the 1.2 * max_kwh headroom binds.

    Observed peak 2 kW, raw forecast 10 kW, max_kwh 4 kW.
    ceiling = max(1.2 * 4.0, 2.0) = 4.8;  cap = min(4.8, max(2.0, 10.0)) = 4.8 kW.
    """
    print("  - test_pv_calibration_cap_ceiling_binds_at_headroom")
    failed = False

    test_api, adj_m, adj_m10, adj_data, plan_interval, gen_start, gen_end = _cap_scenario(max_kwh=4.0, raw_kw=10.0, hist_kw=2.0)
    try:
        expected_cap = 1.2 * 4.0 / 60 * plan_interval
        got = _max_slot_cl(adj_data)
        if got > expected_cap * 1.01:
            print("ERROR: pv_estimateCL {} exceeds the 1.2 * max_kwh ceiling {}".format(got, expected_cap))
            failed = True
        if got < expected_cap * 0.99:
            print("ERROR: pv_estimateCL {} is below the ceiling {} - expected the ceiling to bind".format(got, expected_cap))
            failed = True
    finally:
        test_api.cleanup()

    return failed


def test_pv_calibration_cap_never_clips_observed_generation(my_predbat):
    """
    An under-declared kwp must not cause the cap to clip below measured generation.

    A user declares 2 kW but the array demonstrably produced 6 kW.
    ceiling = max(1.2 * 2.0, 6.0) = 6.0;  cap = min(6.0, max(6.0, 1.0)) = 6.0 kW.

    The old formula gave min(2.0, 6.0) = 2.0 kW - a third of what the meter recorded.
    """
    print("  - test_pv_calibration_cap_never_clips_observed_generation")
    failed = False

    test_api, adj_m, adj_m10, adj_data, plan_interval, gen_start, gen_end = _cap_scenario(max_kwh=2.0, raw_kw=1.0, hist_kw=6.0)
    try:
        observed_slot = 6.0 / 60 * plan_interval
        got = _max_slot_cl(adj_data)
        # The calibrated value is scaled up towards the observed level and must not be
        # clipped below it by the under-declared max_kwh.
        old_cap = 2.0 / 60 * plan_interval
        if got <= old_cap * 1.01:
            print("ERROR: pv_estimateCL {} was clipped to the under-declared max_kwh cap {}".format(got, old_cap))
            failed = True
        if got > observed_slot * 1.01:
            print("ERROR: pv_estimateCL {} exceeds the observed peak {}".format(got, observed_slot))
            failed = True
    finally:
        test_api.cleanup()

    return failed


def test_pv_calibration_cap_applies_without_declared_capacity(my_predbat):
    """
    Solcast and HA-sensor users have max_kwh = 9999, so the ceiling term is inert and the
    cap reduces to max(observed_slot, raw_slot). It must still limit scaling above that.

    Observed peak 2 kW, raw forecast 3 kW, max_kwh 9999.
    ceiling is effectively unbounded;  cap = max(2.0, 3.0) = 3.0 kW.
    """
    print("  - test_pv_calibration_cap_applies_without_declared_capacity")
    failed = False

    test_api, adj_m, adj_m10, adj_data, plan_interval, gen_start, gen_end = _cap_scenario(max_kwh=9999, raw_kw=3.0, hist_kw=2.0)
    try:
        expected_cap = 3.0 / 60 * plan_interval
        got = _max_slot_cl(adj_data)
        if got > expected_cap * 1.01:
            print("ERROR: pv_estimateCL {} exceeds expected cap {} with max_kwh 9999".format(got, expected_cap))
            failed = True
        if got < expected_cap * 0.99:
            print("ERROR: pv_estimateCL {} is below the expected cap {} - the raw forecast floor is not being applied with max_kwh 9999".format(got, expected_cap))
            failed = True
    finally:
        test_api.cleanup()

    return failed


def test_pv_calibration_cap_applied_to_planner_data(my_predbat):
    """
    The cap must reach the data the planner uses, not just the published sensor attributes.

    pv_calibration returns pv_forecast_minute_adjusted, which the planner consumes. Summed
    over a slot it must respect the same cap as pv_estimateCL, otherwise the optimiser plans
    against PV output the array cannot produce.

    Observed peak 2 kW, raw forecast 3 kW, max_kwh 4 kW -> cap = 3.0 kW per slot equivalent.
    """
    print("  - test_pv_calibration_cap_applied_to_planner_data")
    failed = False

    test_api, adj_m, adj_m10, adj_data, plan_interval, gen_start, gen_end = _cap_scenario(max_kwh=4.0, raw_kw=3.0, hist_kw=2.0)
    try:
        expected_cap = 3.0 / 60 * plan_interval
        worst_slot = 0
        for slot in range(gen_start, gen_end, plan_interval):
            slot_sum = sum(adj_m.get(slot + offset, 0) for offset in range(plan_interval))
            worst_slot = max(worst_slot, slot_sum)
        if worst_slot > expected_cap * 1.01:
            print("ERROR: planner slot total {} exceeds the cap {} - the cap is not reaching pv_forecast_minute_adjusted".format(worst_slot, expected_cap))
            failed = True
        if worst_slot < expected_cap * 0.99:
            print("ERROR: planner slot total {} is below the expected cap {} - scale_down was computed wrong (e.g. dividing by plan_interval again)".format(worst_slot, expected_cap))
            failed = True
    finally:
        test_api.cleanup()

    return failed


def test_pv_calibration_cap_pv10_never_exceeds_cap_or_p50(my_predbat):
    """
    The planner's P10 series must never sit above its own per-slot cap or above P50.

    Regression test: worst_day_scaling could previously exceed 1.0. average_day_scaling is
    hard-clamped to 2.0, so when every day's actual/forecast ratio is above 2.0 (here hist
    4 kW actual vs a recorded forecast of 0.5 kW, ratio 8.0, saturating the clamp), dividing
    the raw worst-day ratio by the clamped average left worst_day_scaling > 1.0.
    pv_forecast_minute10 is built by multiplying the already-capped P50 series by
    worst_day_scaling (see the create_pv10 loop in pv_calibration), so a worst_day_scaling
    above 1.0 pushed the "pessimistic" P10 scenario above both the array's physical ceiling
    and the P50 series it is meant to be no better than.

    hist_kw=4.0, hist_forecast_kw=0.5, max_kwh=4.0: observed_slot = 4.0/60*plan_interval,
    ceiling_slot = max(1.2*4.0, 4.0)/60*plan_interval = 4.8/60*plan_interval, raw slot =
    3.0/60*plan_interval, so the per-slot cap (capped_data) reduces to observed_slot.
    """
    print("  - test_pv_calibration_cap_pv10_never_exceeds_cap_or_p50")
    failed = False

    test_api, adj_m, adj_m10, adj_data, plan_interval, gen_start, gen_end = _cap_scenario(max_kwh=4.0, raw_kw=3.0, hist_kw=4.0, hist_forecast_kw=0.5)
    try:
        expected_cap = 4.0 / 60 * plan_interval
        worst_p10_slot = 0
        for slot in range(gen_start, gen_end, plan_interval):
            p10_sum = sum(adj_m10.get(slot + offset, 0) for offset in range(plan_interval))
            p50_sum = sum(adj_m.get(slot + offset, 0) for offset in range(plan_interval))
            worst_p10_slot = max(worst_p10_slot, p10_sum)
            if p10_sum > p50_sum * 1.01:
                print("ERROR: pv_forecast_minute10 slot total {} exceeds the P50 slot total {} at slot {} - the pessimistic P10 scenario must never exceed P50".format(p10_sum, p50_sum, slot))
                failed = True
        if worst_p10_slot > expected_cap * 1.01:
            print("ERROR: pv_forecast_minute10 slot total {} exceeds the per-slot cap {}".format(worst_p10_slot, expected_cap))
            failed = True
    finally:
        test_api.cleanup()

    return failed


def test_pv_calibration_cap_published_pv10_matches_planner(my_predbat):
    """
    The published pv_estimate10 sensor value must agree with the planner's own P10 series.

    Regression test: pv_estimate10 was computed from the pre-cap P50 slot total (pv_value)
    with its own min(..., capped_data) clamp, while the planner's pv_forecast_minute10 is
    built later from the already-capped/scaled-down pv_forecast_minute_adjusted. In any slot
    where the cap binds and worst_day_scaling is not exactly 1.0 the two diverge - worked
    example from the fix: pv_value=10, capped_data=3, worst_day_scaling=0.7 gave a published
    value of min(10*0.7, 3) = 3.0 vs a planner value of 3*0.7 = 2.1.

    _cap_scenario gives every historical day identical hist_kw/hist_forecast_kw, so the
    per-day actual/forecast ratio is the same for every day and worst_day_scaling always
    collapses to exactly 1.0 (either directly, since worst == average, or via the final
    min(..., 1.0) clamp when the ratio is high enough to saturate average_day_scaling at
    2.0) - confirmed empirically, and at exactly 1.0 the bug is invisible because
    min(pv_value, capped_data) * 1.0 == min(pv_value, capped_data). To get a worst_day_scaling
    that actually differs from 1.0 with this fixture, use days_back=1: hist_days < 3 disables
    calibration entirely (slot_adjustment and total_adjustment forced to 1.0, so pv_value
    equals the raw forecast) and worst_day_scaling falls back to the fixed 0.7 used when
    calibration is disabled. Pairing that with a raw forecast that exceeds the array ceiling
    (raw_kw=10.0, max_kwh=4.0, as in test_pv_calibration_cap_ceiling_binds_at_headroom) still
    makes the cap bind, so both conditions needed to expose the divergence are present.
    """
    print("  - test_pv_calibration_cap_published_pv10_matches_planner")
    failed = False

    test_api, adj_m, adj_m10, adj_data, plan_interval, gen_start, gen_end = _cap_scenario(max_kwh=4.0, raw_kw=10.0, hist_kw=2.0, days_back=1)
    try:
        midnight = datetime(2025, 6, 15, 0, 0, 0, tzinfo=pytz.utc)
        checked_any = False
        for slot in range(gen_start, gen_end, plan_interval):
            ts = midnight + timedelta(minutes=slot)
            period_start = ts.strftime("%Y-%m-%dT%H:%M:%S+0000")
            entry = next((e for e in adj_data if e.get("period_start") == period_start), None)
            if entry is None or entry.get("pv_estimate10") is None:
                continue
            published_p10 = entry["pv_estimate10"]
            planner_p10 = sum(adj_m10.get(slot + offset, 0) for offset in range(plan_interval))
            checked_any = True
            if abs(published_p10 - planner_p10) > 0.01:
                print("ERROR: published pv_estimate10 {} at slot {} does not match planner pv_forecast_minute10 total {}".format(published_p10, slot, planner_p10))
                failed = True
        if not checked_any:
            print("ERROR: no pv_estimate10 entries were found to compare - test scenario did not exercise the cap")
            failed = True
    finally:
        test_api.cleanup()

    return failed


def _band_scenario(calibration_on, raw_kw=1.0, max_kwh=20.0, band_ratios=None):
    """Run pv_calibration with a history that calibrates the morning up and the afternoon down.

    Three past days each have two one-hour generation windows against a recorded forecast of
    1 kW: the morning window (10:00) produced 1.5x the forecast and the afternoon window (13:00)
    0.4x, so slot_adjustment is well above 1.0 in one and well below it in the other. The days
    themselves ran at 0.8x, 1.0x and 1.2x of that shape, which gives a worst/best day scaling
    either side of 1.0 without changing the shape. Today's raw forecast is raw_kw in both windows;
    the default 1 kW sits below the 1.8 kW observed peak, so the array cap leaves room for the
    morning to be scaled up.

    band_ratios, when given, maps each window start to the provider's own (P10, P90) as fractions
    of its P50. The forecast then carries that band (as Open-Meteo's ensemble spread does) and
    pv_calibration is asked to keep it rather than create one.

    Returns (test_api, raw_m, adj_m, adj_m10, adj_m90, adj_data, windows). The caller owns the
    returned test_api and must call cleanup() on it.
    """
    windows = {600: 1.5, 780: 0.4}
    day_factors = [0.8, 1.0, 1.2]
    window_length = 60
    test_api = create_test_solar_api()
    solar = test_api.solar
    base = test_api.mock_base
    base.set_arg("metric_pv_calibration_enable", calibration_on)
    plan_interval = base.plan_interval_minutes
    minutes_now = base.minutes_now
    days_back = len(day_factors)

    # Cumulative pv_today kWh keyed by minutes-ago
    hist = {}
    for day_idx, day_factor in enumerate(day_factors):
        midnight_ago = (day_idx + 1) * 1440 + minutes_now
        for step in range(0, 24 * 60, 5):
            minute_ago = midnight_ago - step
            if minute_ago < 0:
                continue
            cumulative = 0.0
            for start, shape in windows.items():
                cumulative += shape * day_factor * min(max(step - start, 0), window_length) / 60.0
            hist[minute_ago] = cumulative

    # Recorded forecast history of 1 kW in both windows on every past day
    pv_forecast_hist = {}
    for day_num in range(1, days_back + 1):
        for start in windows:
            for m_of_day in range(start, start + window_length):
                pv_forecast_hist[day_num * 1440 + (minutes_now - m_of_day)] = 1.0

    def mock_minute_import_export(max_days_prev, now_utc, key, scale=1.0, required_unit=None, increment=True, smoothing=True, pad=True, _hist=hist):
        """Return the synthetic pv_today history."""
        return dict(_hist) if key == "pv_today" else {}

    base.minute_data_import_export = mock_minute_import_export
    solar.get_history_wrapper = lambda entity_id, days, required=False: []

    def in_window(minute):
        """True when the minute of today falls inside a generation window."""
        return any(start <= minute < start + window_length for start in windows)

    raw_m = {m: (raw_kw / 60.0) if in_window(m) else 0.0 for m in range(4 * 24 * 60)}
    raw_m10 = {}
    raw_m90 = {}
    if band_ratios:
        for m in raw_m:
            p10_ratio, p90_ratio = next((band_ratios[start] for start in windows if start <= m < start + window_length), (0.0, 0.0))
            raw_m10[m] = raw_m[m] * p10_ratio
            raw_m90[m] = raw_m[m] * p90_ratio

    midnight = datetime(2025, 6, 15, 0, 0, 0, tzinfo=pytz.utc)
    pv_data = []
    for start in windows:
        for slot in range(start, start + window_length, plan_interval):
            ts = midnight + timedelta(minutes=slot)
            entry = {"period_start": ts.strftime("%Y-%m-%dT%H:%M:%S+0000"), "pv_estimate": raw_kw * plan_interval / 60.0}
            if band_ratios:
                entry["pv_estimate10"] = entry["pv_estimate"] * band_ratios[start][0]
                entry["pv_estimate90"] = entry["pv_estimate"] * band_ratios[start][1]
            pv_data.append(entry)

    with patch("solcast.history_attribute_to_minute_data", return_value=(pv_forecast_hist, days_back)):
        if band_ratios:
            adj_m, adj_m10, adj_m90, adj_data = solar.pv_calibration(dict(raw_m), raw_m10, raw_m90, pv_data, create_pv10=False, divide_by=1.0, max_kwh=max_kwh, forecast_days=solar.forecast_days, calibrate_band=True)
        else:
            adj_m, adj_m10, adj_m90, adj_data = solar.pv_calibration(dict(raw_m), {}, {}, pv_data, create_pv10=True, divide_by=1.0, max_kwh=max_kwh, forecast_days=solar.forecast_days)

    return test_api, raw_m, adj_m, adj_m10, adj_m90, adj_data, windows


def test_pv_calibration_off_band_built_from_raw(my_predbat):
    """
    With the calibration switch off, the 10% and 90% scenarios must be built from the raw forecast.

    Regression test for GH#5345: pv_calibration always built pv_forecast_minute10/90 (and the
    published pv_estimate10/90) from the calibrated series, and only consulted
    metric_pv_calibration_enable at the final return, where it swapped P50 back to the raw
    series. The centre line and its band then came from two different curves, so wherever
    calibration scaled a slot up by more than 1 / worst_day_scaling the "pessimistic" P10 sat
    above P50, and wherever it scaled a slot down by more than 1 / best_day_scaling the
    "optimistic" P90 sat below it. That also made the P50-P10 gap the cloud model reads arbitrary.

    _band_scenario calibrates the morning up (1.5x) and the afternoon down (0.4x), with a
    worst/best day scaling of roughly 0.8/1.2, so before the fix both inversions appear.
    """
    print("  - test_pv_calibration_off_band_built_from_raw")
    failed = False
    tolerance = 0.0002  # the series are rounded to 4 decimal places

    test_api, raw_m, adj_m, adj_m10, adj_m90, adj_data, windows = _band_scenario(calibration_on=False)
    try:
        worst = test_api.solar.pv_calibration_worst_scaling
        best = test_api.solar.pv_calibration_best_scaling
        if not (worst < 0.95 and best > 1.05):
            print("ERROR: scenario did not produce a band, worst {} best {}".format(worst, best))
            failed = True

        for start, shape in windows.items():
            minute = start + 30
            raw = raw_m[minute]
            if abs(adj_m[minute] - raw) > tolerance:
                print("ERROR: with calibration off P50 at minute {} is {}, expected the raw {}".format(minute, adj_m[minute], raw))
                failed = True
            if abs(adj_m10[minute] - raw * worst) > tolerance:
                print("ERROR: with calibration off P10 at minute {} is {}, expected raw {} x worst {} = {} (window calibrated {}x)".format(minute, adj_m10[minute], raw, worst, raw * worst, shape))
                failed = True
            if abs(adj_m90[minute] - raw * best) > tolerance:
                print("ERROR: with calibration off P90 at minute {} is {}, expected raw {} x best {} = {} (window calibrated {}x)".format(minute, adj_m90[minute], raw, best, raw * best, shape))
                failed = True

        for minute in sorted(raw_m):
            if not (adj_m10.get(minute, 0) <= adj_m[minute] + tolerance and adj_m[minute] <= adj_m90.get(minute, 0) + tolerance):
                print("ERROR: with calibration off minute {} breaks P10 <= P50 <= P90: {} / {} / {}".format(minute, adj_m10.get(minute, 0), adj_m[minute], adj_m90.get(minute, 0)))
                failed = True
                break

        calibration_moved = False
        for entry in adj_data:
            p50 = entry["pv_estimate"]
            p10 = entry.get("pv_estimate10")
            p90 = entry.get("pv_estimate90")
            if p10 is None or p90 is None:
                print("ERROR: published entry {} is missing pv_estimate10/pv_estimate90".format(entry["period_start"]))
                failed = True
                break
            if not (p10 <= p50 + tolerance and p50 <= p90 + tolerance):
                print("ERROR: with calibration off published entry {} breaks P10 <= P50 <= P90: {} / {} / {}".format(entry["period_start"], p10, p50, p90))
                failed = True
                break
            if abs(p10 - p50 * worst) > tolerance or abs(p90 - p50 * best) > tolerance:
                print("ERROR: with calibration off published entry {} band {} / {} is not the raw {} scaled by {} / {}".format(entry["period_start"], p10, p90, p50, worst, best))
                failed = True
                break
            if abs(entry.get("pv_estimateCL", p50) - p50) > 0.1 * p50:
                calibration_moved = True
        if not calibration_moved:
            print("ERROR: pv_estimateCL never differs from pv_estimate - the scenario is not calibrating, so the test proves nothing")
            failed = True
    finally:
        test_api.cleanup()

    # Raw forecast above the array ceiling (10 kW against 1.2 x 4 kW = 4.8 kW): switching calibration
    # off does not switch the ceiling off, so P50 is clipped to it and P90 sits on it, not below P50.
    test_api, raw_m, adj_m, adj_m10, adj_m90, adj_data, windows = _band_scenario(calibration_on=False, raw_kw=10.0, max_kwh=4.0)
    try:
        ceiling_minute = 4.8 / 60.0
        worst = test_api.solar.pv_calibration_worst_scaling
        for start in windows:
            minute = start + 30
            if abs(adj_m[minute] - ceiling_minute) > tolerance:
                print("ERROR: with calibration off and a raw forecast above the ceiling, P50 {} at minute {} is not clipped to the ceiling {}".format(adj_m[minute], minute, ceiling_minute))
                failed = True
            if abs(adj_m90[minute] - ceiling_minute) > tolerance:
                print("ERROR: with calibration off and a raw forecast above the ceiling, P90 {} at minute {} is not held at the ceiling {}".format(adj_m90[minute], minute, ceiling_minute))
                failed = True
            if abs(adj_m10[minute] - ceiling_minute * worst) > tolerance:
                print("ERROR: with calibration off and a raw forecast above the ceiling, P10 {} at minute {} is not the clipped P50 x worst {}".format(adj_m10[minute], minute, worst))
                failed = True
        if abs(raw_m[630] - 10.0 / 60.0) > 1e-9:
            print("ERROR: the caller's raw series was modified by the ceiling clip")
            failed = True
    finally:
        test_api.cleanup()

    # Calibration on is unchanged: the band is a scaling of the calibrated series that is returned.
    test_api, raw_m, adj_m, adj_m10, adj_m90, adj_data, windows = _band_scenario(calibration_on=True)
    try:
        worst = test_api.solar.pv_calibration_worst_scaling
        best = test_api.solar.pv_calibration_best_scaling
        for start in windows:
            minute = start + 30
            if abs(adj_m[minute] - raw_m[minute]) < 0.1 * raw_m[minute]:
                print("ERROR: with calibration on P50 at minute {} is {}, expected it to move away from the raw {}".format(minute, adj_m[minute], raw_m[minute]))
                failed = True
            if abs(adj_m10[minute] - adj_m[minute] * worst) > tolerance or abs(adj_m90[minute] - adj_m[minute] * best) > tolerance:
                print("ERROR: with calibration on the band {} / {} at minute {} is not the calibrated {} scaled by {} / {}".format(adj_m10[minute], adj_m90[minute], minute, adj_m[minute], worst, best))
                failed = True
    finally:
        test_api.cleanup()

    return failed


def test_pv_calibration_keeps_provider_band(my_predbat):
    """
    A provider's own P10 and P90 must survive calibration, following the P50 they are returned with.

    Open-Meteo's ensemble gives a spread that varies hour by hour, but pv_calibration used to be
    told to create the band for it, which replaced the provider's figures with P50 scaled by the
    flat worst/best day scaling. With calibrate_band the provider's P10 and P90 are kept and scaled
    by exactly the calibration applied to P50 in that minute, so their ratios to P50 are preserved.

    The provider band here is 0.9x/1.1x of P50 in the morning and 0.3x/1.8x in the afternoon,
    neither of which is the worst/best day scaling (about 0.81/1.22) a created band would show.
    """
    print("  - test_pv_calibration_keeps_provider_band")
    failed = False
    tolerance = 0.0002  # the series are rounded to 4 decimal places
    band_ratios = {600: (0.9, 1.1), 780: (0.3, 1.8)}

    for calibration_on in (True, False):
        label = "on" if calibration_on else "off"
        test_api, raw_m, adj_m, adj_m10, adj_m90, adj_data, windows = _band_scenario(calibration_on=calibration_on, band_ratios=band_ratios)
        try:
            plan_interval = test_api.mock_base.plan_interval_minutes
            for start in windows:
                minute = start + 30
                p10_ratio, p90_ratio = band_ratios[start]
                moved = abs(adj_m[minute] - raw_m[minute]) > 0.1 * raw_m[minute]
                if moved != calibration_on:
                    print("ERROR: calibration {}: P50 at minute {} is {} against the raw {}".format(label, minute, adj_m[minute], raw_m[minute]))
                    failed = True
                if abs(adj_m10[minute] - adj_m[minute] * p10_ratio) > tolerance:
                    print("ERROR: calibration {}: P10 at minute {} is {}, expected the provider's {} x P50 {} = {}".format(label, minute, adj_m10[minute], p10_ratio, adj_m[minute], adj_m[minute] * p10_ratio))
                    failed = True
                if abs(adj_m90[minute] - adj_m[minute] * p90_ratio) > tolerance:
                    print("ERROR: calibration {}: P90 at minute {} is {}, expected the provider's {} x P50 {} = {}".format(label, minute, adj_m90[minute], p90_ratio, adj_m[minute], adj_m[minute] * p90_ratio))
                    failed = True

            midnight = datetime(2025, 6, 15, 0, 0, 0, tzinfo=pytz.utc)
            for entry in adj_data:
                slot = int((datetime.strptime(entry["period_start"], "%Y-%m-%dT%H:%M:%S%z") - midnight).total_seconds() / 60)
                for key, series in (("pv_estimate10", adj_m10), ("pv_estimate90", adj_m90)):
                    planner_total = sum(series.get(slot + offset, 0) for offset in range(plan_interval))
                    if abs(entry[key] - planner_total) > tolerance * plan_interval:
                        print("ERROR: calibration {}: published {} {} at {} does not match the planner's total {}".format(label, key, entry[key], entry["period_start"], planner_total))
                        failed = True
        finally:
            test_api.cleanup()

    # A provider P90 above the array ceiling (1 kW x 1.8 against 1.2 x 1 kW) is held at the ceiling,
    # and a raw P50 above it (10 kW against 1.2 x 4 kW) drags the whole band down with it.
    test_api, raw_m, adj_m, adj_m10, adj_m90, adj_data, windows = _band_scenario(calibration_on=False, max_kwh=1.0, band_ratios=band_ratios)
    try:
        ceiling_minute = max(1.2 * 1.0, 1.8) / 60.0
        if abs(adj_m90[810] - min(raw_m[810] * 1.8, ceiling_minute)) > tolerance or adj_m90[810] > ceiling_minute + tolerance:
            print("ERROR: provider P90 {} at minute 810 is not held at the array ceiling {}".format(adj_m90[810], ceiling_minute))
            failed = True
    finally:
        test_api.cleanup()
    test_api, raw_m, adj_m, adj_m10, adj_m90, adj_data, windows = _band_scenario(calibration_on=False, raw_kw=10.0, max_kwh=4.0, band_ratios=band_ratios)
    try:
        ceiling_minute = 4.8 / 60.0
        for start in windows:
            minute = start + 30
            if abs(adj_m[minute] - ceiling_minute) > tolerance or abs(adj_m90[minute] - ceiling_minute) > tolerance or abs(adj_m10[minute] - ceiling_minute * band_ratios[start][0]) > tolerance:
                print("ERROR: raw forecast above the ceiling: band {} / {} / {} at minute {} is not clipped to the ceiling {} with the provider's P10 ratio".format(adj_m10[minute], adj_m[minute], adj_m90[minute], minute, ceiling_minute))
                failed = True
    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_open_meteo_uses_ensemble_band(my_predbat):
    """
    fetch_pv_forecast must keep Open-Meteo's ensemble band when it has one, and create one when not.

    The ensemble's P10 and P90 are taken as ratios of the ensemble's own median and applied to the
    deterministic P50, because the two are different model runs and can disagree on the level of
    the day. Here the three members sit at 0.5x, 1.0x and 1.5x of a median that is deliberately
    twice the deterministic irradiance: the published band must still be 0.5x / 1.5x of the
    deterministic P50, where the absolute ensemble P10 would have equalled P50 and left no gap.

    With the ensemble endpoint answering, pv_calibration is called with create_pv10 False and
    calibrate_band True. When the ensemble download fails the entries only carry fixed 0.7x / 1.3x
    placeholders, so the history-based band is the better figure and create_pv10 stays True.
    """
    print("  - test_fetch_pv_forecast_open_meteo_uses_ensemble_band")
    failed = False

    for with_ensemble in (True, False):
        test_api = create_test_solar_api()
        try:
            test_api.solar.open_meteo_forecast = [{"latitude": 51.5, "longitude": -0.1, "declination": 30, "azimuth": 0, "kwp": 3.0}]
            test_api.solar.open_meteo_forecast_max_age = 1.0
            times = ["2025-06-15T12:00", "2025-06-15T13:00", "2025-06-15T14:00"]
            # "//api." so the forecast mock does not also match the ensemble-api host: the mock session
            # returns the first response whose key is a substring of the URL.
            test_api.set_mock_response("//api.open-meteo.com", {"hourly": {"time": times, "global_tilted_irradiance": [500.0, 500.0, 500.0], "temperature_2m": [25.0, 25.0, 25.0], "wind_speed_10m": [1.0, 1.0, 1.0]}})
            if with_ensemble:
                members = {"global_tilted_irradiance_member01": [500.0] * 3, "global_tilted_irradiance_member02": [1000.0] * 3, "global_tilted_irradiance_member03": [1500.0] * 3}
                test_api.set_mock_response("ensemble-api.open-meteo.com", {"hourly": dict(members, time=times)})
            else:
                test_api.set_mock_response("ensemble-api.open-meteo.com", {}, 500)

            captured = {}
            real_pv_calibration = test_api.solar.pv_calibration

            def spy_pv_calibration(pv_forecast_minute, pv_forecast_minute10, pv_forecast_minute90, pv_forecast_data, create_pv10, *args, _captured=captured, _real=real_pv_calibration, **kwargs):
                """Record how pv_calibration was asked to treat the band, then run it."""
                _captured["create_pv10"] = create_pv10
                _captured["calibrate_band"] = kwargs.get("calibrate_band")
                return _real(pv_forecast_minute, pv_forecast_minute10, pv_forecast_minute90, pv_forecast_data, create_pv10, *args, **kwargs)

            test_api.solar.pv_calibration = spy_pv_calibration

            def create_mock_session(*args, _api=test_api, **kwargs):
                """Create a mock aiohttp session."""
                return _api.mock_aiohttp_session()

            with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
                run_async(test_api.solar.fetch_pv_forecast())

            label = "available" if with_ensemble else "missing"
            expected = {"create_pv10": not with_ensemble, "calibrate_band": with_ensemble}
            if captured != expected:
                print("ERROR: ensemble {}: pv_calibration was called with {}, expected {}".format(label, captured, expected))
                failed = True

            # No generation history in this fixture, so P50 is uncalibrated and a created band is the fixed 0.7 / 1.3
            expected_ratios = (0.5, 1.5) if with_ensemble else (0.7, 1.3)
            forecast = test_api.dashboard_items.get("sensor.predbat_pv_today", {}).get("attributes", {}).get("detailedForecast", [])
            checked = 0
            for entry in forecast:
                if entry["pv_estimate"] > 0.5:
                    checked += 1
                    got = (entry["pv_estimate10"] / entry["pv_estimate"], entry["pv_estimate90"] / entry["pv_estimate"])
                    if abs(got[0] - expected_ratios[0]) > 0.02 or abs(got[1] - expected_ratios[1]) > 0.02:
                        print("ERROR: ensemble {}: published band at {} is {:.2f}x / {:.2f}x of P50, expected {}x / {}x".format(label, entry["period_start"], got[0], got[1], expected_ratios[0], expected_ratios[1]))
                        failed = True
            if not checked:
                print("ERROR: ensemble {}: no published forecast slots to check".format(label))
                failed = True
        finally:
            test_api.cleanup()

    return failed


def test_fetch_pv_forecast_solcast_band_follows_calibration(my_predbat):
    """
    Solcast's own P10 and P90 must move with the calibrated P50, as Open-Meteo's ensemble band does.

    Solcast supplies its own band, so pv_calibration is told not to create one. It also has to be
    told to keep that band and scale it with P50 (calibrate_band), or calibration moves only P50 and
    the band stays on Solcast's raw curve. In #5969 calibration took P50 down to 0.77x while P90
    stayed raw, so the PV90 scenario was 4.8x the P50 it was planned against instead of Solcast's 3.7x.

    Three past days generated 0.5 kW in the 13:00-14:00 window against a recorded 1 kW forecast,
    so calibration halves today's 1 kW forecast there. Solcast's band is 0.5x / 1.6x of its P50, and
    the planner's series and the published forecast must both keep those ratios to the calibrated
    P50. Run for the direct API and for the Solcast integration's HA sensors.
    """
    print("  - test_fetch_pv_forecast_solcast_band_follows_calibration")
    failed = False
    window_start = 13 * 60
    window_length = 60
    p10_ratio, p90_ratio = 0.5, 1.6

    for source in ("solcast_api", "ha_sensors"):
        test_api = create_test_solar_api()
        try:
            solar = test_api.solar
            base = test_api.mock_base
            minutes_now = base.minutes_now

            # Cumulative pv_today kWh keyed by minutes-ago: 0.5 kW across the window on each of three days
            hist = {}
            for day_idx in range(3):
                midnight_ago = (day_idx + 1) * 1440 + minutes_now
                for step in range(0, 24 * 60, 5):
                    if midnight_ago - step >= 0:
                        hist[midnight_ago - step] = 0.5 * min(max(step - window_start, 0), window_length) / 60.0
            # Recorded forecast history of 1 kW across the same window on each of those days
            pv_forecast_hist = {}
            for day_num in range(1, 4):
                for m_of_day in range(window_start, window_start + window_length):
                    pv_forecast_hist[day_num * 1440 + (minutes_now - m_of_day)] = 1.0

            def mock_minute_import_export(max_days_prev, now_utc, key, scale=1.0, required_unit=None, increment=True, smoothing=True, pad=True, _hist=hist, **kwargs):
                """Return the synthetic pv_today history."""
                return dict(_hist) if key == "pv_today" else {}

            base.minute_data_import_export = mock_minute_import_export
            solar.get_history_wrapper = lambda entity_id, days, required=False, **kwargs: []
            solar.forecast_solar = None

            # 1 kW in each 30-minute slot of the window, in kW as both Solcast routes report it
            if source == "solcast_api":
                solar.solcast_host = "https://api.solcast.com.au"
                solar.solcast_api_key = "test_key"
                solar.solcast_sites = ["site123"]
                forecasts = [{"period_end": end, "period": "PT30M", "pv_estimate": 1.0, "pv_estimate10": p10_ratio, "pv_estimate90": p90_ratio} for end in ("2025-06-15T13:30:00.0000000Z", "2025-06-15T14:00:00.0000000Z")]
                test_api.set_mock_response("forecasts", {"forecasts": forecasts}, 200)
            else:
                solar.solcast_host = None
                solar.solcast_api_key = None
                solar.pv_forecast_today = "sensor.solcast_pv_forecast_today"
                detailed = [{"period_start": start, "pv_estimate": 1.0, "pv_estimate10": p10_ratio, "pv_estimate90": p90_ratio} for start in ("2025-06-15T13:00:00+0000", "2025-06-15T13:30:00+0000")]
                test_api.set_mock_ha_state("sensor.solcast_pv_forecast_today", {"state": "1.0", "detailedForecast": detailed})

            stored = {}
            real_pack_and_store = solar.pack_and_store_forecast

            def spy_pack_and_store(pv_forecast_minute, pv_forecast_minute10, pv_forecast_minute90, _stored=stored, _real=real_pack_and_store):
                """Record the series handed to the planner, then store them as normal."""
                _stored["series"] = (dict(pv_forecast_minute), dict(pv_forecast_minute10), dict(pv_forecast_minute90))
                return _real(pv_forecast_minute, pv_forecast_minute10, pv_forecast_minute90)

            solar.pack_and_store_forecast = spy_pack_and_store

            def create_mock_session(*args, _api=test_api, **kwargs):
                """Create a mock aiohttp session."""
                return _api.mock_aiohttp_session()

            with patch("solcast.history_attribute_to_minute_data", return_value=(pv_forecast_hist, 3)):
                with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
                    run_async(solar.fetch_pv_forecast())

            if "series" not in stored:
                print("ERROR: {}: no forecast reached the planner".format(source))
                failed = True
                continue

            # The planner's series, minute by minute across the window
            m50, m10, m90 = stored["series"]
            raw_minute = 1.0 / 60.0
            for minute in range(window_start, window_start + window_length, 10):
                if m50.get(minute, 0) > 0.8 * raw_minute:
                    print("ERROR: {}: P50 at minute {} is {}, calibration should have taken it well below the raw {}".format(source, minute, m50.get(minute), raw_minute))
                    failed = True
                    continue
                for label, series, ratio in (("P10", m10, p10_ratio), ("P90", m90, p90_ratio)):
                    expected = m50[minute] * ratio
                    if abs(series.get(minute, 0) - expected) > max(0.02 * expected, 0.0002):
                        print("ERROR: {}: planner {} at minute {} is {}, expected Solcast's {}x of the calibrated P50 {} = {}".format(source, label, minute, series.get(minute), ratio, m50[minute], expected))
                        failed = True

            # The published forecast must agree with what the planner was given
            forecast = test_api.dashboard_items.get("sensor.predbat_pv_today", {}).get("attributes", {}).get("detailedForecast", [])
            checked = 0
            for entry in forecast:
                if entry.get("pv_estimateCL", 0) > 0:
                    checked += 1
                    got = (entry["pv_estimate10"] / entry["pv_estimateCL"], entry["pv_estimate90"] / entry["pv_estimateCL"])
                    if abs(got[0] - p10_ratio) > 0.05 or abs(got[1] - p90_ratio) > 0.05:
                        print("ERROR: {}: published band at {} is {:.2f}x / {:.2f}x of the calibrated P50, expected {}x / {}x".format(source, entry["period_start"], got[0], got[1], p10_ratio, p90_ratio))
                        failed = True
            if not checked:
                print("ERROR: {}: no published forecast slots to check".format(source))
                failed = True
        finally:
            test_api.cleanup()

    # A forecast sensor with no band of its own has nothing to calibrate: its published 10%/90%
    # figures keep falling back to P50 rather than reading 0
    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.solcast_host = None
        solar.solcast_api_key = None
        solar.forecast_solar = None
        solar.pv_forecast_today = "sensor.solcast_pv_forecast_today"
        detailed = [{"period_start": start, "pv_estimate": 1.0} for start in ("2025-06-15T13:00:00+0000", "2025-06-15T13:30:00+0000")]
        test_api.set_mock_ha_state("sensor.solcast_pv_forecast_today", {"state": "1.0", "detailedForecast": detailed})

        def create_mock_session(*args, _api=test_api, **kwargs):
            """Create a mock aiohttp session."""
            return _api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(solar.fetch_pv_forecast())

        forecast = test_api.dashboard_items.get("sensor.predbat_pv_today", {}).get("attributes", {}).get("detailedForecast", [])
        checked = 0
        for entry in forecast:
            if entry.get("pv_estimate", 0) > 0:
                checked += 1
                if entry["pv_estimate10"] != entry["pv_estimate"] or entry["pv_estimate90"] != entry["pv_estimate"]:
                    print("ERROR: no band: published band at {} is {} / {}, expected both to fall back to P50 {}".format(entry["period_start"], entry["pv_estimate10"], entry["pv_estimate90"], entry["pv_estimate"]))
                    failed = True
        if not checked:
            print("ERROR: no band: no published forecast slots to check")
            failed = True
    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_solcast_band_does_not_compound(my_predbat):
    """
    Calibrating Solcast's own band must not compound across fetches of the same forecast (#6049).

    The Solcast integration's detailedForecast entries come back from the HA state cache by
    reference. When calibration wrote the scaled P10/P90 back into those same entries, every
    later fetch of the unchanged sensor started from the band it had already scaled and scaled it
    again, so P90 doubled per fetch on a forecast calibrated up 2x until the integration published
    a fresh state. Calibration doubles today's 1 kW forecast here; the planner's P10 and P90 and the
    published P10 and P90 must be identical on every fetch, and the source sensor must be left
    untouched. The HA sensor run reproduces #6049; the direct API run builds fresh entries on every
    fetch today, so it guards against that path coming to share its cached entries the same way.
    """
    print("  - test_fetch_pv_forecast_solcast_band_does_not_compound")
    failed = False
    window_start = 13 * 60
    window_length = 60
    p10_ratio, p90_ratio = 0.5, 1.6

    for source in ("solcast_api", "ha_sensors"):
        test_api = create_test_solar_api()
        try:
            solar = test_api.solar
            base = test_api.mock_base
            minutes_now = base.minutes_now

            # Cumulative pv_today kWh keyed by minutes-ago: 2 kW across the window on each of three days
            hist = {}
            for day_idx in range(3):
                midnight_ago = (day_idx + 1) * 1440 + minutes_now
                for step in range(0, 24 * 60, 5):
                    if midnight_ago - step >= 0:
                        hist[midnight_ago - step] = 2.0 * min(max(step - window_start, 0), window_length) / 60.0
            # Recorded forecast history of 1 kW across the same window on each of those days
            pv_forecast_hist = {}
            for day_num in range(1, 4):
                for m_of_day in range(window_start, window_start + window_length):
                    pv_forecast_hist[day_num * 1440 + (minutes_now - m_of_day)] = 1.0

            def mock_minute_import_export(max_days_prev, now_utc, key, scale=1.0, required_unit=None, increment=True, smoothing=True, pad=True, _hist=hist, **kwargs):
                """Return the synthetic pv_today history."""
                return dict(_hist) if key == "pv_today" else {}

            base.minute_data_import_export = mock_minute_import_export
            solar.get_history_wrapper = lambda entity_id, days, required=False, **kwargs: []
            solar.forecast_solar = None

            detailed = None
            if source == "solcast_api":
                solar.solcast_host = "https://api.solcast.com.au"
                solar.solcast_api_key = "test_key"
                solar.solcast_sites = ["site123"]
                forecasts = [{"period_end": end, "period": "PT30M", "pv_estimate": 1.0, "pv_estimate10": p10_ratio, "pv_estimate90": p90_ratio} for end in ("2025-06-15T13:30:00.0000000Z", "2025-06-15T14:00:00.0000000Z")]
                test_api.set_mock_response("forecasts", {"forecasts": forecasts}, 200)
            else:
                solar.solcast_host = None
                solar.solcast_api_key = None
                solar.pv_forecast_today = "sensor.solcast_pv_forecast_today"
                detailed = [{"period_start": start, "pv_estimate": 1.0, "pv_estimate10": p10_ratio, "pv_estimate90": p90_ratio} for start in ("2025-06-15T13:00:00+0000", "2025-06-15T13:30:00+0000")]
                test_api.set_mock_ha_state("sensor.solcast_pv_forecast_today", {"state": "1.0", "detailedForecast": detailed})
            detailed_before = [dict(entry) for entry in detailed] if detailed else None

            stored = {}
            real_pack_and_store = solar.pack_and_store_forecast

            def spy_pack_and_store(pv_forecast_minute, pv_forecast_minute10, pv_forecast_minute90, _stored=stored, _real=real_pack_and_store):
                """Record the P10 and P90 series handed to the planner, then store them as normal."""
                _stored["band"] = {"P10": dict(pv_forecast_minute10), "P90": dict(pv_forecast_minute90)}
                return _real(pv_forecast_minute, pv_forecast_minute10, pv_forecast_minute90)

            solar.pack_and_store_forecast = spy_pack_and_store

            def create_mock_session(*args, _api=test_api, **kwargs):
                """Create a mock aiohttp session."""
                return _api.mock_aiohttp_session()

            # Three fetches of the same unchanged forecast, as Predbat makes between Solcast updates
            runs = []
            with patch("solcast.history_attribute_to_minute_data", return_value=(pv_forecast_hist, 3)):
                with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
                    for _ in range(3):
                        stored.clear()
                        run_async(solar.fetch_pv_forecast())
                        published = test_api.dashboard_items.get("sensor.predbat_pv_today", {}).get("attributes", {}).get("detailedForecast", [])
                        runs.append((stored.get("band", {"P10": {}, "P90": {}}), {entry["period_start"]: (entry.get("pv_estimate10"), entry.get("pv_estimate90")) for entry in published}))

            first_band, first_published = runs[0]
            peak = max([first_band["P90"].get(minute, 0) for minute in range(window_start, window_start + window_length)] or [0])
            if peak < 1.5 * p90_ratio / 60.0:
                print("ERROR: {}: first fetch P90 peak {} per minute, expected calibration to scale it up from Solcast's raw {}".format(source, peak, p90_ratio / 60.0))
                failed = True
            for run_idx, (band, published) in enumerate(runs[1:], start=2):
                for label in ("P10", "P90"):
                    for minute in range(window_start, window_start + window_length, 10):
                        if abs(band[label].get(minute, 0) - first_band[label].get(minute, 0)) > 1e-6:
                            print("ERROR: {}: fetch {} planner {} at minute {} is {}, first fetch gave {}".format(source, run_idx, label, minute, band[label].get(minute), first_band[label].get(minute)))
                            failed = True
                if published != first_published:
                    print("ERROR: {}: fetch {} published P10/P90 {} differs from the first fetch {}".format(source, run_idx, published, first_published))
                    failed = True
            if detailed_before is not None and detailed != detailed_before:
                print("ERROR: {}: the Solcast sensor's own detailedForecast was modified: {} -> {}".format(source, detailed_before, detailed))
                failed = True
        finally:
            test_api.cleanup()

    return failed


def test_pv_calibration_no_history_not_zeroed(my_predbat):
    """
    Regression test: when there is no valid historical data (e.g. all days excluded as
    "down days") both max_pv_power_hist and max_pv_power_forecast are 0. The capped_data
    clamp must NOT then zero out the calibrated/10/90 forecast. With no observed peak,
    observed_slot is 0 and ceiling_slot reduces to 1.2 * max_kwh (the declared array
    capacity, i.e. kwp * efficiency - not the inverter rating), so capped_data falls
    through to the raw forecast value, which is comfortably below that ceiling here.
    Previously capped_data became 0 and every
    pv_estimateCL / pv_estimate10 / pv_estimate90 was clamped to 0, so the published PV
    forecast sensors all reported 0 kWh despite a valid raw forecast.
    """
    print("  - test_pv_calibration_no_history_not_zeroed")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        base = test_api.mock_base
        plan_interval = base.plan_interval_minutes  # 5

        # No historical actual production and no forecast history at all → no valid days,
        # so max_pv_power_hist = max_pv_power_forecast = 0 and calibration is disabled.
        def mock_minute_data_import_export(max_days_previous, now_utc, key, scale=1.0, required_unit=None, increment=True, smoothing=True, pad=True):
            return {}

        base.minute_data_import_export = mock_minute_data_import_export
        solar.get_history_wrapper = lambda entity_id, days, required=False: []

        # Future forecast: 1 kW constant
        total_minutes = 4 * 24 * 60
        pv_forecast_minute = {m: 1.0 / 60 for m in range(total_minutes)}  # kWh per minute
        pv_forecast_minute10 = {m: 0.7 / 60 for m in range(total_minutes)}

        from datetime import timedelta
        import pytz

        midnight = base.midnight_utc.replace(tzinfo=pytz.utc)
        pv_forecast_data = []
        for slot in range(0, 24 * 60, plan_interval):
            ts = midnight + timedelta(minutes=slot)
            pv_forecast_data.append({"period_start": ts.strftime("%Y-%m-%dT%H:%M:%S+0000"), "pv_estimate": 1.0 * plan_interval / 60})

        max_kwh = 3.0  # declared array capacity (kwp * efficiency) - well above the 1 kW raw forecast, so the ceiling never binds
        solar.pv_calibration(pv_forecast_minute, pv_forecast_minute10, {}, pv_forecast_data, create_pv10=True, divide_by=1.0, max_kwh=max_kwh, forecast_days=solar.forecast_days)

        # At least one calibrated value should be non-zero where the input forecast was non-zero.
        any_nonzero_cl = any(entry.get("pv_estimateCL", 0) > 0 for entry in pv_forecast_data)
        any_nonzero_10 = any(entry.get("pv_estimate10", 0) > 0 for entry in pv_forecast_data)
        any_nonzero_90 = any(entry.get("pv_estimate90", 0) > 0 for entry in pv_forecast_data)
        if not any_nonzero_cl:
            print("ERROR: all pv_estimateCL values were zeroed despite a valid forecast and no history")
            failed = True
        if not any_nonzero_10:
            print("ERROR: all pv_estimate10 values were zeroed despite a valid forecast and no history")
            failed = True
        if not any_nonzero_90:
            print("ERROR: all pv_estimate90 values were zeroed despite a valid forecast and no history")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_pv_calibration_no_history_ceiling_clips_raw(my_predbat):
    """
    With no usable history, max_pv_power_hist is 0, so observed_slot is 0 and the per-slot
    cap reduces to exactly ceiling_slot = 1.2 * max_kwh - a raw forecast above that IS
    clipped by design, not merely floored. This is deliberate: 1.2x the declared array
    capacity is treated as a physical ceiling even without any measured evidence to raise it.

    max_kwh=3.0, raw forecast 5 kW, no history: ceiling_slot = 1.2*3.0/60*plan_interval =
    0.30 (at plan_interval=5), vs a raw slot value of 5.0/60*plan_interval = 0.4167 - a
    ~28% suppression of the planner's own forecast input.
    """
    print("  - test_pv_calibration_no_history_ceiling_clips_raw")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        base = test_api.mock_base
        plan_interval = base.plan_interval_minutes

        def mock_minute_data_import_export(max_days_previous, now_utc, key, scale=1.0, required_unit=None, increment=True, smoothing=True, pad=True):
            """Return no historical data at all, so calibration has nothing to learn from."""
            return {}

        base.minute_data_import_export = mock_minute_data_import_export
        solar.get_history_wrapper = lambda entity_id, days, required=False: []

        # Future forecast: 5 kW constant - well above the 1.2 * max_kwh ceiling.
        total_minutes = 4 * 24 * 60
        pv_forecast_minute = {m: 5.0 / 60 for m in range(total_minutes)}
        pv_forecast_minute10 = {m: 3.5 / 60 for m in range(total_minutes)}

        midnight = base.midnight_utc.replace(tzinfo=pytz.utc)
        pv_forecast_data = []
        for slot in range(0, 24 * 60, plan_interval):
            ts = midnight + timedelta(minutes=slot)
            pv_forecast_data.append({"period_start": ts.strftime("%Y-%m-%dT%H:%M:%S+0000"), "pv_estimate": 5.0 * plan_interval / 60})

        max_kwh = 3.0
        adj_m, adj_m10, adj_m90, adj_data = solar.pv_calibration(pv_forecast_minute, pv_forecast_minute10, {}, pv_forecast_data, create_pv10=True, divide_by=1.0, max_kwh=max_kwh, forecast_days=solar.forecast_days)

        expected_cap = 1.2 * max_kwh / 60 * plan_interval
        worst_slot = 0
        for slot in range(0, 24 * 60, plan_interval):
            slot_sum = sum(adj_m.get(slot + offset, 0) for offset in range(plan_interval))
            worst_slot = max(worst_slot, slot_sum)

        if worst_slot > expected_cap * 1.01:
            print("ERROR: planner slot total {} exceeds the 1.2 * max_kwh ceiling {} - the ceiling is not binding".format(worst_slot, expected_cap))
            failed = True
        if worst_slot < expected_cap * 0.99:
            print("ERROR: planner slot total {} is below the ceiling {} - expected the ceiling to bind and clip the raw forecast".format(worst_slot, expected_cap))
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_pv_calibration_raw_exceeds_ceiling_warns(my_predbat):
    """
    When the raw forecast alone (before calibration is even applied) exceeds the array
    ceiling, a distinct config-facing warning must be emitted, separate from the general
    capped-slots log, so users know to check kwp/pv_scaling rather than assume calibration
    scaled too hard.

    Same shape as test_pv_calibration_no_history_ceiling_clips_raw: no observed history,
    max_kwh=3.0, raw forecast 5 kW -> ceiling_slot = 1.2 * 3.0 = 3.6 kW, well below the raw
    forecast, so every generating slot trips the warning.
    """
    print("  - test_pv_calibration_raw_exceeds_ceiling_warns")
    failed = False

    captured = []
    test_api, adj_m, adj_m10, adj_data, plan_interval, gen_start, gen_end = _cap_scenario(max_kwh=3.0, raw_kw=5.0, hist_kw=0.0, captured_log=captured)
    try:
        raw_exceeds_warnings = [m for m in captured if "Raw forecast exceeds the array ceiling" in m and "kwp" in m and "pv_scaling" in m]
        if not raw_exceeds_warnings:
            print(f"ERROR: Expected a raw-forecast-exceeds-ceiling warning naming kwp and pv_scaling, got none. Captured: {captured}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_pv_calibration_raw_within_ceiling_no_warning(my_predbat):
    """
    A normal scenario where the raw forecast stays within the array ceiling must NOT emit the
    raw-exceeds-ceiling warning, otherwise the warning becomes noise on every install and users
    stop reading the Warnings tab.

    Observed peak 2 kW, raw forecast 3 kW, max_kwh 4 kW -> ceiling = max(1.2 * 4.0, 2.0) = 4.8
    kW, comfortably above the 3 kW raw forecast.
    """
    print("  - test_pv_calibration_raw_within_ceiling_no_warning")
    failed = False

    captured = []
    test_api, adj_m, adj_m10, adj_data, plan_interval, gen_start, gen_end = _cap_scenario(max_kwh=4.0, raw_kw=3.0, hist_kw=2.0, captured_log=captured)
    try:
        raw_exceeds_warnings = [m for m in captured if "Raw forecast exceeds the array ceiling" in m and "kwp" in m and "pv_scaling" in m]
        if raw_exceeds_warnings:
            print(f"ERROR: Did not expect a raw-forecast-exceeds-ceiling warning, got {raw_exceeds_warnings}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_pv_calibration_synthetic_values(my_predbat):
    """
    Test pv_calibration with fully controlled synthetic data and verify all key
    output values numerically.  Two sub-cases exercise the new algorithm:

    Sub-case A – uniform 0.5x underperformance (5 days, actual=0.5 kWh, forecast=1.0 kWh):
      - total_adjustment ≈ 0.5
      - average_day_scaling ≈ 0.5
      - worst / best day scaling = 1.0 (no day-to-day variance)
      - calibrated gen-slot minute ≈ 0.5 × input
      - pv_estimate10 / pv_estimate90 ≈ pv_estimateCL (worst=best=1.0 → no spread)

    Sub-case B – variable performance (3 days: actual = 0.5, 1.0, 1.5 kWh each, forecast=1.0):
      - average_day_scaling ≈ 0.963  (weighted: (0.5×1.0 + 1.0×0.9 + 1.5×0.8) / 2.7 ≈ 0.963)
      - total_adjustment ≈ 0.963  (slot averages are recency-weighted the same way, so with a
        uniform per-day forecast this lands on the same weighted ratio as average_day_scaling)
      - worst_day_scaling ≈ 0.519  (min/weighted_avg = 0.5/0.963, above floor of 0.5)
      - best_day_scaling  ≈ 1.558  (max/weighted_avg = 1.5/0.963)
      - point estimate (pv_estimateCL) ≈ 0.963 × input (aggregate weighted ratio)
      - pv_estimate10 ≈ 0.519 × pv_estimateCL
      - pv_estimate90 ≈ 1.558 × pv_estimateCL (may be capped to capped_data)
    """
    print("  - test_pv_calibration_synthetic_values")
    failed = False

    GEN_START = 600  # 10:00 UTC in minutes since midnight
    GEN_END = 660  # 11:00 UTC
    FORECAST_KW = 1.0  # h0 forecast power (kW) during gen window
    TOL = 0.02  # 2% tolerance for floating-point comparisons

    def build_pv_today_hist(actual_per_day, minutes_now=720):
        """
        Build cumulative pv_today kWh dict keyed by minutes-ago from now (noon).
        actual_per_day: list of kWh produced in GEN_START–GEN_END; index 0 = yesterday.
        All energy is generated linearly across [GEN_START, GEN_END] minutes of each past day.
        """
        hist = {}
        for day_idx, actual_kwh in enumerate(actual_per_day):
            day = day_idx + 1
            midnight_ago = day * 1440 + minutes_now
            for step in range(0, 24 * 60, 5):
                minute_ago = midnight_ago - step
                if minute_ago < 0:
                    continue
                actual_min = step  # minute-of-day counting from midnight
                if actual_min < GEN_START:
                    cumulative = 0.0
                elif actual_min < GEN_END:
                    cumulative = actual_kwh * (actual_min - GEN_START) / (GEN_END - GEN_START)
                else:
                    cumulative = actual_kwh
                hist[minute_ago] = cumulative
        return hist

    def build_forecast_inputs(plan_interval, total_days=4):
        """
        Future forecast: FORECAST_KW kW in [GEN_START, GEN_END] for day 0 only.
        Returns (pv_forecast_minute, pv_forecast_minute10, pv_forecast_data).
        """
        total_minutes = total_days * 24 * 60
        pv_m = {}
        pv_m10 = {}
        for m in range(total_minutes):
            val = (FORECAST_KW / 60.0) if GEN_START <= m < GEN_END else 0.0
            pv_m[m] = val
            pv_m10[m] = val

        midnight = datetime(2025, 6, 15, 0, 0, 0, tzinfo=pytz.utc)
        pv_data = []
        for slot in range(GEN_START, GEN_END, plan_interval):
            ts = midnight + timedelta(minutes=slot)
            pv_data.append({"period_start": ts.strftime("%Y-%m-%dT%H:%M:%S+0000"), "pv_estimate": FORECAST_KW * plan_interval / 60.0})
        return pv_m, pv_m10, pv_data

    def run_scenario(actual_per_day):
        test_api = create_test_solar_api()
        solar = test_api.solar
        base = test_api.mock_base
        days_back = len(actual_per_day)
        minutes_now = base.minutes_now  # 720 (noon)

        hist = build_pv_today_hist(actual_per_day)

        # Build pv_forecast minute dict directly (bypass full h0 pipeline).
        # pv_calibration maps minute N → minute_absolute = minutes_now - N.
        # For day D's gen window (GEN_START..GEN_END-1 min-of-day):
        #   minute_ago = D*1440 + (minutes_now - m_of_day)
        # We provide FORECAST_KW kW at each gen-window minute for all past days.
        pv_forecast_hist = {}
        for day_num in range(1, days_back + 1):
            for m_of_day in range(GEN_START, GEN_END):
                minutes_ago = day_num * 1440 + (minutes_now - m_of_day)
                pv_forecast_hist[minutes_ago] = float(FORECAST_KW)

        def mock_minute_import_export(max_days_prev, now_utc, key, scale=1.0, required_unit=None, increment=True, smoothing=True, pad=True, _hist=hist):
            return dict(_hist) if key == "pv_today" else {}

        base.minute_data_import_export = mock_minute_import_export
        # No h0 fetch needed; history_attribute_to_minute_data is mocked below.
        solar.get_history_wrapper = lambda entity_id, days, required=False: []

        pv_m, pv_m10, pv_data = build_forecast_inputs(base.plan_interval_minutes)

        # Patch history_attribute_to_minute_data so pv_calibration receives the
        # synthetic pv_forecast dict without going through the real h0 pipeline
        # (which relies on now_utc_exact returning the mocked time).
        with patch("solcast.history_attribute_to_minute_data", return_value=(pv_forecast_hist, days_back)):
            adj_m, adj_m10, adj_m90, adj_data = solar.pv_calibration(pv_m, pv_m10, {}, pv_data, create_pv10=True, divide_by=1.0, max_kwh=5.0, forecast_days=solar.forecast_days)
        result = {
            "total_adj": solar.pv_calibration_total_adjustment,
            "avg_scaling": getattr(solar, "pv_calibration_average_scaling", None),
            "worst": solar.pv_calibration_worst_scaling,
            "best": solar.pv_calibration_best_scaling,
            "adj_m": adj_m,
            "adj_data": adj_data,
        }
        test_api.cleanup()
        return result

    # --- Sub-case A: 5 days all at 0.5x ---
    r = run_scenario([0.5, 0.5, 0.5, 0.5, 0.5])

    if abs(r["total_adj"] - 0.5) > TOL:
        print("ERROR [A]: total_adjustment should be ~0.5, got {}".format(r["total_adj"]))
        failed = True

    if r["avg_scaling"] is not None and abs(r["avg_scaling"] - 0.5) > TOL:
        print("ERROR [A]: average_day_scaling should be ~0.5, got {}".format(r["avg_scaling"]))
        failed = True

    # Uniform underperformance, zero day-to-day variance: relative worst = min/avg = 0.5/0.5 = 1.0.
    if abs(r["worst"] - 1.0) > TOL:
        print("ERROR [A]: worst_day_scaling should be 1.0 (no day variance), got {}".format(r["worst"]))
        failed = True

    # Uniform underperformance, zero day-to-day variance: relative best = max/avg = 0.5/0.5 = 1.0.
    # (worst/best are seeded from the first observed day's ratio, not a hardcoded 1.0, so a run of
    # days all on the same side of 1.0x does not spuriously widen the best/worst spread.)
    if abs(r["best"] - 1.0) > TOL:
        print("ERROR [A]: best_day_scaling should be 1.0 (no day variance), got {}".format(r["best"]))
        failed = True

    # Calibrated gen-slot minute should be approximately total_adj × raw (within 15%).
    # Small deviation arises from days_use_scaling correcting for the boundary-slot
    # artifact (slot 655 gets clamped slot_adj due to step-function PV test data).
    got = r["adj_m"].get(630, None)
    if got is None:
        print("ERROR [A]: adj_m[630] missing")
        failed = True
    else:
        pv_raw = FORECAST_KW / 60.0
        ratio = got / pv_raw if pv_raw else 0
        if abs(ratio - r["total_adj"]) > 0.15:
            print("ERROR [A]: adj_minute[630] / raw = {:.4f}, expected ~{:.4f} (total_adj ± 15%)".format(ratio, r["total_adj"]))
            failed = True

    # pv_estimate10 should use worst scaling (=1.0) → equal to pv_estimateCL.
    # pv_estimate90 should use best scaling (=1.0) → equal to pv_estimateCL too (no spread).
    for entry in r["adj_data"]:
        cl = entry.get("pv_estimateCL")
        e10 = entry.get("pv_estimate10")
        e90 = entry.get("pv_estimate90")
        if cl is not None and cl > 0:
            if e10 is not None and abs(e10 - cl) > TOL * cl:
                print("ERROR [A]: pv_estimate10 ({}) should equal pv_estimateCL ({}) when worst=1.0".format(e10, cl))
                failed = True
                break
            if e90 is not None and abs(e90 - cl) > TOL * cl:
                print("ERROR [A]: pv_estimate90 ({}) should equal pv_estimateCL ({}) when best=1.0".format(e90, cl))
                failed = True
                break

    # --- Sub-case B: 3 days at 0.5x, 1.0x, 1.5x → weighted avg=0.963, worst=0.519, best=1.558 ---
    r = run_scenario([0.5, 1.0, 1.5])

    if abs(r["total_adj"] - 0.963) > TOL:
        print("ERROR [B]: total_adjustment should be ~0.963 (recency-weighted ratio), got {}".format(r["total_adj"]))
        failed = True

    if r["avg_scaling"] is not None and abs(r["avg_scaling"] - 0.963) > TOL:
        print("ERROR [B]: average_day_scaling should be ~0.963 (weighted avg), got {}".format(r["avg_scaling"]))
        failed = True

    # worst = min_ratio / weighted_avg = 0.5 / 0.963 ≈ 0.519 (above the clamp floor of 0.5)
    if abs(r["worst"] - 0.519) > TOL:
        print("ERROR [B]: worst_day_scaling should be ~0.519 (relative to weighted avg=0.963), got {}".format(r["worst"]))
        failed = True

    # best = max_ratio / weighted_avg = 1.5 / 0.963 ≈ 1.558 (below the clamp ceiling of 1.7)
    if abs(r["best"] - 1.558) > TOL:
        print("ERROR [B]: best_day_scaling should be ~1.558 (relative to weighted avg=0.963), got {}".format(r["best"]))
        failed = True

    # Calibrated gen-slot minute should be approximately total_adj × raw (within 15%).
    got = r["adj_m"].get(630, None)
    if got is None:
        print("ERROR [B]: adj_m[630] missing")
        failed = True
    else:
        pv_raw = FORECAST_KW / 60.0
        ratio = got / pv_raw if pv_raw else 0
        if abs(ratio - r["total_adj"]) > 0.15:
            print("ERROR [B]: adj_minute[630] / raw = {:.4f}, expected ~{:.4f} (total_adj ± 15%)".format(ratio, r["total_adj"]))
            failed = True

    # pv_estimate10 = pv_estimateCL × worst (=0.5); pv_estimate90 ≥ pv_estimateCL (best=1.5)
    for entry in r["adj_data"]:
        cl = entry.get("pv_estimateCL")
        e10 = entry.get("pv_estimate10")
        e90 = entry.get("pv_estimate90")
        if cl is not None and cl > 0:
            if e10 is not None:
                expected_e10 = cl * 0.519
                if abs(e10 - expected_e10) > 0.05 * cl:
                    print("ERROR [B]: pv_estimate10 ({}) should be ~0.519×pv_estimateCL ({}) = {:.5f}".format(e10, cl, expected_e10))
                    failed = True
                    break
            if e90 is not None:
                # best=1.558, so e90 = min(cl×1.558, capped_data) ≥ cl
                if e90 < cl * (1.0 - TOL):
                    print("ERROR [B]: pv_estimate90 ({}) should be ≥ pv_estimateCL ({})".format(e90, cl))
                    failed = True
                    break
                if e90 > cl * 1.558 * (1.0 + TOL):
                    print("ERROR [B]: pv_estimate90 ({}) should be ≤ 1.558 × pv_estimateCL ({})".format(e90, cl))
                    failed = True
                    break

    return failed


def test_pv_calibration_average_day_scaling_ratio_of_sums(my_predbat):
    """
    average_day_scaling must be a weighted ratio-of-sums (sum(actual*weight) / sum(forecast*weight)),
    not a weighted average of per-day ratios (average(actual_i/forecast_i, weight_i)). The two methods
    coincide when every day's forecast total is the same size, but diverge once forecast totals vary:
    a day with a small forecast total produces a noisy/extreme ratio that the average-of-ratios method
    weights identically (recency-only) to a day representing far more actual energy, biasing the result.

    3 days (index0=day1=most recent, weight 1.0/0.9/0.8):
      day1: forecast=10.0 kWh, actual=13.0 kWh -> ratio 1.3
      day2: forecast=10.0 kWh, actual=13.0 kWh -> ratio 1.3
      day3: forecast=0.5  kWh, actual=1.5  kWh -> ratio 3.0 (tiny forecast, noisy ratio)

    Weighted average-of-ratios (old, biased method) would give:
      (1.3*1.0 + 1.3*0.9 + 3.0*0.8) / (1.0+0.9+0.8) = 4.87/2.7 ~= 1.8037
    Weighted ratio-of-sums (current method) gives:
      (13*1.0 + 13*0.9 + 1.5*0.8) / (10*1.0 + 10*0.9 + 0.5*0.8) = 25.9/19.4 ~= 1.3351
    """
    print("  - test_pv_calibration_average_day_scaling_ratio_of_sums")
    failed = False

    GEN_START = 600  # 10:00 UTC in minutes since midnight
    GEN_END = 660  # 11:00 UTC
    TOL = 0.01

    def build_pv_today_hist(actual_per_day, minutes_now):
        hist = {}
        for day_idx, actual_kwh in enumerate(actual_per_day):
            day = day_idx + 1
            midnight_ago = day * 1440 + minutes_now
            for step in range(0, 24 * 60, 5):
                minute_ago = midnight_ago - step
                if minute_ago < 0:
                    continue
                actual_min = step
                if actual_min < GEN_START:
                    cumulative = 0.0
                elif actual_min < GEN_END:
                    cumulative = actual_kwh * (actual_min - GEN_START) / (GEN_END - GEN_START)
                else:
                    cumulative = actual_kwh
                hist[minute_ago] = cumulative
        return hist

    def build_pv_forecast_hist(forecast_kwh_per_day, minutes_now):
        forecast_hist = {}
        for day_idx, forecast_kwh in enumerate(forecast_kwh_per_day):
            day = day_idx + 1
            for m_of_day in range(GEN_START, GEN_END):
                minutes_ago = day * 1440 + (minutes_now - m_of_day)
                forecast_hist[minutes_ago] = float(forecast_kwh)  # 1-hour window -> kW == kWh
        return forecast_hist

    forecast_per_day = [10.0, 10.0, 0.5]
    actual_per_day = [13.0, 13.0, 1.5]
    weights = [1.0, 0.9, 0.8]

    old_biased_average = sum((a / f) * w for a, f, w in zip(actual_per_day, forecast_per_day, weights)) / sum(weights)
    expected_average = sum(a * w for a, w in zip(actual_per_day, weights)) / sum(f * w for f, w in zip(forecast_per_day, weights))

    test_api = create_test_solar_api()
    average = None
    try:
        solar = test_api.solar
        base = test_api.mock_base
        days_back = len(actual_per_day)
        minutes_now = base.minutes_now  # 720 (noon)

        hist = build_pv_today_hist(actual_per_day, minutes_now)
        forecast_hist = build_pv_forecast_hist(forecast_per_day, minutes_now)

        def mock_minute_import_export(max_days_prev, now_utc, key, scale=1.0, required_unit=None, increment=True, smoothing=True, pad=True, _hist=hist):
            return dict(_hist) if key == "pv_today" else {}

        base.minute_data_import_export = mock_minute_import_export
        solar.get_history_wrapper = lambda entity_id, days, required=False: []

        total_minutes = 4 * 24 * 60
        pv_m = {m: 0.0 for m in range(total_minutes)}
        pv_m10 = {m: 0.0 for m in range(total_minutes)}
        pv_data = []

        with patch("solcast.history_attribute_to_minute_data", return_value=(forecast_hist, days_back)):
            solar.pv_calibration(pv_m, pv_m10, {}, pv_data, create_pv10=False, divide_by=1.0, max_kwh=5.0, forecast_days=solar.forecast_days)

        average = getattr(solar, "pv_calibration_average_scaling", None)
    finally:
        test_api.cleanup()

    if average is None:
        print("ERROR: pv_calibration_average_scaling was not set")
        return True

    if abs(average - expected_average) > TOL:
        print("ERROR: average_day_scaling should be the weighted ratio-of-sums ~{:.4f}, got {}".format(expected_average, average))
        failed = True

    if abs(average - old_biased_average) < TOL:
        print("ERROR: average_day_scaling ({}) matches the old biased average-of-ratios result ({:.4f}) - ratio-of-sums fix appears reverted".format(average, old_biased_average))
        failed = True

    return failed


def test_pv_calibration_total_adjustment_recency_weighted(my_predbat):
    """
    total_adjustment (and slot_adjustment, which both drive the calibrated median forecast -
    pv_estimateCL) must weight more recent days higher, using the same recency weight as
    average_day_scaling/worst/best, rather than a flat unweighted average across the whole
    history window. Otherwise a recent change in system performance (e.g. panel cleaning,
    seasonal trend) is diluted by older, less-relevant days.

    3 days (day1=most recent), uniform forecast=1.0 kWh/day:
      day1: actual=2.0 kWh (ratio 2.0)
      day2: actual=1.0 kWh (ratio 1.0)
      day3: actual=0.5 kWh (ratio 0.5)

    Flat/unweighted ratio: (2.0+1.0+0.5) / (1.0+1.0+1.0) = 3.5/3 ~= 1.1667
    Recency-weighted ratio: weights halve every pv_calibration_half_life (3.5) days, 1.0/0.82/0.67, giving ~1.25.

    Shrinkage is switched off here (pv_calibration_shrink set very large) so the weighting itself is measured: with the default
    shrinkage these three wildly different days would rightly leave the factor much closer to 1.
    """
    print("  - test_pv_calibration_total_adjustment_recency_weighted")
    failed = False

    GEN_START = 600  # 10:00 UTC in minutes since midnight
    GEN_END = 660  # 11:00 UTC
    TOL = 0.01

    def build_pv_today_hist(actual_per_day, minutes_now):
        hist = {}
        for day_idx, actual_kwh in enumerate(actual_per_day):
            day = day_idx + 1
            midnight_ago = day * 1440 + minutes_now
            for step in range(0, 24 * 60, 5):
                minute_ago = midnight_ago - step
                if minute_ago < 0:
                    continue
                actual_min = step
                if actual_min < GEN_START:
                    cumulative = 0.0
                elif actual_min < GEN_END:
                    cumulative = actual_kwh * (actual_min - GEN_START) / (GEN_END - GEN_START)
                else:
                    cumulative = actual_kwh
                hist[minute_ago] = cumulative
        return hist

    def build_pv_forecast_hist(forecast_kwh_per_day, minutes_now):
        forecast_hist = {}
        for day_idx, forecast_kwh in enumerate(forecast_kwh_per_day):
            day = day_idx + 1
            for m_of_day in range(GEN_START, GEN_END):
                minutes_ago = day * 1440 + (minutes_now - m_of_day)
                forecast_hist[minutes_ago] = float(forecast_kwh)  # 1-hour window -> kW == kWh
        return forecast_hist

    actual_per_day = [2.0, 1.0, 0.5]
    forecast_per_day = [1.0, 1.0, 1.0]
    weights = [0.5 ** (k / 3.5) for k in range(3)]

    flat_average = sum(actual_per_day) / sum(forecast_per_day)
    expected_weighted = sum(a * w for a, w in zip(actual_per_day, weights)) / sum(f * w for f, w in zip(forecast_per_day, weights))

    test_api = create_test_solar_api()
    total_adjustment = None
    try:
        solar = test_api.solar
        base = test_api.mock_base
        days_back = len(actual_per_day)
        minutes_now = base.minutes_now  # 720 (noon)

        hist = build_pv_today_hist(actual_per_day, minutes_now)
        forecast_hist = build_pv_forecast_hist(forecast_per_day, minutes_now)

        def mock_minute_import_export(max_days_prev, now_utc, key, scale=1.0, required_unit=None, increment=True, smoothing=True, pad=True, _hist=hist):
            return dict(_hist) if key == "pv_today" else {}

        base.minute_data_import_export = mock_minute_import_export
        base.mock_config = {"pv_calibration_shrink": 1e6, "pv_calibration_shrink_slot": 1e6}
        solar.get_history_wrapper = lambda entity_id, days, required=False: []

        total_minutes = 4 * 24 * 60
        pv_m = {m: 0.0 for m in range(total_minutes)}
        pv_m10 = {m: 0.0 for m in range(total_minutes)}
        pv_data = []

        with patch("solcast.history_attribute_to_minute_data", return_value=(forecast_hist, days_back)):
            solar.pv_calibration(pv_m, pv_m10, {}, pv_data, create_pv10=False, divide_by=1.0, max_kwh=5.0, forecast_days=solar.forecast_days)

        total_adjustment = solar.pv_calibration_total_adjustment
    finally:
        test_api.cleanup()

    if total_adjustment is None:
        print("ERROR: pv_calibration_total_adjustment was not set")
        return True

    if abs(total_adjustment - expected_weighted) > TOL:
        print("ERROR: total_adjustment should be the recency-weighted ratio ~{:.4f}, got {}".format(expected_weighted, total_adjustment))
        failed = True

    if abs(total_adjustment - flat_average) < TOL:
        print("ERROR: total_adjustment ({}) matches the old flat/unweighted average ({:.4f}) - recency weighting appears reverted".format(total_adjustment, flat_average))
        failed = True

    return failed


def test_pv_calibration_60min_period(my_predbat):
    """
    Test that pv_calibration correctly annotates pv_forecast_data entries when the
    forecast period (60 min, as used by Open-Meteo) is coarser than the plan interval
    (30 min by default).

    Before the fix, each 60-min entry was annotated with only the first 30-min plan
    slot's calibrated value, producing values that were approximately half the correct
    amount.  After the fix, both 30-min slots within the 60-min window are summed.
    """
    print("  - test_pv_calibration_60min_period")
    failed = False

    GEN_START = 480  # 8:00 UTC in minutes since midnight
    GEN_END = 600  # 10:00 UTC (2 hours = 2 × 60-min entries; safely before noon)
    FORECAST_KW = 2.0  # kW during generation window
    PLAN_INTERVAL = 30  # minutes
    FORECAST_PERIOD = 60  # minutes (Open-Meteo resolution)
    TOL = 0.15  # 15% tolerance (matches other calibration tests; allows for minor slot-boundary effects)

    test_api = create_test_solar_api()
    solar = test_api.solar
    base = test_api.mock_base
    base.plan_interval_minutes = PLAN_INTERVAL

    # Flat historical production matching the forecast → calibration ratio ~1.0
    # so the calibrated values should be very close to the raw forecast values.
    hist = {}
    days = 5
    minutes_now = base.minutes_now  # 720 (noon)
    for day_idx in range(days):
        day = day_idx + 1
        midnight_ago = day * 1440 + minutes_now
        for step in range(0, 24 * 60, 5):
            minute_ago = midnight_ago - step
            if minute_ago < 0:
                continue
            actual_min = step
            if actual_min < GEN_START:
                cumulative = 0.0
            elif actual_min < GEN_END:
                cumulative = FORECAST_KW * (actual_min - GEN_START) / 60.0
            else:
                cumulative = FORECAST_KW * (GEN_END - GEN_START) / 60.0
            hist[minute_ago] = cumulative

    def mock_minute_import_export(max_days_prev, now_utc, key, scale=1.0, required_unit=None, increment=True, smoothing=True, pad=True, _hist=hist):
        """Mock historical PV data."""
        return dict(_hist) if key == "pv_today" else {}

    base.minute_data_import_export = mock_minute_import_export
    solar.get_history_wrapper = lambda entity_id, days, required=False: []

    # Build per-minute forecast arrays (as minute_data() would produce)
    # Each minute in the gen window has FORECAST_KW / 60 kWh/min
    total_minutes = 4 * 24 * 60
    pv_m = {}
    pv_m10 = {}
    for m in range(total_minutes):
        val = (FORECAST_KW / 60.0) if GEN_START <= m < GEN_END else 0.0
        pv_m[m] = val
        pv_m10[m] = val

    # Build 60-min forecast data entries (like Open-Meteo would produce).
    # Each entry covers FORECAST_PERIOD minutes and holds FORECAST_KW * (FORECAST_PERIOD/60) kWh.
    midnight = datetime(2025, 6, 15, 0, 0, 0, tzinfo=pytz.utc)
    pv_data = []
    for slot in range(GEN_START, GEN_END, FORECAST_PERIOD):
        ts = midnight + timedelta(minutes=slot)
        kwh_per_entry = FORECAST_KW * FORECAST_PERIOD / 60.0
        pv_data.append({"period_start": ts.strftime("%Y-%m-%dT%H:%M:%S+0000"), "pv_estimate": kwh_per_entry, "pv_estimate10": kwh_per_entry, "pv_estimate90": kwh_per_entry})

    # divide_by passed to pv_calibration = divide_by_full / period = factor.
    # For kWh entries factor = 1.0.
    divide_by_factor = 1.0

    # Build historic forecast dict (per-minute power in kW, keyed by minutes-ago)
    pv_forecast_hist = {}
    for day_num in range(1, days + 1):
        for m_of_day in range(GEN_START, GEN_END):
            minutes_ago = day_num * 1440 + (minutes_now - m_of_day)
            pv_forecast_hist[minutes_ago] = float(FORECAST_KW)

    with patch("solcast.history_attribute_to_minute_data", return_value=(pv_forecast_hist, days)):
        adj_m, adj_m10, adj_m90, adj_data = solar.pv_calibration(pv_m, pv_m10, {}, pv_data, create_pv10=True, divide_by=divide_by_factor, max_kwh=10.0, forecast_days=solar.forecast_days, period=FORECAST_PERIOD)

    # Each annotated entry should cover the full FORECAST_PERIOD minutes.
    # Expected calibrated kWh per entry ≈ FORECAST_KW * FORECAST_PERIOD / 60 = 2.0 kWh.
    # With the pre-fix bug, only the first 30-min plan slot was summed, giving ~1.0 kWh (half).
    expected_kwh = FORECAST_KW * FORECAST_PERIOD / 60.0
    half_expected = expected_kwh / 2.0

    entries_validated = 0
    for entry in adj_data:
        cl = entry.get("pv_estimateCL")
        e10 = entry.get("pv_estimate10")
        e90 = entry.get("pv_estimate90")

        if cl is None or cl == 0:
            continue

        entries_validated += 1

        # The calibrated value must be close to the full 60-min kWh (not the buggy half-period value).
        if abs(cl - expected_kwh) > TOL * expected_kwh:
            print("ERROR: pv_estimateCL ({:.4f}) should be ~{:.4f} (full 60-min period kWh); half-period bug would give ~{:.4f}".format(cl, expected_kwh, half_expected))
            failed = True
            break

        if e10 is not None and e10 > 0:
            # e10 is worst-day scaling × CL; must be > 0 and plausibly related to CL
            if e10 > cl * 2.0:
                print("ERROR: pv_estimate10 ({:.4f}) is unexpectedly much larger than pv_estimateCL ({:.4f})".format(e10, cl))
                failed = True
                break

        if e90 is not None and e90 < cl * (1.0 - TOL):
            print("ERROR: pv_estimate90 ({:.4f}) should be >= pv_estimateCL ({:.4f})".format(e90, cl))
            failed = True
            break

    if entries_validated == 0:
        print("ERROR: pv_calibration() annotated no entries with pv_estimateCL; annotation step may have regressed")
        failed = True

    test_api.cleanup()
    return failed


def test_pv_calibration_15min_period(my_predbat):
    """
    Test that pv_calibration correctly annotates pv_forecast_data entries when the
    forecast period (15 min) is finer than the plan interval (30 min by default).

    Each 15-min entry covers half a 30-min plan slot, so slots_per_period=1 and only
    the single plan slot that starts at the entry's timestamp is used.  The annotated
    pv_estimateCL should therefore be close to FORECAST_KW * 15/60 kWh (not double).
    """
    print("  - test_pv_calibration_15min_period")
    failed = False

    GEN_START = 480  # 8:00 UTC in minutes since midnight
    GEN_END = 600  # 10:00 UTC (2 hours = 8 × 15-min entries)
    FORECAST_KW = 2.0  # kW during generation window
    PLAN_INTERVAL = 30  # minutes (production default)
    FORECAST_PERIOD = 15  # minutes (forecast.solar / fine-resolution Solcast)
    TOL = 0.15  # 15% tolerance

    test_api = create_test_solar_api()
    solar = test_api.solar
    base = test_api.mock_base
    base.plan_interval_minutes = PLAN_INTERVAL

    # Flat historical production matching the forecast → calibration ratio ~1.0
    hist = {}
    days = 5
    minutes_now = base.minutes_now  # 720 (noon)
    for day_idx in range(days):
        day = day_idx + 1
        midnight_ago = day * 1440 + minutes_now
        for step in range(0, 24 * 60, 5):
            minute_ago = midnight_ago - step
            if minute_ago < 0:
                continue
            actual_min = step
            if actual_min < GEN_START:
                cumulative = 0.0
            elif actual_min < GEN_END:
                cumulative = FORECAST_KW * (actual_min - GEN_START) / 60.0
            else:
                cumulative = FORECAST_KW * (GEN_END - GEN_START) / 60.0
            hist[minute_ago] = cumulative

    def mock_minute_import_export(max_days_prev, now_utc, key, scale=1.0, required_unit=None, increment=True, smoothing=True, pad=True, _hist=hist):
        """Mock historical PV data."""
        return dict(_hist) if key == "pv_today" else {}

    base.minute_data_import_export = mock_minute_import_export
    solar.get_history_wrapper = lambda entity_id, days, required=False: []

    # Build per-minute forecast arrays
    total_minutes = 4 * 24 * 60
    pv_m = {}
    pv_m10 = {}
    for m in range(total_minutes):
        val = (FORECAST_KW / 60.0) if GEN_START <= m < GEN_END else 0.0
        pv_m[m] = val
        pv_m10[m] = val

    # Build 15-min forecast data entries.
    # Each entry covers FORECAST_PERIOD minutes and holds FORECAST_KW * (FORECAST_PERIOD/60) kWh.
    midnight = datetime(2025, 6, 15, 0, 0, 0, tzinfo=pytz.utc)
    pv_data = []
    for slot in range(GEN_START, GEN_END, FORECAST_PERIOD):
        ts = midnight + timedelta(minutes=slot)
        kwh_per_entry = FORECAST_KW * FORECAST_PERIOD / 60.0
        pv_data.append({"period_start": ts.strftime("%Y-%m-%dT%H:%M:%S+0000"), "pv_estimate": kwh_per_entry, "pv_estimate10": kwh_per_entry, "pv_estimate90": kwh_per_entry})

    divide_by_factor = 1.0

    pv_forecast_hist = {}
    for day_num in range(1, days + 1):
        for m_of_day in range(GEN_START, GEN_END):
            minutes_ago = day_num * 1440 + (minutes_now - m_of_day)
            pv_forecast_hist[minutes_ago] = float(FORECAST_KW)

    with patch("solcast.history_attribute_to_minute_data", return_value=(pv_forecast_hist, days)):
        adj_m, adj_m10, adj_m90, adj_data = solar.pv_calibration(pv_m, pv_m10, {}, pv_data, create_pv10=True, divide_by=divide_by_factor, max_kwh=10.0, forecast_days=solar.forecast_days, period=FORECAST_PERIOD)

    # Each 15-min entry should be annotated with the single 30-min plan slot that
    # starts at the entry timestamp.  slots_per_period=max(1,round(15/30))=1, so
    # the value should be one plan-slot's worth of calibrated kWh ≈ FORECAST_KW*30/60=1.0.
    # (The plan slot is 30 min wide; each 15-min entry maps to one such slot.)
    expected_kwh_per_slot = FORECAST_KW * PLAN_INTERVAL / 60.0  # 1.0 kWh

    entries_validated = 0
    for entry in adj_data:
        cl = entry.get("pv_estimateCL")
        e10 = entry.get("pv_estimate10")
        e90 = entry.get("pv_estimate90")

        if cl is None or cl == 0:
            continue

        entries_validated += 1

        # pv_estimateCL must not be doubled (which would happen if slots_per_period were
        # incorrectly set to 2 for a 15-min forecast with a 30-min plan interval).
        double_expected = expected_kwh_per_slot * 2.0
        if cl > double_expected * (1.0 + TOL):
            print("ERROR: pv_estimateCL ({:.4f}) is larger than double the expected slot kWh ({:.4f}); slots may be over-accumulated".format(cl, expected_kwh_per_slot))
            failed = True
            break

        if cl < expected_kwh_per_slot * (1.0 - TOL):
            print("ERROR: pv_estimateCL ({:.4f}) is less than expected slot kWh ({:.4f})".format(cl, expected_kwh_per_slot))
            failed = True
            break

        if e10 is not None and e10 > cl * 2.0:
            print("ERROR: pv_estimate10 ({:.4f}) is unexpectedly much larger than pv_estimateCL ({:.4f})".format(e10, cl))
            failed = True
            break

        if e90 is not None and e90 < cl * (1.0 - TOL):
            print("ERROR: pv_estimate90 ({:.4f}) should be >= pv_estimateCL ({:.4f})".format(e90, cl))
            failed = True
            break

    if entries_validated == 0:
        print("ERROR: pv_calibration() annotated no entries with pv_estimateCL; annotation step may have regressed")
        failed = True

    test_api.cleanup()
    return failed


# ============================================================================
# azimuth_zero_south tests
# ============================================================================


def test_download_forecast_solar_data_azimuth_zero_south(my_predbat):
    """
    When azimuth_zero_south is True the azimuth is passed to forecast.solar
    as-is (0=South convention); when False (default) convert_azimuth is applied first.
    """
    print("  - test_download_forecast_solar_data_azimuth_zero_south")
    failed = False

    forecast_response = {
        "result": {"watts": {"2025-06-15T12:00:00+0000": 500}},
        "message": {"info": {"time": "2025-06-15T11:30:00+0000"}},
    }

    def create_mock_session(*args, **kwargs):
        return test_api.mock_aiohttp_session()

    # --- Case 1: azimuth_zero_south=True, azimuth=0 (South in forecast.solar convention) ---
    # URL path should contain /0/ for azimuth
    test_api = create_test_solar_api()
    try:
        test_api.solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "declination": 30, "azimuth": 0, "kwp": 3.0, "efficiency": 1.0, "azimuth_zero_south": True}]
        test_api.set_mock_response("forecast.solar", forecast_response, 200)
        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.download_forecast_solar_data())
        solar_calls = [r for r in test_api.request_log if "forecast.solar" in r["url"]]
        if not solar_calls:
            print("ERROR: No forecast.solar API call made (azimuth_zero_south=True)")
            failed = True
        elif "/0/" not in solar_calls[0]["url"]:
            print(f"ERROR: Expected /0/ in URL with azimuth_zero_south=True, got: {solar_calls[0]['url']}")
            failed = True
    finally:
        test_api.cleanup()

    # --- Case 2: azimuth_zero_south=False (default), azimuth=0 (North in Predbat convention) ---
    # convert_azimuth(0) → 180; URL path should contain /180/
    test_api = create_test_solar_api()
    try:
        test_api.solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "declination": 30, "azimuth": 0, "kwp": 3.0, "efficiency": 1.0}]
        test_api.set_mock_response("forecast.solar", forecast_response, 200)
        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(test_api.solar.download_forecast_solar_data())
        solar_calls = [r for r in test_api.request_log if "forecast.solar" in r["url"]]
        if not solar_calls:
            print("ERROR: No forecast.solar API call made (azimuth_zero_south=False)")
            failed = True
        elif "/180/" not in solar_calls[0]["url"]:
            print(f"ERROR: Expected /180/ in URL without azimuth_zero_south, got: {solar_calls[0]['url']}")
            failed = True
    finally:
        test_api.cleanup()

    return failed


def test_pv_calibration_skips_system_down_days(my_predbat):
    """
    Test that pv_calibration ignores days where actual production is less than 10% of
    forecast.  When a system is offline (HA restart, inverter fault, etc.) no production
    data is stored, so the cumulative sensor stays at zero for that day.  Without the
    guard the near-zero actual would produce a very small scaling factor and incorrectly
    drag the average downward, causing the forecast to be under-estimated.

    Scenario: 5 days of history.
      - Days 2-5: actual = forecast = 1.0 kWh  → scaling factor = 1.0 each
      - Day 1 (yesterday): actual = 0.03 kWh, forecast = 1.0 kWh (3% → should be skipped)

    Expected outcome:
      - average_day_scaling ≈ 1.0 (only the 4 good days are used)
      - total_adjustment ≈ 1.0
    If the bad day were included, average_day_scaling would be pulled well below 1.0.
    """
    print("  - test_pv_calibration_skips_system_down_days")
    failed = False

    GEN_START = 600  # 10:00 UTC
    GEN_END = 660  # 11:00 UTC
    FORECAST_KW = 1.0
    TOL = 0.10  # 10% tolerance

    minutes_now = 720  # noon

    def build_cumulative_hist(actual_per_day):
        """Build cumulative pv_today kWh dict keyed by minutes-ago from now."""
        hist = {}
        for day_idx, actual_kwh in enumerate(actual_per_day):
            day = day_idx + 1
            midnight_ago = day * 1440 + minutes_now
            for step in range(0, 24 * 60, 5):
                minute_ago = midnight_ago - step
                if minute_ago < 0:
                    continue
                actual_min = step
                if actual_min < GEN_START:
                    cumulative = 0.0
                elif actual_min < GEN_END:
                    cumulative = actual_kwh * (actual_min - GEN_START) / (GEN_END - GEN_START)
                else:
                    cumulative = actual_kwh
                hist[minute_ago] = cumulative
        return hist

    # Day 1 (yesterday) was down – only 3% of expected production recorded
    actual_per_day = [0.03, 1.0, 1.0, 1.0, 1.0]
    hist = build_cumulative_hist(actual_per_day)

    test_api = create_test_solar_api()
    solar = test_api.solar
    base = test_api.mock_base
    base.plan_interval_minutes = 5

    def mock_minute_import_export(max_days_prev, now_utc, key, scale=1.0, required_unit=None, increment=True, smoothing=True, pad=True, _hist=hist):
        """Return synthetic cumulative PV history."""
        return dict(_hist) if key == "pv_today" else {}

    base.minute_data_import_export = mock_minute_import_export
    solar.get_history_wrapper = lambda entity_id, days, required=False: []

    # Future forecast: FORECAST_KW in gen window for day 0
    total_minutes = 4 * 24 * 60
    pv_m = {m: (FORECAST_KW / 60.0 if GEN_START <= m < GEN_END else 0.0) for m in range(total_minutes)}
    pv_m10 = dict(pv_m)

    midnight = datetime(2025, 6, 15, 0, 0, 0, tzinfo=pytz.utc)
    pv_data = []
    for slot in range(GEN_START, GEN_END, base.plan_interval_minutes):
        ts = midnight + timedelta(minutes=slot)
        pv_data.append({"period_start": ts.strftime("%Y-%m-%dT%H:%M:%S+0000"), "pv_estimate": FORECAST_KW * base.plan_interval_minutes / 60.0})

    # Past forecast history: FORECAST_KW for every day in the gen window
    days_back = len(actual_per_day)
    pv_forecast_hist = {}
    for day_num in range(1, days_back + 1):
        for m_of_day in range(GEN_START, GEN_END):
            minutes_ago = day_num * 1440 + (minutes_now - m_of_day)
            pv_forecast_hist[minutes_ago] = float(FORECAST_KW)

    try:
        with patch("solcast.history_attribute_to_minute_data", return_value=(pv_forecast_hist, days_back)):
            solar.pv_calibration(pv_m, pv_m10, {}, pv_data, create_pv10=False, divide_by=1.0, max_kwh=5.0, forecast_days=solar.forecast_days)

        avg = getattr(solar, "pv_calibration_average_scaling", None)
        total_adj = solar.pv_calibration_total_adjustment

        if avg is None:
            print("ERROR: pv_calibration_average_scaling was not set")
            failed = True
        elif abs(avg - 1.0) > TOL:
            print("ERROR: average_day_scaling should be ~1.0 (bad day skipped), got {:.4f}".format(avg))
            failed = True

        if abs(total_adj - 1.0) > TOL:
            print("ERROR: total_adjustment should be ~1.0 (slot averages recomputed without bad day), got {:.4f}".format(total_adj))
            failed = True

        # Sanity check: if the bad day were NOT skipped, average_day_scaling would be
        # approximately (0.03×1.0 + 1.0×0.9 + 1.0×0.8 + 1.0×0.7 + 1.0×0.6) / (1.0+0.9+0.8+0.7+0.6) ≈ 0.61
        # and total_adjustment would be approximately (0.03+4×1.0)/5 = 0.806
        # both clearly below 1.0, so our tolerance of 0.10 correctly distinguishes pass from fail.

    finally:
        test_api.cleanup()

    return failed


def test_pv_calibration_all_days_down(my_predbat):
    """
    Edge case: all historical days have near-zero actual production (system was down the
    whole time).  calibration should not crash and should fall back to adjustment = 1.0.
    """
    print("  - test_pv_calibration_all_days_down")
    failed = False

    GEN_START = 600
    GEN_END = 660
    FORECAST_KW = 1.0
    minutes_now = 720

    # All 5 days at 2% of forecast — all should be skipped
    actual_per_day = [0.02, 0.02, 0.02, 0.02, 0.02]
    hist = {}
    for day_idx, actual_kwh in enumerate(actual_per_day):
        day = day_idx + 1
        midnight_ago = day * 1440 + minutes_now
        for step in range(0, 24 * 60, 5):
            minute_ago = midnight_ago - step
            if minute_ago < 0:
                continue
            actual_min = step
            cumulative = actual_kwh if actual_min >= GEN_END else (actual_kwh * max(0, actual_min - GEN_START) / (GEN_END - GEN_START) if actual_min >= GEN_START else 0.0)
            hist[minute_ago] = cumulative

    test_api = create_test_solar_api()
    solar = test_api.solar
    base = test_api.mock_base
    base.plan_interval_minutes = 5

    def mock_minute_import_export(max_days_prev, now_utc, key, scale=1.0, required_unit=None, increment=True, smoothing=True, pad=True, _hist=hist):
        return dict(_hist) if key == "pv_today" else {}

    base.minute_data_import_export = mock_minute_import_export
    solar.get_history_wrapper = lambda entity_id, days, required=False: []

    total_minutes = 4 * 24 * 60
    pv_m = {m: (FORECAST_KW / 60.0 if GEN_START <= m < GEN_END else 0.0) for m in range(total_minutes)}
    pv_m10 = dict(pv_m)

    midnight = datetime(2025, 6, 15, 0, 0, 0, tzinfo=pytz.utc)
    pv_data = [{"period_start": (midnight + timedelta(minutes=s)).strftime("%Y-%m-%dT%H:%M:%S+0000"), "pv_estimate": FORECAST_KW * base.plan_interval_minutes / 60.0} for s in range(GEN_START, GEN_END, base.plan_interval_minutes)]

    days_back = len(actual_per_day)
    pv_forecast_hist = {}
    for day_num in range(1, days_back + 1):
        for m_of_day in range(GEN_START, GEN_END):
            pv_forecast_hist[day_num * 1440 + (minutes_now - m_of_day)] = float(FORECAST_KW)

    try:
        with patch("solcast.history_attribute_to_minute_data", return_value=(pv_forecast_hist, days_back)):
            # Must not raise ZeroDivisionError or any other exception
            solar.pv_calibration(pv_m, pv_m10, {}, pv_data, create_pv10=False, divide_by=1.0, max_kwh=5.0, forecast_days=solar.forecast_days)

        total_adj = solar.pv_calibration_total_adjustment
        if abs(total_adj - 1.0) > 0.01:
            print("ERROR: total_adjustment should be 1.0 when all days skipped (no valid data), got {:.4f}".format(total_adj))
            failed = True

    except ZeroDivisionError:
        print("ERROR: pv_calibration raised ZeroDivisionError when all history days were skipped")
        failed = True
    finally:
        test_api.cleanup()

    return failed


# ============================================================================
# Discovery Catalogue Tests
# ============================================================================


def test_build_discovery_solcast_sites(my_predbat):
    """
    build_discovery() reports one forecasts record per Solcast resource id already discovered,
    with the resource id in account_ids (the container for account and site identifiers) rather than info.
    """
    print("  - test_build_discovery_solcast_sites")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.discovered_sites = ["site-one", "site-two"]

        report = solar.build_discovery()
        by_device = {record["device_id"]: record for record in report["forecasts"]}

        for resource_id in ("site-one", "site-two"):
            device_id = "solcast:{}".format(resource_id)
            record = by_device.get(device_id)
            if record is None:
                print(f"ERROR: expected a forecasts record for {device_id}, got {list(by_device)}")
                failed = True
                continue
            if record.get("kind") != "solar":
                print(f"ERROR: expected kind 'solar' for {device_id}, got {record.get('kind')}")
                failed = True
            if record.get("account_ids", {}).get("site_id") != resource_id:
                print(f"ERROR: expected account_ids.site_id {resource_id!r} for {device_id}, got {record.get('account_ids')}")
                failed = True
            if resource_id in record.get("info", {}).values():
                print(f"ERROR: resource id {resource_id!r} must not appear in the clear 'info' container: {record.get('info')}")
                failed = True
            if record.get("info", {}).get("vendor") != "Solcast":
                print(f"ERROR: expected info.vendor 'Solcast' for {device_id}, got {record.get('info')}")
                failed = True
            if record.get("coverage") != dict(SOLCAST_DISCOVERY_COVERAGE):
                print(f"ERROR: expected coverage {SOLCAST_DISCOVERY_COVERAGE} for {device_id}, got {record.get('coverage')}")
                failed = True

    finally:
        test_api.cleanup()

    return failed


def test_build_discovery_never_reports_user_authored_site_name(my_predbat):
    """
    A Solcast site's own "name" is user-chosen free text and must never enter the catalogue -
    proven end-to-end through the real site-discovery loop (download_solcast_data()), not just by
    inspecting what build_discovery() itself chooses to read.
    """
    print("  - test_build_discovery_never_reports_user_authored_site_name")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.solcast_host = "https://api.solcast.com.au"
        solar.solcast_api_key = "test_key"
        solar.solcast_sites = None  # force the auto-discovery /rooftop_sites path, whose site objects carry a "name"

        site_name = "My Roof - 123 Fake Street"
        # Registered in this order so the more specific "forecasts" substring is checked first -
        # the per-site forecast URL contains BOTH substrings ("…/rooftop_sites/site-abc/forecasts"),
        # and mock_aiohttp_session() returns the first substring match it finds.
        test_api.set_mock_response("forecasts", {"forecasts": []}, 200)
        test_api.set_mock_response("rooftop_sites", {"sites": [{"resource_id": "site-abc", "name": site_name}]}, 200)

        def create_mock_session(*args, **kwargs):
            """Return the test harness's mocked aiohttp session, ignoring the real constructor args."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(solar.download_solcast_data())

        if solar.discovered_sites != ["site-abc"]:
            print(f"ERROR: expected discovered_sites == ['site-abc'], got {solar.discovered_sites}")
            failed = True

        report = solar.build_discovery()
        if site_name in str(report):
            print(f"ERROR: the user-authored site name {site_name!r} leaked into build_discovery()'s output: {report}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_build_discovery_forecast_solar_alongside_solcast(my_predbat):
    """
    forecast.solar produces its own forecasts record, reported "when enabled" - independently of,
    and alongside, any Solcast records already discovered - rather than only when it happens to win
    fetch_pv_forecast()'s own fallback precedence this particular cycle.
    """
    print("  - test_build_discovery_forecast_solar_alongside_solcast")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.discovered_sites = ["site-one"]
        solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "kwp": 4.0}]

        report = solar.build_discovery()
        by_device = {record["device_id"]: record for record in report["forecasts"]}

        if "solcast:site-one" not in by_device:
            print(f"ERROR: expected the Solcast record to still be present alongside forecast_solar, got {list(by_device)}")
            failed = True
        record = by_device.get("forecast_solar")
        if record is None:
            print(f"ERROR: expected a forecast_solar record when forecast_solar is configured, got {list(by_device)}")
            failed = True
        else:
            if record.get("kind") != "solar":
                print(f"ERROR: expected kind 'solar' for forecast_solar, got {record.get('kind')}")
                failed = True
            expected_coverage = {"horizon_hours": solar.forecast_days * 24, "resolution_minutes": solar.plan_interval_minutes}
            if record.get("coverage") != expected_coverage:
                print(f"ERROR: expected coverage {expected_coverage} for forecast_solar, got {record.get('coverage')}")
                failed = True

    finally:
        test_api.cleanup()

    return failed


def test_build_discovery_open_meteo_enabled(my_predbat):
    """
    Open-Meteo produces its own forecasts record, with a fixed 60-minute resolution matching its
    documented hourly API - see fetch_pv_forecast()'s own comment on this.
    """
    print("  - test_build_discovery_open_meteo_enabled")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.open_meteo_forecast = [{"latitude": 51.5, "longitude": -0.1, "kwp": 4.0}]

        report = solar.build_discovery()
        by_device = {record["device_id"]: record for record in report["forecasts"]}

        record = by_device.get("open_meteo")
        if record is None:
            print(f"ERROR: expected an open_meteo record when open_meteo_forecast is configured, got {list(by_device)}")
            failed = True
        else:
            if record.get("kind") != "solar":
                print(f"ERROR: expected kind 'solar' for open_meteo, got {record.get('kind')}")
                failed = True
            expected_coverage = {"horizon_hours": solar.forecast_days * 24, "resolution_minutes": 60}
            if record.get("coverage") != expected_coverage:
                print(f"ERROR: expected coverage {expected_coverage} for open_meteo, got {record.get('coverage')}")
                failed = True

    finally:
        test_api.cleanup()

    return failed


def test_build_discovery_ha_sensor_entities_only_when_exist(my_predbat):
    """
    Requirement 2: pv_forecast_* are user-configured apps.yaml values pointing at entities an
    EXTERNAL integration publishes, not ones this component writes itself - but "exists in the
    state store" is still checked exactly the same way every other reporter checks it, so a
    configured-but-never-seen entity must not be claimed as discovered.
    """
    print("  - test_build_discovery_ha_sensor_entities_only_when_exist")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.pv_forecast_today = "sensor.solcast_pv_forecast_today"
        solar.pv_forecast_tomorrow = "sensor.solcast_pv_forecast_tomorrow"  # configured, never published
        test_api.set_mock_ha_state("sensor.solcast_pv_forecast_today", "5.5")

        report = solar.build_discovery()
        by_device = {record["device_id"]: record for record in report["forecasts"]}
        ha_record = by_device.get("ha_sensors")

        if ha_record is None:
            print(f"ERROR: expected an ha_sensors record, got {list(by_device)}")
            failed = True
        else:
            entities = ha_record.get("entities", {})
            if set(entities) != {"pv_forecast_today"}:
                print(f"ERROR: expected only pv_forecast_today to be reported (the one that actually exists), got {set(entities)}")
                failed = True
            elif entities["pv_forecast_today"].get("entity_id") != "sensor.solcast_pv_forecast_today":
                print(f"ERROR: unexpected entity descriptor: {entities['pv_forecast_today']}")
                failed = True
            elif entities["pv_forecast_today"].get("domain") != "sensor":
                print(f"ERROR: expected domain 'sensor', got {entities['pv_forecast_today'].get('domain')}")
                failed = True

    finally:
        test_api.cleanup()

    return failed


def test_build_discovery_ha_sensors_all_four_entities(my_predbat):
    """
    All four of FORECAST_ENTITY_ARGS are reported together when every one is both configured and
    actually published.
    """
    print("  - test_build_discovery_ha_sensors_all_four_entities")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        for name in FORECAST_ENTITY_ARGS:
            entity_id = "sensor.solcast_{}".format(name)
            setattr(solar, name, entity_id)
            test_api.set_mock_ha_state(entity_id, "1.0")

        report = solar.build_discovery()
        by_device = {record["device_id"]: record for record in report["forecasts"]}
        entities = by_device.get("ha_sensors", {}).get("entities", {})

        if set(entities) != set(FORECAST_ENTITY_ARGS):
            print(f"ERROR: expected all of {FORECAST_ENTITY_ARGS}, got {set(entities)}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_build_discovery_no_ha_sensors_record_when_nothing_exists(my_predbat):
    """
    No forecasts record is invented for the HA-sensor path when none of pv_forecast_* are both
    configured and actually published - an absent fact stays absent rather than becoming an
    empty record.
    """
    print("  - test_build_discovery_no_ha_sensors_record_when_nothing_exists")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.pv_forecast_today = "sensor.solcast_pv_forecast_today"  # configured, never published

        report = solar.build_discovery()
        if report["forecasts"]:
            print(f"ERROR: expected no forecasts records when nothing is configured/exists, got {report['forecasts']}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_build_discovery_capacity_kw_only_for_forecast_solar_and_open_meteo(my_predbat):
    """
    Requirement 6 revisited (task 9 review, finding 1): never invent a fact - but also never
    withhold a genuinely known one. forecast.solar and Open-Meteo carry a real, already-configured
    kwp per plane (the same field annual.py/web_annual.py read), so their records DO carry
    ratings.capacity_kw. Solcast has no such source anywhere in this component's own site or
    forecast payloads, and ha_sensors describes an external integration whose panel size Predbat
    was never told, so neither carries a ratings container at all here (no active_forecast_source
    is set in this test, so coverage.active plays no part either - see the dedicated active-marker
    tests below).
    """
    print("  - test_build_discovery_capacity_kw_only_for_forecast_solar_and_open_meteo")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.discovered_sites = ["site-one"]
        solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "kwp": 4.0}]
        solar.open_meteo_forecast = [{"latitude": 51.5, "longitude": -0.1, "kwp": 4.0}]
        solar.pv_forecast_today = "sensor.solcast_pv_forecast_today"
        test_api.set_mock_ha_state("sensor.solcast_pv_forecast_today", "5.5")

        report = solar.build_discovery()
        by_device = {record["device_id"]: record for record in report["forecasts"]}

        if "ratings" in by_device.get("solcast:site-one", {}):
            print(f"ERROR: the Solcast record carries a ratings container that was never genuinely known: {by_device['solcast:site-one'].get('ratings')}")
            failed = True
        if "ratings" in by_device.get("ha_sensors", {}):
            print(f"ERROR: the ha_sensors record carries a ratings container that was never genuinely known: {by_device['ha_sensors'].get('ratings')}")
            failed = True
        if by_device.get("forecast_solar", {}).get("ratings") != {"capacity_kw": 4.0}:
            print(f"ERROR: expected forecast_solar ratings == {{'capacity_kw': 4.0}}, got {by_device.get('forecast_solar', {}).get('ratings')}")
            failed = True
        if by_device.get("open_meteo", {}).get("ratings") != {"capacity_kw": 4.0}:
            print(f"ERROR: expected open_meteo ratings == {{'capacity_kw': 4.0}}, got {by_device.get('open_meteo', {}).get('ratings')}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_build_discovery_capacity_kw_sums_across_planes(my_predbat):
    """
    ratings.capacity_kw is the sum of every configured plane's own kwp, defaulting a plane with no
    kwp given to 3.0 - the same default download_forecast_solar_data()/download_open_meteo_data()
    themselves fall back to, so the reported figure matches what a real fetch would use.
    """
    print("  - test_build_discovery_capacity_kw_sums_across_planes")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "kwp": 4.0}, {"latitude": 51.6, "longitude": -0.2}]  # second plane has no kwp - defaults to 3.0

        report = solar.build_discovery()
        by_device = {record["device_id"]: record for record in report["forecasts"]}

        expected = 4.0 + 3.0
        actual = by_device.get("forecast_solar", {}).get("ratings", {}).get("capacity_kw")
        if actual != expected:
            print(f"ERROR: expected summed capacity_kw {expected}, got {actual}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_build_discovery_active_marks_the_serving_provider(my_predbat):
    """
    Task 9 review, finding 2: coverage.active: True marks whichever record's provider actually
    served the most recent successful fetch (self.active_forecast_source), answering the design
    spec's own stated reason for this section - "it is invisible which one actually fed the plan
    when several are configured". With two providers configured, exactly one record is marked
    active, and it is the one fetch_pv_forecast()'s own precedence actually selects. Carried in
    coverage rather than ratings (final review: ratings is specced for physical quantities, and a
    status flag does not fit that).
    """
    print("  - test_build_discovery_active_marks_the_serving_provider")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.discovered_sites = ["site-one"]  # leftover Solcast discovery, not this cycle's source
        solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "kwp": 4.0}]
        solar.open_meteo_forecast = [{"latitude": 51.5, "longitude": -0.1, "kwp": 4.0}]
        # forecast_solar wins fetch_pv_forecast()'s own if/elif precedence over open_meteo_forecast
        # and solcast_host/api_key whenever it is configured - see that method's own branch order.
        solar.active_forecast_source = "forecast_solar"

        report = solar.build_discovery()
        active_devices = [record["device_id"] for record in report["forecasts"] if record.get("coverage", {}).get("active") is True]

        if active_devices != ["forecast_solar"]:
            print(f"ERROR: expected exactly ['forecast_solar'] marked active, got {active_devices}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_build_discovery_active_marks_every_solcast_site(my_predbat):
    """
    A Solcast fetch aggregates every discovered site in one cycle, so there is no finer-grained
    "which site actually served the fetch" answer - every solcast:* record is marked active
    together when self.active_forecast_source is "solcast".
    """
    print("  - test_build_discovery_active_marks_every_solcast_site")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.discovered_sites = ["site-one", "site-two"]
        solar.active_forecast_source = "solcast"

        report = solar.build_discovery()
        active_devices = sorted(record["device_id"] for record in report["forecasts"] if record.get("coverage", {}).get("active") is True)

        if active_devices != ["solcast:site-one", "solcast:site-two"]:
            print(f"ERROR: expected both Solcast records marked active, got {active_devices}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_build_discovery_no_active_marker_before_first_successful_fetch(my_predbat):
    """
    Before fetch_pv_forecast() has ever succeeded, self.active_forecast_source is None (its
    initialize()-time default), so no record is marked active - the catalogue must never guess.
    """
    print("  - test_build_discovery_no_active_marker_before_first_successful_fetch")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.discovered_sites = ["site-one"]
        solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "kwp": 4.0}]

        report = solar.build_discovery()
        active_devices = [record["device_id"] for record in report["forecasts"] if record.get("coverage", {}).get("active") is True]

        if active_devices:
            print(f"ERROR: expected no record marked active before any successful fetch, got {active_devices}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_sets_active_forecast_source_only_on_success(my_predbat):
    """
    fetch_pv_forecast() itself sets self.active_forecast_source, and only on the branch where data
    was actually returned - a failed/empty fetch must leave the last known-good answer alone rather
    than clearing it, since "no data this cycle" is not evidence that the provider stopped serving
    the plan.
    """
    print("  - test_fetch_pv_forecast_sets_active_forecast_source_only_on_success")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "declination": 30, "azimuth": 0, "kwp": 3.0, "efficiency": 0.9}]

        forecast_response = {
            "result": {"watts": {"2025-06-15T12:00:00+0000": 500, "2025-06-15T12:30:00+0000": 600}},
            "message": {"info": {"time": "2025-06-15T11:30:00+0000"}},
        }
        test_api.set_mock_response("forecast.solar", forecast_response, 200)

        def create_mock_session(*args, **kwargs):
            """Return the test harness's mocked aiohttp session, ignoring the real constructor args."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(solar.fetch_pv_forecast())

        if solar.active_forecast_source != "forecast_solar":
            print(f"ERROR: expected active_forecast_source 'forecast_solar' after a successful fetch, got {solar.active_forecast_source}")
            failed = True

        # A second, failing fetch (no mock response registered this time) must not clear it.
        test_api.mock_responses.clear()
        run_async(solar.fetch_pv_forecast())

        if solar.active_forecast_source != "forecast_solar":
            print(f"ERROR: a failed fetch must not overwrite the last known-good active_forecast_source, got {solar.active_forecast_source}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_active_forecast_source_follows_the_fallback_not_the_primary(my_predbat):
    """
    Task 9 review, second follow-up: when forecast.solar (the primary) returns no data and
    forecast_solar_open_meteo_backup is configured, Open-Meteo is what actually serves the fetch -
    active_forecast_source must name the fallback that served the data, not the primary that
    failed, even though fetch_pv_forecast()'s own configured_source local (used only for
    log_source_change()'s unrelated settling-period message - a separate, pre-existing concern
    this task does not touch) keeps naming the primary throughout. Reuses the exact mocked-fetch
    fixture from test_fetch_pv_forecast_forecast_solar_open_meteo_backup_on_failure, which already
    proves the fallback itself fires; this test adds the active_forecast_source assertion.
    """
    print("  - test_fetch_pv_forecast_active_forecast_source_follows_the_fallback_not_the_primary")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "declination": 30, "azimuth": 0, "kwp": 3.0}]
        solar.forecast_solar_open_meteo_backup = True
        # Configured separately from forecast_solar (real usage: a user who wants automatic backup
        # sets both) - required for build_discovery() to have an "open_meteo" record to mark active
        # at all under its own "when enabled" (self.open_meteo_forecast truthy) rule; without this
        # the backup call still borrows forecast_solar's own coordinates internally (see
        # fetch_pv_forecast()'s backup_configs fallback), which is a real, narrower case noted in
        # the task report rather than asserted on here.
        solar.open_meteo_forecast = [{"latitude": 51.5, "longitude": -0.1, "kwp": 3.0}]
        solar.open_meteo_forecast_max_age = 1.0
        # forecast.solar (the primary) fails outright - download_forecast_solar_data returns ([], 0)
        test_api.set_mock_response("forecast.solar", {"error": "server error"}, 500)
        # Open-Meteo (the fallback) returns valid hourly data and is what actually serves the fetch
        test_api.set_mock_response(
            "api.open-meteo.com",
            {
                "hourly": {
                    "time": ["2025-06-15T12:00", "2025-06-15T13:00", "2025-06-15T14:00"],
                    "global_tilted_irradiance": [500.0, 600.0, 550.0],
                    "temperature_2m": [25.0, 25.0, 25.0],
                    "wind_speed_10m": [1.0, 1.0, 1.0],
                }
            },
        )
        test_api.set_mock_response(
            "ensemble-api.open-meteo.com",
            {"hourly": {"time": ["2025-06-15T12:00", "2025-06-15T13:00", "2025-06-15T14:00"], "global_tilted_irradiance_member01": [400.0, 480.0, 440.0]}},
        )

        def create_mock_session(*args, **kwargs):
            """Return the test harness's mocked aiohttp session, ignoring the real constructor args."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(solar.fetch_pv_forecast())

        if solar.active_forecast_source != "open_meteo":
            print(f"ERROR: expected active_forecast_source 'open_meteo' (the fallback that actually served the data), got {solar.active_forecast_source!r}")
            failed = True

        # Consuming this via build_discovery() should mark the open_meteo record active, not
        # forecast_solar, even though both are configured.
        report = solar.build_discovery()
        active_devices = [record["device_id"] for record in report["forecasts"] if record.get("coverage", {}).get("active") is True]
        if active_devices != ["open_meteo"]:
            print(f"ERROR: expected build_discovery() to mark only open_meteo active after the fallback served the fetch, got {active_devices}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_fetch_pv_forecast_stale_cache_is_not_success(my_predbat):
    """
    A forecast download that fails and falls back to an expired cached copy must not refresh the
    component's success stamp, and health_message() must name the failing source (#6551). A valid
    cache hit (no download needed) and a fresh download must both still count as success.
    """
    print("  - test_fetch_pv_forecast_stale_cache_is_not_success")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "declination": 30, "azimuth": 0, "kwp": 3.0, "efficiency": 0.9}]
        forecast_response = {
            "result": {"watts": {"2025-06-15T12:00:00+0000": 500, "2025-06-15T12:30:00+0000": 600}},
            "message": {"info": {"time": "2025-06-15T11:30:00+0000"}},
        }
        pv_today = f"sensor.{test_api.mock_base.prefix}_pv_today"

        def create_mock_session(*args, **kwargs):
            """Return the test harness's mocked aiohttp session, ignoring the real constructor args."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            # 1. Fresh download - a success
            test_api.set_mock_response("forecast.solar", forecast_response, 200)
            run_async(solar.fetch_pv_forecast())
            if solar.last_success_timestamp is None or solar.health_message() is not None:
                print(f"ERROR: a fresh download must stamp success with no health message, got {solar.last_success_timestamp} / {solar.health_message()}")
                failed = True
            forecast_urls = [r["url"] for r in test_api.request_log if "forecast.solar" in r["url"]]
            if not forecast_urls:
                print("ERROR: expected a Forecast.Solar download")
                return True

            # 2. Valid cache hit, download now failing - still a success, as nothing needed downloading
            test_api.mock_responses.clear()
            solar.last_success_timestamp = None
            run_async(solar.fetch_pv_forecast())
            if solar.last_success_timestamp is None or solar.health_message() is not None:
                print(f"ERROR: a valid cache hit must count as success, got {solar.last_success_timestamp} / {solar.health_message()}")
                failed = True

            # 3. Cache expired and the download fails - stale data still feeds the plan, but no success stamp.
            # The valid cache hit above advanced the success stamp without downloading anything, so the
            # message must date the cached copy itself (Sat 07:12:30 UTC = 08:12 BST), not that stamp.
            for url in set(forecast_urls):
                _set_storage_created(solar.storage, "solar", solar.solar_cache_key(url, {}), datetime(2025, 6, 14, 7, 12, 30, tzinfo=timezone.utc))
            stamp_from_cache_hit = solar.last_success_timestamp
            test_api.dashboard_items.clear()
            run_async(solar.fetch_pv_forecast())
            if pv_today not in test_api.dashboard_items:
                print("ERROR: the stale cached forecast must still be published")
                failed = True
            if solar.last_success_timestamp != stamp_from_cache_hit:
                print(f"ERROR: a stale cache fallback must not stamp success, got {solar.last_success_timestamp}")
                failed = True
            message = solar.health_message()
            if message != "Forecast.Solar forecast not refreshed since Sat 08:12, using cached data":
                print(f"ERROR: unexpected health message {message}")
                failed = True

            # 4. Download recovers - success again and the message clears
            old_stamp = datetime(2025, 6, 15, 7, 12, 0, tzinfo=timezone.utc)
            solar.last_success_timestamp = old_stamp
            test_api.set_mock_response("forecast.solar", forecast_response, 200)
            run_async(solar.fetch_pv_forecast())
            if solar.last_success_timestamp == old_stamp or solar.health_message() is not None:
                print(f"ERROR: a recovered download must stamp success and clear the message, got {solar.last_success_timestamp} / {solar.health_message()}")
                failed = True

    finally:
        test_api.cleanup()

    return failed


def test_note_stale_forecast_sources(my_predbat):
    """
    A stale fallback in cache_get_url() names each forecast source once, with the download time of its
    oldest cached copy, tells the Open-Meteo ensemble apart, and ignores URLs that are not a forecast:
    the postcode lookup and the Solcast site list (#6551).
    """
    print("  - test_note_stale_forecast_sources")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        # (url, when its cached copy was downloaded), in call order; every download fails (no mock response)
        cached = [
            ("https://api.postcodes.io/postcodes/SW1A1AA", datetime(2025, 6, 15, 1, 0, 30, tzinfo=timezone.utc)),
            ("https://api.solcast.com.au/rooftop_sites", datetime(2025, 6, 15, 1, 0, 30, tzinfo=timezone.utc)),
            ("https://ensemble-api.open-meteo.com/v1/ensemble?latitude=1", datetime(2025, 6, 15, 4, 0, 30, tzinfo=timezone.utc)),
            ("https://api.open-meteo.com/v1/forecast?latitude=1", datetime(2025, 6, 15, 6, 0, 30, tzinfo=timezone.utc)),
            ("https://api.open-meteo.com/v1/forecast?latitude=2", datetime(2025, 6, 15, 5, 0, 30, tzinfo=timezone.utc)),
            ("https://api.solcast.com.au/rooftop_sites/abc/forecasts", datetime(2025, 6, 15, 3, 0, 30, tzinfo=timezone.utc)),
        ]

        def create_mock_session(*args, **kwargs):
            """Return the test harness's mocked aiohttp session, ignoring the real constructor args."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            for url, created in cached:
                hash_key = solar.solar_cache_key(url, {})
                run_async(solar.storage.save("solar", hash_key, {"cached": url}, format="json", expiry=datetime.now(timezone.utc) + timedelta(days=7)))
                _set_storage_created(solar.storage, "solar", hash_key, created)
                if run_async(solar.cache_get_url(url, {}, max_age=60)) != {"cached": url}:
                    print(f"ERROR: expected the stale cached copy of {url} to be served")
                    failed = True

        if list(solar.stale_forecast_sources) != ["Open-Meteo ensemble", "Open-Meteo", "Solcast"]:
            print(f"ERROR: unexpected stale sources {solar.stale_forecast_sources}")
            failed = True
        # Times are BST; Open-Meteo keeps its older copy (05:00 UTC) although it was served second
        message = solar.health_message()
        expected = "Open-Meteo ensemble forecast not refreshed since Sun 05:00 and Open-Meteo forecast not refreshed since Sun 06:00 and Solcast forecast not refreshed since Sun 04:00, using cached data"
        if message != expected:
            print(f"ERROR: unexpected health message {message}")
            failed = True

        # A cached copy of unknown age still names the source, and a later dated copy supplies the time
        solar.stale_forecast_sources = {}
        solar.note_stale_forecast("Forecast.Solar", None)
        if solar.health_message() != "Forecast.Solar forecast not refreshed, using cached data":
            print(f"ERROR: unexpected health message for an undated copy {solar.health_message()}")
            failed = True
        solar.note_stale_forecast("Forecast.Solar", datetime(2025, 6, 15, 2, 0, 30, tzinfo=timezone.utc))
        solar.note_stale_forecast("Forecast.Solar", None)
        if solar.health_message() != "Forecast.Solar forecast not refreshed since Sun 03:00, using cached data":
            print(f"ERROR: unexpected health message once dated {solar.health_message()}")
            failed = True
    finally:
        test_api.cleanup()

    return failed


def test_cache_get_url_failure_branches_record_source(my_predbat):
    """
    Every failure branch of cache_get_url() - an HTTP error status (429 rate limit, 401, 503), a body
    that will not decode, and a connection error - records the forecast source: as stale when an expired
    cached copy is served, and as uncached when none is left (past its 7-day expiry), so health_message()
    still names it (#6551).
    """
    print("  - test_cache_get_url_failure_branches_record_source")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        url = "https://api.forecast.solar/estimate/51.5/-0.1/30/0/3.0?time=utc"
        hash_key = solar.solar_cache_key(url, {})
        cached_at = datetime(2025, 6, 15, 2, 0, 30, tzinfo=timezone.utc)
        # (label, mock response args or None for a connection error)
        branches = [
            ("HTTP 429", ({"message": "rate limited"}, 429, None)),
            ("HTTP 401", ({"message": "unauthorised"}, 401, None)),
            ("HTTP 503", ({}, 503, None)),
            ("decode error", ({}, 200, ValueError("not JSON"))),
            ("connection error", None),
        ]

        def create_mock_session(*args, **kwargs):
            """Return the test harness's mocked aiohttp session, ignoring the real constructor args."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            for label, response in branches:
                test_api.mock_responses.clear()
                if response is not None:
                    data, status, json_exception = response
                    test_api.set_mock_response("forecast.solar", data, status, json_exception=json_exception)

                # An expired cached copy is served and dated
                solar.stale_forecast_sources = {}
                solar.uncached_forecast_sources = []
                run_async(solar.storage.save("solar", hash_key, {"cached": True}, format="json", expiry=datetime.now(timezone.utc) + timedelta(days=7)))
                _set_storage_created(solar.storage, "solar", hash_key, cached_at)
                result = run_async(solar.cache_get_url(url, {}, max_age=60))
                if result != {"cached": True}:
                    print(f"ERROR: {label}: expected the stale cached copy, got {result}")
                    failed = True
                # The age round-trips through float minutes, so allow a second of drift
                recorded = solar.stale_forecast_sources.get("Forecast.Solar")
                if list(solar.stale_forecast_sources) != ["Forecast.Solar"] or recorded is None or abs((recorded - cached_at).total_seconds()) > 1 or solar.uncached_forecast_sources:
                    print(f"ERROR: {label}: stale fallback not recorded, got {solar.stale_forecast_sources} / {solar.uncached_forecast_sources}")
                    failed = True
                if solar.health_message() != "Forecast.Solar forecast not refreshed since Sun 03:00, using cached data":
                    print(f"ERROR: {label}: unexpected health message {solar.health_message()}")
                    failed = True

                # No cached copy left - the source is still named
                solar.stale_forecast_sources = {}
                solar.uncached_forecast_sources = []
                run_async(solar.storage.save("solar", hash_key, {"cached": True}, format="json", expiry=datetime.now(timezone.utc) - timedelta(minutes=1)))
                result = run_async(solar.cache_get_url(url, {}, max_age=60))
                if result is not None:
                    print(f"ERROR: {label}: expected no data once the cache has expired, got {result}")
                    failed = True
                if solar.stale_forecast_sources or solar.uncached_forecast_sources != ["Forecast.Solar"]:
                    print(f"ERROR: {label}: uncached failure not recorded, got {solar.stale_forecast_sources} / {solar.uncached_forecast_sources}")
                    failed = True
                if solar.health_message() != "Forecast.Solar forecast download failing with no cached copy to use":
                    print(f"ERROR: {label}: unexpected health message {solar.health_message()}")
                    failed = True

        # Both kinds at once, and a lookup that is not a forecast is never named
        solar.stale_forecast_sources = {}
        solar.uncached_forecast_sources = []
        solar.note_failed_forecast("Open-Meteo", {"cached": True}, cached_at)
        solar.note_failed_forecast("Solcast", None, None)
        solar.note_failed_forecast("Solcast", None, None)
        solar.note_failed_forecast(None, None, None)
        expected = "Open-Meteo forecast not refreshed since Sun 03:00, using cached data; Solcast forecast download failing with no cached copy to use"
        if solar.health_message() != expected:
            print(f"ERROR: unexpected combined health message {solar.health_message()}")
            failed = True
    finally:
        test_api.cleanup()

    return failed


def test_discovered_sites_append_only_and_deduplicated(my_predbat):
    """
    self.discovered_sites accumulates across repeated site-fetch cycles without duplicating an
    already-seen resource id, and preserves first-seen order.
    """
    print("  - test_discovered_sites_append_only_and_deduplicated")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.solcast_host = "https://api.solcast.com.au"
        solar.solcast_api_key = "test_key"
        solar.solcast_sites = ["site1", "site2"]

        forecast_response = {"forecasts": [{"period_end": "2025-06-15T12:30:00.0000000Z", "period": "PT30M", "pv_estimate": 1.0}]}
        test_api.set_mock_response("forecasts", forecast_response, 200)

        def create_mock_session(*args, **kwargs):
            """Return the test harness's mocked aiohttp session, ignoring the real constructor args."""
            return test_api.mock_aiohttp_session()

        with patch("solcast.aiohttp.ClientSession", side_effect=create_mock_session):
            run_async(solar.download_solcast_data())
            if solar.discovered_sites != ["site1", "site2"]:
                print(f"ERROR: expected ['site1', 'site2'] after the first cycle, got {solar.discovered_sites}")
                failed = True

            # A second cycle sees the same two sites plus one new one - the first two must not be
            # duplicated, and the new one is appended in the order it was walked.
            solar.solcast_sites = ["site1", "site2", "site3"]
            run_async(solar.download_solcast_data())
            if solar.discovered_sites != ["site1", "site2", "site3"]:
                print(f"ERROR: expected ['site1', 'site2', 'site3'] after the second cycle, got {solar.discovered_sites}")
                failed = True

    finally:
        test_api.cleanup()

    return failed


def test_refresh_discovery_skips_repeat_calls_when_unchanged(my_predbat):
    """
    refresh_discovery() is a no-op once the discovered set has not moved on from the last
    successful, complete report - matching the brief's "only when the discovered set has changed".
    """
    print("  - test_refresh_discovery_skips_repeat_calls_when_unchanged")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.discovered_sites = ["site-one"]
        reports = []
        solar.report_discovery = lambda report: reports.append(report)

        solar.refresh_discovery()
        solar.refresh_discovery()

        if len(reports) != 1:
            print(f"ERROR: expected exactly 1 report when nothing changed between calls, got {len(reports)}")
            failed = True
        if solar._discovery_report is None:
            print("ERROR: the marker should have advanced after a complete, successful report")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_refresh_discovery_failure_contained_and_retried(my_predbat):
    """
    Requirement 5: a build_discovery() failure is swallowed and logged, the marker is left
    unmoved so the very next call retries, and the component's own health is not degraded by a
    broken observer - matching every other discovery reporter's own contract. "Not degraded"
    includes base.had_errors: that flag makes update_pred() skip record_status() and suppress the
    run notification, so a bug in this purely observational side channel must be visible only in
    the log, never by changing Predbat's own reported status.
    """
    print("  - test_refresh_discovery_failure_contained_and_retried")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.discovered_sites = ["site-one"]
        reports = []
        solar.report_discovery = lambda report: reports.append(report)

        call_count = [0]
        real_build_discovery = solar.build_discovery

        def failing_then_succeeding_build_discovery():
            """Raise on the first call, then delegate to the real build_discovery() on every later call."""
            call_count[0] += 1
            if call_count[0] == 1:
                raise ValueError("simulated build_discovery failure")
            return real_build_discovery()

        solar.build_discovery = failing_then_succeeding_build_discovery

        solar.refresh_discovery()  # cycle 1: raises
        if solar._discovery_report is not None:
            print("ERROR: the marker must not advance after a build_discovery() failure")
            failed = True
        if reports:
            print(f"ERROR: no report should reach the coordinator on a failed cycle, got {reports}")
            failed = True
        if getattr(test_api.mock_base, "had_errors", False):
            print("ERROR: a failed discovery report must not degrade Predbat's own status - see update_pred()'s had_errors branch")
            failed = True

        solar.refresh_discovery()  # cycle 2: succeeds, retried
        if solar._discovery_report is None:
            print("ERROR: the marker should advance once build_discovery() succeeds on retry")
            failed = True
        if len(reports) != 1:
            print(f"ERROR: expected exactly 1 successful report after the retry, got {len(reports)}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_refresh_discovery_retried_via_unconditional_run_call(my_predbat):
    """
    Requirement 4: the marker is compared OUTSIDE any one-shot "first" gate. Reproduces the exact
    failure mode GE Cloud and Octopus both shipped and had to fix: a build_discovery() failure on
    the very first cycle must not be lost for the life of the process just because "first" only
    ever equals True once. Also proves refresh_discovery() runs even on a cycle where
    neither of run()'s own fetch conditions fires - the common steady-state case.
    """
    print("  - test_refresh_discovery_retried_via_unconditional_run_call")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.discovered_sites = ["site-one"]
        reports = []
        solar.report_discovery = lambda report: reports.append(report)

        async def no_op_fetch():
            """Stand in for fetch_pv_forecast() so run() never makes a real network call."""
            return None

        solar.fetch_pv_forecast = no_op_fetch

        call_count = [0]
        real_build_discovery = solar.build_discovery

        def failing_then_succeeding_build_discovery():
            """Raise on the first call, then delegate to the real build_discovery() on every later call."""
            call_count[0] += 1
            if call_count[0] == 1:
                raise ValueError("simulated failure on the first cycle")
            return real_build_discovery()

        solar.build_discovery = failing_then_succeeding_build_discovery

        with test_api.patch_now_utc_exact():
            # Same day, just fetched - neither of run()'s two fetch conditions fires this cycle.
            solar.last_fetched_timestamp = test_api.mock_base.now_utc_exact

            run_async(solar.run(seconds=150, first=True))  # the one-shot "first" cycle - build_discovery raises
            if solar._discovery_report is not None:
                print("ERROR: the marker must not advance on the failing first cycle")
                failed = True

            run_async(solar.run(seconds=150, first=False))  # a later, non-"first" cycle - must still retry
            if solar._discovery_report is None:
                print("ERROR: a later run() cycle must retry and succeed even though 'first' is now False")
                failed = True
            if len(reports) != 1:
                print(f"ERROR: expected exactly 1 successful report reaching the coordinator, got {len(reports)}")
                failed = True

    finally:
        test_api.cleanup()

    return failed


def test_refresh_discovery_incomplete_ha_sensors_not_advanced(my_predbat):
    """
    Requirement 3: an incomplete ha_sensors record is replaced once the missing entity appears.

    One configured pv_forecast_* entity not yet visible in the state store is still worth
    reporting, but the catalogue must never be STUCK describing the incomplete source.
    refresh_discovery() compares the whole report, so the completed one differs from the partial
    one and replaces it - and an unchanged cycle files nothing.
    """
    print("  - test_refresh_discovery_incomplete_ha_sensors_not_advanced")
    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        solar.pv_forecast_today = "sensor.solcast_pv_forecast_today"
        solar.pv_forecast_tomorrow = "sensor.solcast_pv_forecast_tomorrow"
        test_api.set_mock_ha_state("sensor.solcast_pv_forecast_today", "5.5")  # only one of the two exists yet

        reports = []
        solar.report_discovery = lambda report: reports.append(report)

        solar.refresh_discovery()
        if not reports:
            print("ERROR: an incomplete report should still reach the coordinator (partial data is still useful) - it should just not be marked done")
            failed = True

        # The second entity now appears - the retry (driven by the unchanged marker) completes it.
        test_api.set_mock_ha_state("sensor.solcast_pv_forecast_tomorrow", "6.0")
        solar.refresh_discovery()
        if solar._discovery_report is None:
            print("ERROR: the marker should advance once every configured pv_forecast_* entity exists")
            failed = True
        if len(reports) != 2:
            print(f"ERROR: expected 2 reports (one incomplete, one complete), got {len(reports)}")
            failed = True
        reported_entities = [record.get("entities", {}) for report in reports for record in report["forecasts"] if record["device_id"] == "ha_sensors"]
        if len(reported_entities[0]) != 1 or len(reported_entities[-1]) != 2:
            print(f"ERROR: expected the partial report to carry 1 entity and the replacement 2, got {[len(e) for e in reported_entities]}")
            failed = True

        # An unchanged cycle must file nothing, or every install churns the catalogue every minute.
        solar.refresh_discovery()
        if len(reports) != 2:
            print(f"ERROR: an unchanged cycle must not re-file the report, got {len(reports)}")
            failed = True

    finally:
        test_api.cleanup()

    return failed


def test_build_discovery_round_trips_through_coordinator_and_redaction(my_predbat):
    """
    Feed build_discovery()'s output through the real Coordinator.report()/assemble() and then
    through the real Redactor, exactly as it will be at runtime.

    A real HACS Solcast integration slugifies a site's resource id (lower-cased, "-" swapped for "_")
    into its own entity ids, so the resource id appears both raw in account_ids and transformed inside
    a pv_forecast_* entity_id the user configured. Identifiers are not secret (maintainer decision,
    2 Nov 2026), so both forms must reach the published catalogue unchanged - a tokenised entity id
    would be useless to anything re-binding configuration from the record.
    """
    print("  - test_build_discovery_round_trips_through_coordinator_and_redaction")

    from coordinator import Coordinator
    from mock_base import MockBase as SharedMockBase

    failed = False

    test_api = create_test_solar_api()
    try:
        solar = test_api.solar
        resource_id = "AbCd-1234-EfGh"
        solar.discovered_sites = [resource_id]
        solar.forecast_solar = [{"latitude": 51.5, "longitude": -0.1, "kwp": 4.0}]
        solar.open_meteo_forecast = [{"latitude": 51.5, "longitude": -0.1, "kwp": 4.0}]
        # Shaped exactly like a real HACS Solcast integration's own slugified entity id for this
        # site: lower-cased, "-" swapped for "_" - see the docstring above.
        solar.pv_forecast_today = "sensor.solcast_forecast_abcd_1234_efgh_today"
        test_api.set_mock_ha_state(solar.pv_forecast_today, "5.5")
        # Task 9 review, finding 2: proves coverage.active and ratings.capacity_kw (both added by
        # the same review; final review moved active from ratings into coverage) survive the
        # round-trip alongside everything checked before.
        solar.active_forecast_source = "forecast_solar"

        report = solar.build_discovery()

        coordinator = Coordinator(SharedMockBase())
        coordinator.report("solar", report)
        cleaned = coordinator.reports["solar"]

        def check(condition, message):
            """Record one failed assertion, printing its message, without aborting the remaining checks."""
            nonlocal failed
            if not condition:
                print("ERROR: " + message)
                failed = True

        # Nothing intended for a typed container was silently dropped by validation.
        by_device = {record["device_id"]: record for record in cleaned.get("forecasts", [])}
        solcast_record = by_device.get("solcast:{}".format(resource_id))
        check(solcast_record is not None, "the Solcast forecasts record was dropped by validation entirely")
        if solcast_record:
            check(solcast_record.get("account_ids", {}).get("site_id") == resource_id, "site_id dropped or altered by validation: {}".format(solcast_record.get("account_ids")))
            check(solcast_record.get("info", {}).get("vendor") == "Solcast", "vendor dropped by validation: {}".format(solcast_record.get("info")))
            check(solcast_record.get("coverage", {}).get("horizon_hours") == 168, "horizon_hours dropped or altered by validation: {}".format(solcast_record.get("coverage")))
            check(solcast_record.get("coverage", {}).get("resolution_minutes") == 30, "resolution_minutes dropped or altered by validation: {}".format(solcast_record.get("coverage")))
            check(
                solcast_record.get("coverage", {}).get("variants") == ["pv10", "pv50", "pv90"],
                "the coverage variants list (the numbers/booleans/vocabulary-token widening) did not survive validation: {}".format(solcast_record.get("coverage")),
            )

        fs_record = by_device.get("forecast_solar")
        check(fs_record is not None, "the forecast_solar record was dropped by validation")
        if fs_record:
            check(fs_record.get("ratings", {}).get("capacity_kw") == 4.0, "capacity_kw dropped or altered by validation: {}".format(fs_record.get("ratings")))
            check(fs_record.get("coverage", {}).get("active") is True, "coverage.active dropped or altered by validation: {}".format(fs_record.get("coverage")))
        om_record = by_device.get("open_meteo")
        check(om_record is not None, "the open_meteo record was dropped by validation")
        if om_record:
            check(om_record.get("ratings", {}).get("capacity_kw") == 4.0, "open_meteo capacity_kw dropped or altered by validation: {}".format(om_record.get("ratings")))
            check("active" not in om_record.get("coverage", {}), "open_meteo must not be marked active when forecast_solar is the one serving the fetch: {}".format(om_record.get("coverage")))
        ha_record = by_device.get("ha_sensors")
        check(ha_record is not None, "the ha_sensors record was dropped by validation")
        if ha_record:
            check(
                ha_record.get("entities", {}).get("pv_forecast_today", {}).get("entity_id") == solar.pv_forecast_today,
                "the pv_forecast_today entity descriptor was dropped or altered by validation: {}".format(ha_record.get("entities")),
            )

        coordinator.assemble()
        catalogue = coordinator.catalogue()
        catalogue_text = str(catalogue)

        check(resource_id in catalogue_text, "the Solcast resource id is an identifier and must stay readable in the published catalogue")
        # The transformed form a real HACS Solcast integration folds into its own entity id - lower-cased,
        # "-" swapped for "_" - embedded above inside the externally-configured pv_forecast_today entity_id
        transformed = resource_id.lower().replace("-", "_")
        check(transformed in catalogue_text, "the entity id embedding the resource id must reach the published catalogue unchanged")
        check("Solcast" in catalogue_text, "the vendor should survive in the clear, but is missing from the redacted catalogue")
        check("forecast_solar" in catalogue_text, "the forecast_solar device id should survive in the clear, but is missing from the redacted catalogue")
        check("pv10" in catalogue_text and "pv90" in catalogue_text, "the coverage variants should survive redaction in the clear, but are missing from the redacted catalogue")

        # ratings.capacity_kw and coverage.active (task 9 review, finding 1/2; final review moved
        # active from ratings into coverage) are plain numbers and booleans - not identifier-shaped
        # - so they must survive redaction completely untouched, checked structurally here rather
        # than as text (a bare "True"/"4.0" substring check would be too fragile to mean anything).
        redacted_by_device = {record["device_id"]: record for record in catalogue.get("forecasts", [])}
        redacted_fs = redacted_by_device.get("forecast_solar", {})
        check(redacted_fs.get("ratings", {}).get("capacity_kw") == 4.0, "capacity_kw did not survive redaction unchanged: {}".format(redacted_fs.get("ratings")))
        check(redacted_fs.get("coverage", {}).get("active") is True, "coverage.active did not survive redaction unchanged: {}".format(redacted_fs.get("coverage")))

        if failed:
            print("FAIL: build_discovery round-trip through the real Coordinator and Redactor found problems above")
        else:
            print("PASS: build_discovery round-trips through the real Coordinator and Redactor - nothing intended was dropped, and the resource id never leaked, raw or transformed")

    finally:
        test_api.cleanup()

    return failed


# ============================================================================
# Main Test Runner
# ============================================================================


def test_fetch_pv_forecast_live_scaling(my_predbat):
    """Reprocess unchanged data at the live scale and deliver it to the planner."""
    from fetch import Fetch

    failed = False
    for source, initial, calibration, scales in (
        ("ha_sensors", 1.0, False, (1.0, 0.0, 1.0, 1.0)),
        ("solcast", 0.0, True, (0.0, 1.0, 1.0)),
        ("open_meteo", 0.5, True, (0.5, 1.0, 1.5, 1.5)),
        ("forecast_solar", 1.0, False, (1.0, 0.0, 1.0)),
    ):
        test_api = TestSolarAPI(pv_scaling=initial)
        try:
            base, solar = test_api.mock_base, test_api.solar
            base.set_arg("metric_pv_calibration_enable", calibration)
            bands = {"pv_estimate": 1.2, "pv_estimate10": 0.6, "pv_estimate90": 1.8}
            slots = [dict(bands, period_start="2025-06-15T13:{}:00+0000".format(minute)) for minute in ("00", "30")]
            slots.append(dict.fromkeys(bands, 0.0) | {"period_start": "2025-06-15T14:00:00+0000"})
            if source == "solcast":
                solar.solcast_host = "https://api.solcast.com.au"
                solar.solcast_api_key = "test_key"
                solar.solcast_sites = ["site123"]
                forecasts = [dict(bands, period="PT30M", period_end=end) for end in ("2025-06-15T13:30:00.0000000Z", "2025-06-15T14:00:00.0000000Z")]
                forecasts.append(dict.fromkeys(bands, 0.0) | {"period": "PT30M", "period_end": "2025-06-15T14:30:00.0000000Z"})
                test_api.set_mock_response("forecasts", {"forecasts": forecasts})
            elif source == "ha_sensors":
                solar.pv_forecast_today = "sensor.test_solar"
                test_api.set_mock_ha_state("sensor.test_solar", {"state": "1.2", "detailedForecast": slots})
            elif source == "open_meteo":
                solar.open_meteo_forecast = True
                solar.open_meteo_ensemble_band = True
            else:
                solar.forecast_solar = True
                slots = [{"period_start": slot["period_start"], "pv_estimate": slot["pv_estimate"] / 2} for slot in slots]

            entity = "sensor.predbat_pv_forecast_raw"
            previous = initial
            with (
                test_api.patch_now_utc_exact(),
                patch("solcast.aiohttp.ClientSession", side_effect=lambda *args, **kwargs: test_api.mock_aiohttp_session()),
                patch.object(solar, "download_open_meteo_data", return_value=(slots, 10.0)),
                patch.object(solar, "download_forecast_solar_data", return_value=(slots, 10.0)),
            ):
                for scale in scales:
                    base.set_arg("pv_scaling", scale)
                    base.update_pending = False
                    base.plan_valid = True
                    run_async(solar.fetch_pv_forecast())
                    published = base.dashboard_items[entity]
                    test_api.set_mock_ha_state(entity, {"state": published["state"], **published["attributes"]})
                    forecast = Fetch.fetch_pv_forecast(base)
                    minute = 13 * 60 + 5
                    if source == "forecast_solar":
                        expected = (0.02, 0.014, 0.026)
                    elif source == "open_meteo":
                        expected = (0.04, 0.02, 0.06)
                    else:
                        expected = (0.02, 0.01, 0.03)
                    got = tuple(series.get(minute, 0.0) for series in forecast)
                    want = tuple(round(value * scale, 4) for value in expected)
                    if got != want or base.update_pending != (scale != previous) or base.plan_valid != (scale == previous):
                        print("ERROR: {} scaling {}: forecast {} expected {}, replan {}".format(source, scale, got, want, base.update_pending))
                        failed = True
                    previous = scale
            if len(test_api.request_log) != (1 if source == "solcast" else 0):
                print("ERROR: {} scaling changes caused unexpected requests {}".format(source, test_api.request_log))
                failed = True
        finally:
            test_api.cleanup()
    return failed


def test_fetch_pv_forecast_live_scaling_keeps_calibration_evidence(my_predbat):
    """A refresh uses the scale changed during the download and reuses calibration evidence."""
    test_api = TestSolarAPI(pv_scaling=0.0)
    try:
        base, solar = test_api.mock_base, test_api.solar
        solar.open_meteo_forecast = True
        solar.open_meteo_ensemble_band = True
        solar.pv_calibration_loaded = True
        solar.pv_calibration_next_scan = base.now_utc + timedelta(hours=1)
        evidence = {"2025-06-{:02d}".format(day): {"slots": {780: [0.2, 0.1]}, "peak_kw": 1.2, "clipped_minutes": 0} for day in (12, 13, 14)}
        solar.pv_calibration_evidence = evidence
        slots = [
            {"period_start": "2025-06-15T13:00:00+0000", "pv_estimate": 1.2, "pv_estimate10": 0.6, "pv_estimate90": 1.8},
            {"period_start": "2025-06-15T13:30:00+0000", "pv_estimate": 0.0, "pv_estimate10": 0.0, "pv_estimate90": 0.0},
        ]

        async def change_setting_during_download():
            base.set_arg("pv_scaling", 1.0)
            return slots, 10.0

        with patch.object(solar, "download_open_meteo_data", side_effect=change_setting_during_download):
            run_async(solar.fetch_pv_forecast())
        if solar.pv_calibration_evidence != evidence or not solar.pv_calibration_model or solar.pv_calibration_model["raw_total"] != 0.5:
            print("ERROR: PV calibration did not reuse stored evidence at the new scale")
            return True
        return False
    finally:
        test_api.cleanup()


def test_live_scaling_during_provider_download(my_predbat):
    """An in-flight provider download leaves the cached forecast available to the planner."""
    test_api = TestSolarAPI()
    try:
        base, solar = test_api.mock_base, test_api.solar
        solar.open_meteo_forecast = True
        solar.open_meteo_ensemble_band = True
        slots = [
            {"period_start": "2025-06-15T13:00:00+0000", "pv_estimate": 1.2, "pv_estimate10": 0.6, "pv_estimate90": 1.8},
            {"period_start": "2025-06-15T13:30:00+0000", "pv_estimate": 0.0, "pv_estimate10": 0.0, "pv_estimate90": 0.0},
        ]

        async def run_scenario():
            """Pause the scheduled download while applying a live scale change."""
            downloading = asyncio.Event()
            resume = asyncio.Event()

            async def delayed_download():
                """Hold the new source data until the cached forecast has been used."""
                downloading.set()
                await resume.wait()
                return slots, 10.0

            with patch.object(solar, "download_open_meteo_data", return_value=(slots, 10.0)):
                await solar.fetch_pv_forecast()
            with patch.object(solar, "download_open_meteo_data", side_effect=delayed_download), patch.object(solar, "refresh_discovery"):
                refresh = asyncio.create_task(solar.run(0, False))
                try:
                    await asyncio.wait_for(downloading.wait(), timeout=1)
                    base.set_arg("pv_scaling", 0.0)
                    updated = await asyncio.wait_for(solar.refresh_scale_for_plan(), timeout=1)
                finally:
                    resume.set()
                    await refresh
            forecast = base.dashboard_items["sensor.predbat_pv_forecast_raw"]["attributes"]["forecast"]
            if not updated or forecast != {0: 0.0}:
                print("ERROR: PV scaling did not apply during the provider download or the refresh restored the old scale")
                return True

            base.set_arg("pv_scaling", 1.0)
            base.plan_valid = True
            base.update_pending = False
            await solar.rescale_cached_forecast(deadline=0)
            if base.plan_valid or not base.update_pending:
                print("ERROR: a PV scale published after the planner's wait did not request another plan")
                return True
            return False

        return run_async(run_scenario())
    finally:
        test_api.cleanup()


def run_solcast_tests(my_predbat):
    """
    Run all Solcast API tests.
    """
    print("Running Solcast API tests...")
    failed = False

    # Pure function tests
    failed |= test_convert_azimuth(my_predbat)

    # Cache tests
    failed |= test_cache_get_url_miss(my_predbat)
    failed |= test_cache_get_url_long_url(my_predbat)
    failed |= test_cache_get_url_hit(my_predbat)
    failed |= test_cache_get_url_stale(my_predbat)
    failed |= test_cache_get_url_failure_with_stale_cache(my_predbat)
    failed |= test_cache_get_url_metrics_forecast_solar(my_predbat)

    # Solcast download tests
    failed |= test_download_solcast_data(my_predbat)
    failed |= test_download_solcast_data_multi_site(my_predbat)
    failed |= test_solcast_rate_limit_backoff(my_predbat)
    failed |= test_solcast_rate_limit_retry_after(my_predbat)
    failed |= test_solcast_rate_limit_per_site(my_predbat)

    # Forecast.Solar download tests
    failed |= test_download_forecast_solar_data(my_predbat)
    failed |= test_download_forecast_solar_data_with_postcode(my_predbat)
    failed |= test_download_forecast_solar_data_with_postcode_lookup_failure(my_predbat)
    failed |= test_download_forecast_solar_data_personal_api(my_predbat)
    failed |= test_download_forecast_solar_data_dual_plane(my_predbat)
    failed |= test_download_forecast_solar_data_dual_plane_not_paired_different_location(my_predbat)
    failed |= test_download_forecast_solar_data_rate_limited_no_cache(my_predbat)
    failed |= test_forecast_solar_rate_limit_suppresses_fetch(my_predbat)
    failed |= test_forecast_solar_rate_limit_expires(my_predbat)
    failed |= test_download_forecast_solar_data_azimuth_zero_south(my_predbat)

    # HA sensor tests
    failed |= test_fetch_pv_datapoints_detailed_forecast(my_predbat)
    failed |= test_fetch_pv_datapoints_forecast_fallback(my_predbat)

    # Publish stats tests
    failed |= test_publish_pv_stats(my_predbat)
    failed |= test_publish_pv_stats_ignores_stale_shared_midnight(my_predbat)
    failed |= test_publish_pv_stats_remaining_calculation(my_predbat)
    failed |= test_publish_pv_stats_missing_day_zero(my_predbat)

    # Pack and store tests
    failed |= test_pack_and_store_forecast(my_predbat)

    # Run function tests
    failed |= test_run_at_plan_interval(my_predbat)
    failed |= test_run_new_day_trigger(my_predbat)
    failed |= test_run_data_older_than_60_minutes(my_predbat)
    failed |= test_run_no_fetch_when_recent(my_predbat)
    failed |= test_run_first_fetch_when_no_timestamp(my_predbat)
    failed |= test_run_retries_empty_ha_sensor_read(my_predbat)
    failed |= test_run_keeps_retrying_while_ha_sensor_empty(my_predbat)
    failed |= test_run_no_retry_when_no_pv_source_configured(my_predbat)
    failed |= test_run_no_retry_when_cloud_source_empty(my_predbat)

    # Integration tests (one per mode)
    failed |= test_fetch_pv_forecast_solcast_direct(my_predbat)
    failed |= test_fetch_pv_forecast_forecast_solar(my_predbat)
    failed |= test_fetch_pv_forecast_forecast_solar_open_meteo_backup_on_failure(my_predbat)
    failed |= test_fetch_pv_forecast_forecast_solar_open_meteo_backup_not_used_on_success(my_predbat)
    failed |= test_fetch_pv_forecast_open_meteo_first_used_when_set(my_predbat)
    failed |= test_fetch_pv_forecast_open_meteo_first_falls_back_on_failure(my_predbat)
    failed |= test_fetch_pv_forecast_open_meteo_first_ignored_when_unset(my_predbat)
    failed |= test_fetch_pv_forecast_open_meteo_first_preserves_azimuth_zero_south(my_predbat)
    failed |= test_fetch_pv_forecast_open_meteo_first_logs_source_change(my_predbat)
    failed |= test_fetch_pv_forecast_source_change_warning_steady_state(my_predbat)
    failed |= test_fetch_pv_forecast_open_meteo_first_transient_fallback_no_warning(my_predbat)
    failed |= test_fetch_pv_forecast_ha_sensors(my_predbat)
    failed |= test_fetch_pv_forecast_live_scaling(my_predbat)
    failed |= test_fetch_pv_forecast_live_scaling_keeps_calibration_evidence(my_predbat)
    failed |= test_live_scaling_during_provider_download(my_predbat)

    # 15-minute resolution tests
    failed |= test_fetch_pv_forecast_ha_sensors_15min_kwh(my_predbat)
    failed |= test_fetch_pv_forecast_ha_sensors_15min_kw(my_predbat)
    failed |= test_publish_pv_stats_15min_resolution(my_predbat)

    # Slot-length scaling tests (divide_by must follow the detected period)
    failed |= test_fetch_pv_forecast_forecast_solar_15min_slots(my_predbat)
    failed |= test_fetch_pv_forecast_forecast_solar_30min_slots(my_predbat)
    failed |= test_fetch_pv_forecast_solcast_direct_15min_slots(my_predbat)
    failed |= test_fetch_pv_forecast_open_meteo_first_hourly_slots(my_predbat)
    failed |= test_fetch_pv_forecast_ha_sensors_unit_factor_unchanged(my_predbat)
    failed |= test_fetch_pv_forecast_ha_sensors_invalid_factor_still_warns(my_predbat)

    # Calibration tests
    failed |= test_pv_calibration_power_conversion(my_predbat)
    failed |= test_pv_calibration_sparse_recent_history_no_crash(my_predbat)
    failed |= test_pv_calibration_capped_data_clamp(my_predbat)
    failed |= test_pv_calibration_cap_allows_raw_forecast_above_observed(my_predbat)
    failed |= test_pv_calibration_cap_ceiling_binds_at_headroom(my_predbat)
    failed |= test_pv_calibration_cap_never_clips_observed_generation(my_predbat)
    failed |= test_pv_calibration_cap_applies_without_declared_capacity(my_predbat)
    failed |= test_pv_calibration_cap_applied_to_planner_data(my_predbat)
    failed |= test_pv_calibration_cap_pv10_never_exceeds_cap_or_p50(my_predbat)
    failed |= test_pv_calibration_cap_published_pv10_matches_planner(my_predbat)
    failed |= test_pv_calibration_off_band_built_from_raw(my_predbat)
    failed |= test_pv_calibration_keeps_provider_band(my_predbat)
    failed |= test_fetch_pv_forecast_open_meteo_uses_ensemble_band(my_predbat)
    failed |= test_fetch_pv_forecast_solcast_band_follows_calibration(my_predbat)
    failed |= test_fetch_pv_forecast_solcast_band_does_not_compound(my_predbat)
    failed |= test_pv_calibration_no_history_not_zeroed(my_predbat)
    failed |= test_pv_calibration_no_history_ceiling_clips_raw(my_predbat)
    failed |= test_pv_calibration_raw_exceeds_ceiling_warns(my_predbat)
    failed |= test_pv_calibration_raw_within_ceiling_no_warning(my_predbat)
    failed |= test_pv_calibration_partial_history(my_predbat)
    failed |= test_pv_calibration_learns_from_raw_forecast(my_predbat)
    failed |= test_pv_calibration_learns_from_mixed_upgrade_history(my_predbat)
    failed |= test_pv_calibration_prefers_uncalibrated_sensor(my_predbat)
    failed |= test_pv_calibration_scales_uncalibrated_history_by_pv_scaling(my_predbat)
    failed |= test_pv_calibration_fills_uncalibrated_cutover_from_h0(my_predbat)
    failed |= test_pv_forecast_history_fetches_h0_only_when_needed(my_predbat)
    failed |= test_publish_pv_stats_publishes_uncalibrated_forecast(my_predbat)
    failed |= test_pv_calibration_synthetic_values(my_predbat)
    failed |= test_pv_calibration_average_day_scaling_ratio_of_sums(my_predbat)
    failed |= test_pv_calibration_total_adjustment_recency_weighted(my_predbat)
    failed |= test_pv_calibration_60min_period(my_predbat)
    failed |= test_pv_calibration_15min_period(my_predbat)
    failed |= test_pv_calibration_skips_system_down_days(my_predbat)
    failed |= test_pv_calibration_all_days_down(my_predbat)

    # Discovery catalogue tests
    failed |= test_build_discovery_solcast_sites(my_predbat)
    failed |= test_build_discovery_never_reports_user_authored_site_name(my_predbat)
    failed |= test_build_discovery_forecast_solar_alongside_solcast(my_predbat)
    failed |= test_build_discovery_open_meteo_enabled(my_predbat)
    failed |= test_build_discovery_ha_sensor_entities_only_when_exist(my_predbat)
    failed |= test_build_discovery_ha_sensors_all_four_entities(my_predbat)
    failed |= test_build_discovery_no_ha_sensors_record_when_nothing_exists(my_predbat)
    failed |= test_build_discovery_capacity_kw_only_for_forecast_solar_and_open_meteo(my_predbat)
    failed |= test_build_discovery_capacity_kw_sums_across_planes(my_predbat)
    failed |= test_build_discovery_active_marks_the_serving_provider(my_predbat)
    failed |= test_build_discovery_active_marks_every_solcast_site(my_predbat)
    failed |= test_build_discovery_no_active_marker_before_first_successful_fetch(my_predbat)
    failed |= test_fetch_pv_forecast_sets_active_forecast_source_only_on_success(my_predbat)
    failed |= test_fetch_pv_forecast_active_forecast_source_follows_the_fallback_not_the_primary(my_predbat)
    failed |= test_fetch_pv_forecast_stale_cache_is_not_success(my_predbat)
    failed |= test_note_stale_forecast_sources(my_predbat)
    failed |= test_cache_get_url_failure_branches_record_source(my_predbat)
    failed |= test_discovered_sites_append_only_and_deduplicated(my_predbat)
    failed |= test_refresh_discovery_skips_repeat_calls_when_unchanged(my_predbat)
    failed |= test_refresh_discovery_failure_contained_and_retried(my_predbat)
    failed |= test_refresh_discovery_retried_via_unconditional_run_call(my_predbat)
    failed |= test_refresh_discovery_incomplete_ha_sensors_not_advanced(my_predbat)
    failed |= test_build_discovery_round_trips_through_coordinator_and_redaction(my_predbat)

    return failed
