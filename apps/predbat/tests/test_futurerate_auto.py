# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""
Tests for Agile tariff auto-detection and the futurerate_adjust_auto feature.

These tests cover detection of whether configured import/export entities are
on Agile tariffs, along with futurerate_adjust_auto behavior.

futurerate_adjust_auto: when True, auto-detects which of import/export rates
should be calibrated against actual Agile rates (as opposed to the manual
futurerate_adjust_import / futurerate_adjust_export flags).
"""

import contextlib
import io
import json
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
import tempfile

from futurerate import FutureRate
from const import TIME_FORMAT
from storage import StorageLocalFiles


# ---------------------------------------------------------------------------
# Shared mock infrastructure
# ---------------------------------------------------------------------------

NORDPOOL_URL = "https://dataportal-api.nordpoolgroup.com/api/DayAheadPrices?date=DATE&market=N2EX_DayAhead&deliveryArea=UK&currency=GBP"
IMPORT_ENTITY = "sensor.octopus_import"
EXPORT_ENTITY = "sensor.octopus_export"


class MockFutureRateBase:
    """Minimal base object that satisfies all FutureRate.__init__ delegations."""

    def __init__(self):
        self.args = {}
        self.log_messages = []
        self.plan_interval_minutes = 30
        now_utc = datetime.now(timezone.utc)
        self.midnight_utc = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
        self.midnight = self.midnight_utc.replace(tzinfo=None)
        self.forecast_days = 2
        self.minutes_now = 0
        self.forecast_plan_hours = 48
        self.futurerate_url_cache = {}
        self.components = None
        self._state_store = {}

    def log(self, message):
        """Store log messages for assertion."""
        self.log_messages.append(message)

    def record_status(self, message, debug=None, had_errors=False):
        """No-op status recorder."""

    def get_arg(self, arg, default=None, indirect=False):
        """Return value from args dict or the supplied default."""
        return self.args.get(arg, default)

    def set_arg(self, arg, value):
        """Helper to set args for tests."""
        self.args[arg] = value

    def time_abs_str(self, minutes):
        """Convert minutes-since-midnight to HH:MM string."""
        return "{:02d}:{:02d}".format(int(minutes / 60), int(minutes % 60))

    def get_state_wrapper(self, entity_id, default=None, attribute=None):
        """Mock state wrapper backed by _state_store dict."""
        if entity_id not in self._state_store:
            return default
        if attribute:
            return self._state_store[entity_id].get(attribute, default)
        return self._state_store[entity_id].get("state", default)

    def set_entity_attr(self, entity_id, attribute, value):
        """Helper to set entity attributes for tests."""
        if entity_id not in self._state_store:
            self._state_store[entity_id] = {}
        self._state_store[entity_id][attribute] = value


def _make_nordpool_data(base, hours=2):
    """Return a minimal multi-area entries payload for *hours* slots starting at midnight UTC."""
    entries = []
    for h in range(hours):
        t_start = base.midnight_utc + timedelta(hours=h)
        t_end = t_start + timedelta(hours=1)
        entries.append(
            {
                "deliveryStart": t_start.strftime(TIME_FORMAT),
                "deliveryEnd": t_end.strftime(TIME_FORMAT),
                "entryPerArea": {"UK": 50.0},
            }
        )
    return {"multiAreaEntries": entries}


def _make_future_rate(base):
    """Construct a FutureRate instance backed by base and configure a Nordpool URL."""
    base.args["futurerate_url"] = NORDPOOL_URL
    base.args["futurerate_peak_start"] = "00:00:00"
    base.args["futurerate_peak_end"] = "00:00:00"
    return FutureRate(base)


# ---------------------------------------------------------------------------
# Minimal storage-aware mock infrastructure
# ---------------------------------------------------------------------------


class _MockStorageComponent:
    """Wraps StorageLocalFiles so it looks like the real StorageComponent."""

    def __init__(self, directory):
        self._backend = StorageLocalFiles(directory, print)

    async def load(self, module, filename, format="yaml"):
        """Delegate load to backend."""
        return await self._backend.load(module, filename)

    async def save(self, module, filename, data, format="yaml", expiry=None):
        """Delegate save to backend."""
        return await self._backend.save(module, filename, data, format=format, expiry=expiry)


class _MockComponents:
    """Minimal Components stand-in that holds one 'storage' component."""

    def __init__(self, storage):
        self._storage = storage

    def get_component(self, name):
        """Return the storage component when requested by name."""
        return self._storage if name == "storage" else None


class MockFutureRateBaseWithStorage(MockFutureRateBase):
    """MockFutureRateBase extended with a real StorageLocalFiles backend."""

    def __init__(self, directory):
        super().__init__()
        storage = _MockStorageComponent(directory)
        self.components = _MockComponents(storage)


# ---------------------------------------------------------------------------
# import_export_is_agile() tests
# ---------------------------------------------------------------------------


def _test_import_is_agile_via_tariff(my_predbat):
    """Import entity reports 'AGILE-24-10-01' in the tariff attribute."""
    base = MockFutureRateBase()
    base.args["metric_octopus_import"] = IMPORT_ENTITY
    base.set_entity_attr(IMPORT_ENTITY, "tariff", "AGILE-24-10-01")
    future = _make_future_rate(base)

    import_agile, export_agile = future.import_export_is_agile()

    if not import_agile:
        print("ERROR: Expected import_agile=True when tariff contains 'agile', got False")
        return True
    if export_agile:
        print("ERROR: Expected export_agile=False, got True")
        return True
    return False


def _test_import_is_agile_via_tariff_code(my_predbat):
    """Import entity has no 'tariff' attribute but 'tariff_code' contains 'agile'."""
    base = MockFutureRateBase()
    base.args["metric_octopus_import"] = IMPORT_ENTITY
    # tariff attribute absent (returns None), tariff_code present
    base.set_entity_attr(IMPORT_ENTITY, "tariff_code", "E-1R-AGILE-24-10-01-A")
    future = _make_future_rate(base)

    import_agile, export_agile = future.import_export_is_agile()

    if not import_agile:
        print("ERROR: Expected import_agile=True via tariff_code fallback, got False")
        return True
    if export_agile:
        print("ERROR: Expected export_agile=False, got True")
        return True
    return False


def _test_export_is_agile(my_predbat):
    """Export entity reports an Agile tariff; import is non-Agile."""
    base = MockFutureRateBase()
    base.args["metric_octopus_import"] = IMPORT_ENTITY
    base.args["metric_octopus_export"] = EXPORT_ENTITY
    base.set_entity_attr(IMPORT_ENTITY, "tariff", "FLUX-IMPORT-23-02-14")
    base.set_entity_attr(EXPORT_ENTITY, "tariff", "AGILE-OUTGOING-BB-23-02-28")
    future = _make_future_rate(base)

    import_agile, export_agile = future.import_export_is_agile()

    if import_agile:
        print("ERROR: Expected import_agile=False for non-Agile tariff, got True")
        return True
    if not export_agile:
        print("ERROR: Expected export_agile=True, got False")
        return True
    return False


def _test_both_are_agile(my_predbat):
    """Both import and export have Agile tariffs."""
    base = MockFutureRateBase()
    base.args["metric_octopus_import"] = IMPORT_ENTITY
    base.args["metric_octopus_export"] = EXPORT_ENTITY
    base.set_entity_attr(IMPORT_ENTITY, "tariff", "AGILE-24-10-01")
    base.set_entity_attr(EXPORT_ENTITY, "tariff", "AGILE-OUTGOING-BB-23-02-28")
    future = _make_future_rate(base)

    import_agile, export_agile = future.import_export_is_agile()

    if not import_agile:
        print("ERROR: Expected import_agile=True, got False")
        return True
    if not export_agile:
        print("ERROR: Expected export_agile=True, got False")
        return True
    return False


def _test_non_agile_tariff(my_predbat):
    """Import has a non-Agile tariff (Flux); should return (False, False)."""
    base = MockFutureRateBase()
    base.args["metric_octopus_import"] = IMPORT_ENTITY
    base.set_entity_attr(IMPORT_ENTITY, "tariff", "FLUX-IMPORT-23-02-14")
    future = _make_future_rate(base)

    import_agile, export_agile = future.import_export_is_agile()

    if import_agile:
        print("ERROR: Expected import_agile=False for non-Agile tariff, got True")
        return True
    if export_agile:
        print("ERROR: Expected export_agile=False, got True")
        return True
    return False


def _test_no_entities_configured(my_predbat):
    """No Octopus entities configured; import_export_is_agile should return (False, False)."""
    base = MockFutureRateBase()
    future = _make_future_rate(base)

    import_agile, export_agile = future.import_export_is_agile()

    if import_agile:
        print("ERROR: Expected import_agile=False with no entity, got True")
        return True
    if export_agile:
        print("ERROR: Expected export_agile=False with no entity, got True")
        return True
    return False


def _test_tariff_case_insensitive(my_predbat):
    """Agile detection is case-insensitive (e.g. 'Agile-24-10-01' in mixed case)."""
    base = MockFutureRateBase()
    base.args["metric_octopus_import"] = IMPORT_ENTITY
    base.set_entity_attr(IMPORT_ENTITY, "tariff", "Agile-24-10-01")
    future = _make_future_rate(base)

    import_agile, export_agile = future.import_export_is_agile()

    if not import_agile:
        print("ERROR: Expected import_agile=True for mixed-case 'Agile' tariff, got False")
        return True
    return False


# ---------------------------------------------------------------------------
# futurerate_analysis() futurerate_auto tests (no network calls)
# ---------------------------------------------------------------------------


def _test_futurerate_auto_no_url(my_predbat):
    """When futurerate_url is not set, analysis returns empty regardless of auto flag."""
    base = MockFutureRateBase()
    base.args.pop("futurerate_url", None)
    base.args["futurerate_auto"] = True
    future = FutureRate(base)

    rate_import, rate_export = future.futurerate_analysis({}, {})

    if rate_import or rate_export:
        print("ERROR: Expected empty dicts when no URL is configured")
        return True
    return False


def _test_futurerate_auto_disabled_proceeds(my_predbat):
    """futurerate_adjust_auto=False with a manual flag set: calls futurerate_analysis_new."""
    base = MockFutureRateBase()
    base.args["futurerate_adjust_auto"] = False
    base.args["futurerate_adjust_import"] = True
    future = _make_future_rate(base)

    sentinel = ({"key": 1}, {"key": 2})
    with patch.object(future, "futurerate_analysis_new", return_value=sentinel) as mock_new:
        result = future.futurerate_analysis({}, {})
        if not mock_new.called:
            print("ERROR: Expected futurerate_analysis_new to be called when futurerate_adjust_auto=False")
            return True
        if result != sentinel:
            print("ERROR: Expected sentinel result, got {}".format(result))
            return True
    return False


def _test_futurerate_auto_no_agile_returns_empty(my_predbat):
    """futurerate_adjust_auto=True + no Agile detected → return ({}, {}) without hitting the API."""
    base = MockFutureRateBase()
    base.args["futurerate_adjust_auto"] = True
    future = _make_future_rate(base)

    # No entities configured -> import_export_is_agile returns (False, False)
    with patch.object(future, "futurerate_analysis_new") as mock_new:
        rate_import, rate_export = future.futurerate_analysis({}, {})
        if mock_new.called:
            print("ERROR: futurerate_analysis_new should not be called when no Agile detected")
            return True
        if rate_import or rate_export:
            print("ERROR: Expected empty dicts when no Agile detected and futurerate_adjust_auto=True")
            return True
    return False


def _test_futurerate_auto_import_agile_proceeds(my_predbat):
    """futurerate_adjust_auto=True + import is Agile → calls futurerate_analysis_new."""
    base = MockFutureRateBase()
    base.args["futurerate_adjust_auto"] = True
    base.args["metric_octopus_import"] = IMPORT_ENTITY
    base.set_entity_attr(IMPORT_ENTITY, "tariff", "AGILE-24-10-01")
    future = _make_future_rate(base)

    sentinel = ({"minute": 100}, {})
    with patch.object(future, "futurerate_analysis_new", return_value=sentinel) as mock_new:
        result = future.futurerate_analysis({}, {})
        if not mock_new.called:
            print("ERROR: Expected futurerate_analysis_new to be called when import is Agile")
            return True
        if result != sentinel:
            print("ERROR: Expected sentinel result, got {}".format(result))
            return True
    return False


def _test_futurerate_auto_export_agile_proceeds(my_predbat):
    """futurerate_adjust_auto=True + only export is Agile → calls futurerate_analysis_new."""
    base = MockFutureRateBase()
    base.args["futurerate_adjust_auto"] = True
    base.args["metric_octopus_export"] = EXPORT_ENTITY
    base.set_entity_attr(EXPORT_ENTITY, "tariff", "AGILE-OUTGOING-BB-23-02-28")
    future = _make_future_rate(base)

    sentinel = ({}, {"minute": 200})
    with patch.object(future, "futurerate_analysis_new", return_value=sentinel) as mock_new:
        result = future.futurerate_analysis({}, {})
        if not mock_new.called:
            print("ERROR: Expected futurerate_analysis_new to be called when export is Agile")
            return True
        if result != sentinel:
            print("ERROR: Expected sentinel result, got {}".format(result))
            return True
    return False


# ---------------------------------------------------------------------------
# futurerate_adjust_auto tests (exercises futurerate_analysis_new internals)
# ---------------------------------------------------------------------------


def _test_futurerate_adjust_auto_import_agile_calibrates_import(my_predbat):
    """futurerate_adjust_auto=True + import Agile → calibrate import with real rates."""
    base = MockFutureRateBase()
    base.args["futurerate_adjust_auto"] = True
    base.args["futurerate_adjust_import"] = False
    base.args["futurerate_adjust_export"] = False
    base.args["metric_octopus_import"] = IMPORT_ENTITY
    base.set_entity_attr(IMPORT_ENTITY, "tariff", "AGILE-24-10-01")
    future = _make_future_rate(base)

    # Mock download to return minimal valid Nordpool data
    mock_data = _make_nordpool_data(base, hours=2)
    future.download_futurerate_data = lambda url: mock_data

    # Capture futurerate_calibrate calls
    calibrate_calls = []

    def mock_calibrate(real_mdata, mdata, is_import, peak_start_minutes, peak_end_minutes):
        calibrate_calls.append({"real_mdata": real_mdata, "is_import": is_import})
        return mdata

    future.futurerate_calibrate = mock_calibrate

    real_import_rates = {0: 15.0, 30: 16.0}
    real_export_rates = {0: 5.0, 30: 5.5}
    future.futurerate_analysis_new(NORDPOOL_URL, real_import_rates, real_export_rates)

    import_call = next((c for c in calibrate_calls if c["is_import"]), None)
    if import_call is None:
        print("ERROR: futurerate_calibrate not called for import")
        return True
    if import_call["real_mdata"] != real_import_rates:
        print("ERROR: Expected real import rates to be passed to calibrate when adjust_auto and import is Agile, got {}".format(import_call["real_mdata"]))
        return True

    export_call = next((c for c in calibrate_calls if not c["is_import"]), None)
    if export_call is None:
        print("ERROR: futurerate_calibrate not called for export")
        return True
    if export_call["real_mdata"] != {}:
        print("ERROR: Expected empty dict for export calibrate when export is not Agile, got {}".format(export_call["real_mdata"]))
        return True

    return False


def _test_futurerate_adjust_auto_export_agile_calibrates_export(my_predbat):
    """futurerate_adjust_auto=True + export Agile → calibrate export with real rates."""
    base = MockFutureRateBase()
    base.args["futurerate_adjust_auto"] = True
    base.args["futurerate_adjust_import"] = False
    base.args["futurerate_adjust_export"] = False
    base.args["metric_octopus_export"] = EXPORT_ENTITY
    base.set_entity_attr(EXPORT_ENTITY, "tariff", "AGILE-OUTGOING-BB-23-02-28")
    future = _make_future_rate(base)

    mock_data = _make_nordpool_data(base, hours=2)
    future.download_futurerate_data = lambda url: mock_data

    calibrate_calls = []

    def mock_calibrate(real_mdata, mdata, is_import, peak_start_minutes, peak_end_minutes):
        calibrate_calls.append({"real_mdata": real_mdata, "is_import": is_import})
        return mdata

    future.futurerate_calibrate = mock_calibrate

    real_import_rates = {0: 15.0}
    real_export_rates = {0: 5.0}
    future.futurerate_analysis_new(NORDPOOL_URL, real_import_rates, real_export_rates)

    import_call = next((c for c in calibrate_calls if c["is_import"]), None)
    if import_call is None:
        print("ERROR: futurerate_calibrate not called for import")
        return True
    if import_call["real_mdata"] != {}:
        print("ERROR: Expected empty dict for import calibrate when import is not Agile, got {}".format(import_call["real_mdata"]))
        return True

    export_call = next((c for c in calibrate_calls if not c["is_import"]), None)
    if export_call is None:
        print("ERROR: futurerate_calibrate not called for export")
        return True
    if export_call["real_mdata"] != real_export_rates:
        print("ERROR: Expected real export rates to be passed to calibrate, got {}".format(export_call["real_mdata"]))
        return True

    return False


def _test_futurerate_adjust_auto_disabled_uses_manual_flags(my_predbat):
    """futurerate_adjust_auto=False → manual futurerate_adjust_import/export flags respected."""
    base = MockFutureRateBase()
    base.args["futurerate_adjust_auto"] = False
    base.args["futurerate_adjust_import"] = True
    base.args["futurerate_adjust_export"] = False
    future = _make_future_rate(base)

    mock_data = _make_nordpool_data(base, hours=2)
    future.download_futurerate_data = lambda url: mock_data

    calibrate_calls = []

    def mock_calibrate(real_mdata, mdata, is_import, peak_start_minutes, peak_end_minutes):
        calibrate_calls.append({"real_mdata": real_mdata, "is_import": is_import})
        return mdata

    future.futurerate_calibrate = mock_calibrate

    real_import_rates = {0: 15.0}
    real_export_rates = {0: 5.0}
    future.futurerate_analysis_new(NORDPOOL_URL, real_import_rates, real_export_rates)

    import_call = next((c for c in calibrate_calls if c["is_import"]), None)
    if import_call is None:
        print("ERROR: futurerate_calibrate not called for import")
        return True
    if import_call["real_mdata"] != real_import_rates:
        print("ERROR: expected real import rates for manual adjust_import=True, got {}".format(import_call["real_mdata"]))
        return True

    export_call = next((c for c in calibrate_calls if not c["is_import"]), None)
    if export_call is None:
        print("ERROR: futurerate_calibrate not called for export")
        return True
    if export_call["real_mdata"] != {}:
        print("ERROR: expected empty dict for manual adjust_export=False, got {}".format(export_call["real_mdata"]))
        return True

    return False


def _test_futurerate_adjust_auto_logs_detected_flags(my_predbat):
    """futurerate_adjust_auto=True logs which of import/export was detected as Agile."""
    base = MockFutureRateBase()
    base.args["futurerate_adjust_auto"] = True
    base.args["metric_octopus_import"] = IMPORT_ENTITY
    base.args["metric_octopus_export"] = EXPORT_ENTITY
    base.set_entity_attr(IMPORT_ENTITY, "tariff", "AGILE-24-10-01")
    base.set_entity_attr(EXPORT_ENTITY, "tariff", "FLUX-EXPORT")
    future = _make_future_rate(base)

    mock_data = _make_nordpool_data(base, hours=2)
    future.download_futurerate_data = lambda url: mock_data
    future.futurerate_calibrate = lambda real, mdata, is_import, **kw: mdata

    future.futurerate_analysis_new(NORDPOOL_URL, {}, {})

    auto_log = next((m for m in base.log_messages if "agile" in m.lower() and ("true" in m.lower() or "false" in m.lower())), None)
    if auto_log is None:
        print("ERROR: Expected a log message reporting Agile detection for futurerate_adjust_auto, got: {}".format(base.log_messages))
        return True
    return False


def _test_storage_cache_loaded_on_init(my_predbat):
    """FutureRate.__init__ loads a previously saved cache from storage."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Pre-populate storage with a cache entry
        pre_base = MockFutureRateBaseWithStorage(tmpdir)
        pre_future = _make_future_rate(pre_base)
        test_url = "https://example.com/nordpool"
        test_data = {"multiAreaEntries": [{"key": "value"}]}
        pre_future.futurerate_url_cache[test_url] = {
            "stamp": datetime.now(),
            "data": test_data,
        }
        from ha import run_async
        run_async(pre_base.components.get_component("storage").save("futurerate", "url_cache", pre_future.futurerate_url_cache, format="yaml", expiry=None))

        # Now construct a fresh FutureRate against the same storage directory
        fresh_base = MockFutureRateBaseWithStorage(tmpdir)
        fresh_future = _make_future_rate(fresh_base)

        if test_url not in fresh_future.futurerate_url_cache:
            print("ERROR: Expected cache key '{}' to be loaded from storage, got: {}".format(test_url, list(fresh_future.futurerate_url_cache.keys())))
            return True
        if fresh_future.futurerate_url_cache[test_url]["data"] != test_data:
            print("ERROR: Cache data mismatch: {}".format(fresh_future.futurerate_url_cache[test_url]["data"]))
            return True
    return False


def _test_storage_cache_saved_on_download(my_predbat):
    """download_futurerate_data saves the updated cache to storage after a successful fetch."""
    with tempfile.TemporaryDirectory() as tmpdir:
        base = MockFutureRateBaseWithStorage(tmpdir)
        future = _make_future_rate(base)

        test_url = "https://example.com/nordpool2"
        test_data = {"multiAreaEntries": [{"deliveryStart": "2026-05-10T00:00:00Z"}]}

        # Patch the real HTTP call
        with patch.object(future, "download_futurerate_data_func", return_value=test_data):
            future.download_futurerate_data(test_url)

        # Reload from storage in a fresh instance
        from ha import run_async
        reloaded = run_async(base.components.get_component("storage").load("futurerate", "url_cache", format="yaml"))

        if not isinstance(reloaded, dict):
            print("ERROR: Expected dict reloaded from storage, got: {}".format(type(reloaded)))
            return True
        if test_url not in reloaded:
            print("ERROR: Expected saved key '{}' in reloaded cache, got: {}".format(test_url, list(reloaded.keys())))
            return True
        if reloaded[test_url]["data"] != test_data:
            print("ERROR: Reloaded data mismatch: {}".format(reloaded[test_url]["data"]))
            return True
    return False


# ---------------------------------------------------------------------------
# Download, cache and analysis-failure paths (no network calls)
# ---------------------------------------------------------------------------


class _FakeHttpResponse:
    """Stand-in for the response http_get returns: a status code plus a text body and/or a parsed JSON body."""

    def __init__(self, status_code=200, text="", json_result=None, json_raises=False):
        self.status_code = status_code
        self.text = text
        self._json_result = json_result
        self._json_raises = json_raises

    def json(self):
        """Mimic requests' Response.json(): raise on an unparseable body, return the parsed object otherwise."""
        if self._json_raises:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return self._json_result


class _FixedDatetime:
    """Stand-in for datetime.datetime inside futurerate: now() returns a fixed local time, so the
    cache-age heuristics - which compare against the wall clock - can be tested at a chosen time of
    day instead of whenever the suite happens to run."""

    fixed = None

    @classmethod
    def now(cls, tz=None):
        """Return the fixed instant the test set."""
        return cls.fixed

    strptime = staticmethod(datetime.strptime)
    fromisoformat = staticmethod(datetime.fromisoformat)


def _test_export_tariff_code_fallback(my_predbat):
    """An export entity with no 'tariff' attribute falls back to its tariff_code for Agile detection."""
    base = MockFutureRateBase()
    base.args["metric_octopus_export"] = EXPORT_ENTITY
    base.set_entity_attr(EXPORT_ENTITY, "tariff_code", "E-1R-AGILE-OUTGOING-19-05-13-N")
    future = _make_future_rate(base)

    import_agile, export_agile = future.import_export_is_agile()

    if import_agile:
        print("ERROR: import should not be agile when no import entity is configured")
        return True
    if not export_agile:
        print("ERROR: expected export_agile=True via the tariff_code fallback")
        return True
    return False


def _run_futurerate_analysis_with_peak(peak_start, peak_end):
    """Run futurerate_analysis_new over a full day of Nord Pool data with a given peak window and
    no real rates, so calibration falls back to its defaults (multiply 2.2, add_peak 12.0)."""
    base = MockFutureRateBase()
    base.args["futurerate_adjust_import"] = True
    base.args["futurerate_adjust_export"] = False
    future = _make_future_rate(base)
    future.base.args["futurerate_peak_start"] = peak_start
    future.base.args["futurerate_peak_end"] = peak_end
    future.download_futurerate_data = lambda url: _make_nordpool_data(base, hours=24)
    rate_import, _ = future.futurerate_analysis_new(NORDPOOL_URL, {}, {})
    return rate_import


def _test_peak_window_wraps_past_midnight(my_predbat):
    """A peak window that ends before it starts (23:00 -> 01:00) wraps past midnight: the calibrated
    peak surcharge lands on the 23:00-24:00 minutes instead of on an empty window."""
    wrapped = _run_futurerate_analysis_with_peak("23:00:00", "01:00:00")
    empty = _run_futurerate_analysis_with_peak("00:00:00", "00:00:00")
    differing = [minute for minute in wrapped if minute in empty and wrapped[minute] != empty[minute]]
    if not differing:
        print("ERROR: the wrapped peak window changed nothing - expected the 23:00-01:00 surcharge")
        return True
    for minute in differing:
        if minute % (24 * 60) < 23 * 60:
            print("ERROR: minute {} outside the 23:00-01:00 window was calibrated differently".format(minute))
            return True
        if abs((wrapped[minute] - empty[minute]) - 12.0) > 0.005:
            print("ERROR: minute {} differs by {}, expected the 12.0 peak surcharge".format(minute, wrapped[minute] - empty[minute]))
            return True
    return False


def _test_nordpool_old_url_warns(my_predbat):
    """A futurerate_url without a DATE placeholder is the old format: warn and return empty rates."""
    base = MockFutureRateBase()
    base.args["futurerate_url"] = "https://example.com/day-ahead-prices"
    future = FutureRate(base)

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        rate_import, rate_export = future.futurerate_analysis_nordpool({}, {})

    if rate_import or rate_export:
        print("ERROR: the old URL format should give empty rates, got {} {}".format(rate_import, rate_export))
        return True
    if "Old futurerate URL" not in buffer.getvalue():
        print("ERROR: expected the old-URL warning on stdout, got {!r}".format(buffer.getvalue()))
        return True
    return False


def _test_download_failure_with_empty_cache_raises(my_predbat):
    """Three failed downloads with an empty cache raise ValueError; futurerate_analysis_new turns
    that into empty rates instead of propagating."""
    base = MockFutureRateBase()
    base.args["futurerate_adjust_import"] = True
    future = _make_future_rate(base)

    with patch("futurerate.http_get", side_effect=Exception("boom")):
        try:
            future.download_futurerate_data(NORDPOOL_URL)
            print("ERROR: expected ValueError when every download fails and the cache is empty")
            return True
        except ValueError:
            pass
        rate_import, rate_export = future.futurerate_analysis_new(NORDPOOL_URL, {}, {})

    if rate_import or rate_export:
        print("ERROR: expected empty rates when the download raises")
        return True
    return False


def _test_download_cache_age_forces_refresh(my_predbat):
    """The cache heuristics treat an entry older than the rules allow as stale: during the
    09:30-11:00 refresh window once it is 30 minutes old, and once it is over 12 hours old - and a
    stale entry that cannot be refreshed falls back to the stale data itself. The clock is fixed, so
    the check does not depend on when the suite runs."""
    url = "https://example.com/nordpool-age"
    fresh_payload = {"multiAreaEntries": [{"deliveryStart": "2026-10-25T00:00:00+00:00", "deliveryEnd": "2026-10-25T01:00:00+00:00", "entryPerArea": {"UK": 50.0}}]}
    calls = []

    def fake_http_get(requested_url, timeout=None):
        calls.append(requested_url)
        return _FakeHttpResponse(status_code=200, text=json.dumps(fresh_payload))

    # In the 09:30-11:00 window, an entry older than 30 minutes forces a re-download
    _FixedDatetime.fixed = datetime(2026, 10, 25, 10, 0)
    base = MockFutureRateBase()
    future = _make_future_rate(base)
    future.futurerate_url_cache[url] = {"stamp": datetime(2026, 10, 25, 9, 0), "data": {"old": True}}
    with patch("futurerate.http_get", fake_http_get), patch("futurerate.datetime", _FixedDatetime):
        pdata = future.download_futurerate_data(url)
    if pdata != fresh_payload or len(calls) != 1:
        print("ERROR: the 09:30-11:00 window with a 30-minute-old entry should re-download, got calls={} pdata={}".format(calls, pdata))
        return True
    if future.futurerate_url_cache[url]["stamp"] != _FixedDatetime.fixed:
        print("ERROR: the cache stamp was not refreshed: {}".format(future.futurerate_url_cache[url]["stamp"]))
        return True

    # Outside the window, an entry over 12 hours old is treated as stale: the retries run, and when
    # they all fail the stale entry itself is what comes back rather than an error
    _FixedDatetime.fixed = datetime(2026, 10, 25, 23, 0)
    base = MockFutureRateBase()
    future = _make_future_rate(base)
    future.futurerate_url_cache[url] = {"stamp": datetime(2026, 10, 25, 10, 0), "data": {"old": True}}
    calls.clear()
    with patch("futurerate.http_get", side_effect=Exception("boom")), patch("futurerate.datetime", _FixedDatetime):
        pdata = future.download_futurerate_data(url)
    if pdata != {"old": True}:
        print("ERROR: a 13-hour-old entry should fall back to the stale cache, got {}".format(pdata))
        return True

    # Outside the window, a recent entry is returned from cache without any download
    _FixedDatetime.fixed = datetime(2026, 10, 25, 14, 0)
    base = MockFutureRateBase()
    future = _make_future_rate(base)
    future.futurerate_url_cache[url] = {"stamp": datetime(2026, 10, 25, 13, 0), "data": {"old": True}}
    calls.clear()
    with patch("futurerate.http_get", fake_http_get), patch("futurerate.datetime", _FixedDatetime):
        pdata = future.download_futurerate_data(url)
    if calls:
        print("ERROR: a fresh entry should be served from cache without downloading, got calls={}".format(calls))
        return True
    if pdata != {"old": True}:
        print("ERROR: expected the cached entry back, got {}".format(pdata))
        return True
    return False


def _test_clean_futurerate_cache_removes_yesterday(my_predbat):
    """clean_futurerate_cache drops entries stamped before today's midnight and keeps today's."""
    base = MockFutureRateBase()
    future = _make_future_rate(base)
    today = datetime.now()
    future.futurerate_url_cache["https://example.com/today"] = {"stamp": today, "data": {"new": True}}
    future.futurerate_url_cache["https://example.com/yesterday"] = {"stamp": today - timedelta(days=2), "data": {"old": True}}

    future.clean_futurerate_cache()

    if "https://example.com/yesterday" in future.futurerate_url_cache:
        print("ERROR: yesterday's cache entry should have been removed")
        return True
    if "https://example.com/today" not in future.futurerate_url_cache:
        print("ERROR: today's cache entry should have been kept")
        return True
    return False


def _test_download_futurerate_data_func_status_paths(my_predbat):
    """download_futurerate_data_func maps HTTP outcomes: 204 means 'empty', a failed or unparseable
    response is logged and recorded as an error and gives {}, a good 200 returns the parsed payload."""
    base = MockFutureRateBase()
    statuses = []
    # FutureRate binds base.record_status at construction, so replace it before building
    base.record_status = lambda message, debug=None, had_errors=False: statuses.append(had_errors)
    future = _make_future_rate(base)

    with patch("futurerate.http_get", lambda requested_url, timeout=None: _FakeHttpResponse(status_code=204)):
        if future.download_futurerate_data_func("https://example.com/x") != "empty":
            print("ERROR: 204 should give 'empty'")
            return True

    with patch("futurerate.http_get", lambda requested_url, timeout=None: _FakeHttpResponse(status_code=404)):
        statuses.clear()
        if future.download_futurerate_data_func("https://example.com/x") != {}:
            print("ERROR: 404 should give empty rates")
            return True
        if statuses != [True]:
            print("ERROR: 404 should record an error status, got {}".format(statuses))
            return True

    with patch("futurerate.http_get", lambda requested_url, timeout=None: _FakeHttpResponse(status_code=200, text="not json")):
        statuses.clear()
        if future.download_futurerate_data_func("https://example.com/x") != {}:
            print("ERROR: invalid JSON should give empty rates")
            return True
        if statuses != [True]:
            print("ERROR: invalid JSON should record an error status, got {}".format(statuses))
            return True

    payload = {"multiAreaEntries": []}
    with patch("futurerate.http_get", lambda requested_url, timeout=None: _FakeHttpResponse(status_code=200, text=json.dumps(payload))):
        if future.download_futurerate_data_func("https://example.com/x") != payload:
            print("ERROR: 200 with valid JSON should return the payload")
            return True
    return False


def _test_futurerate_analysis_new_day0_empty(my_predbat):
    """A 204 on the first day ('empty' prices) gives empty rates and a warning, not a crash."""
    base = MockFutureRateBase()
    future = _make_future_rate(base)

    with patch("futurerate.http_get", lambda requested_url, timeout=None: _FakeHttpResponse(status_code=204)):
        rate_import, rate_export = future.futurerate_analysis_new(NORDPOOL_URL, {}, {})

    if rate_import or rate_export:
        print("ERROR: expected empty rates for a 204 day, got {} {}".format(rate_import, rate_export))
        return True
    if not any("no data" in message for message in base.log_messages):
        print("ERROR: expected a 'no data' warning, got {}".format(base.log_messages))
        return True
    return False


def _test_futurerate_analysis_new_missing_multiareaentries(my_predbat):
    """A payload with no multiAreaEntries is reported and gives empty rates rather than a KeyError."""
    base = MockFutureRateBase()
    future = _make_future_rate(base)

    with patch("futurerate.http_get", lambda requested_url, timeout=None: _FakeHttpResponse(status_code=200, text=json.dumps({"foo": 1}))):
        rate_import, rate_export = future.futurerate_analysis_new(NORDPOOL_URL, {}, {})

    if rate_import or rate_export:
        print("ERROR: expected empty rates without multiAreaEntries, got {} {}".format(rate_import, rate_export))
        return True
    if not any("no multiAreaEntries" in message for message in base.log_messages):
        print("ERROR: expected a 'no multiAreaEntries' warning, got {}".format(base.log_messages))
        return True
    return False


# ---------------------------------------------------------------------------
# Main test runner
# ---------------------------------------------------------------------------

_SUBTESTS = [
    ("import_is_agile_via_tariff", _test_import_is_agile_via_tariff),
    ("import_is_agile_via_tariff_code", _test_import_is_agile_via_tariff_code),
    ("export_is_agile", _test_export_is_agile),
    ("both_are_agile", _test_both_are_agile),
    ("non_agile_tariff", _test_non_agile_tariff),
    ("no_entities_configured", _test_no_entities_configured),
    ("tariff_case_insensitive", _test_tariff_case_insensitive),
    ("futurerate_auto_no_url", _test_futurerate_auto_no_url),
    ("futurerate_auto_disabled_proceeds", _test_futurerate_auto_disabled_proceeds),
    ("futurerate_auto_no_agile_returns_empty", _test_futurerate_auto_no_agile_returns_empty),
    ("futurerate_auto_import_agile_proceeds", _test_futurerate_auto_import_agile_proceeds),
    ("futurerate_auto_export_agile_proceeds", _test_futurerate_auto_export_agile_proceeds),
    ("futurerate_adjust_auto_import_agile_calibrates_import", _test_futurerate_adjust_auto_import_agile_calibrates_import),
    ("futurerate_adjust_auto_export_agile_calibrates_export", _test_futurerate_adjust_auto_export_agile_calibrates_export),
    ("futurerate_adjust_auto_disabled_uses_manual_flags", _test_futurerate_adjust_auto_disabled_uses_manual_flags),
    ("futurerate_adjust_auto_logs_detected_flags", _test_futurerate_adjust_auto_logs_detected_flags),
    ("storage_cache_loaded_on_init", _test_storage_cache_loaded_on_init),
    ("storage_cache_saved_on_download", _test_storage_cache_saved_on_download),
    ("export_tariff_code_fallback", _test_export_tariff_code_fallback),
    ("peak_window_wraps_past_midnight", _test_peak_window_wraps_past_midnight),
    ("nordpool_old_url_warns", _test_nordpool_old_url_warns),
    ("download_failure_with_empty_cache_raises", _test_download_failure_with_empty_cache_raises),
    ("download_cache_age_forces_refresh", _test_download_cache_age_forces_refresh),
    ("clean_futurerate_cache_removes_yesterday", _test_clean_futurerate_cache_removes_yesterday),
    ("download_futurerate_data_func_status_paths", _test_download_futurerate_data_func_status_paths),
    ("futurerate_analysis_new_day0_empty", _test_futurerate_analysis_new_day0_empty),
    ("futurerate_analysis_new_missing_multiareaentries", _test_futurerate_analysis_new_missing_multiareaentries),
]


def test_futurerate_auto(my_predbat=None):
    """Run all futurerate_auto / futurerate_adjust_auto unit tests."""
    print("**** Running futurerate_auto tests ****")
    failed = False
    for name, fn in _SUBTESTS:
        result = fn(my_predbat)
        if result:
            print("  FAIL: {}".format(name))
            failed = True
        else:
            print("  PASS: {}".format(name))
    return failed
