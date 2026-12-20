# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long

"""Tests for the annual prediction load profile sources."""

import base64
import calendar
from datetime import date

from annual_load import LoadProfileSource, OctopusConsumptionLoadProfile, SyntheticLoadProfile, build_load_forecast, parse_consumption_results, tilt_shape
from annual_profiles import DAY_BAND_SLOTS, NIGHT_BAND_SLOTS, half_hour_shape
from tests.test_infra import run_async, create_aiohttp_mock_response, create_aiohttp_mock_session


class FakeAnnualStorage:
    """Minimal in-memory storage stub with async save/load, used to prove nothing is cached on a truncated download."""

    def __init__(self):
        """Start with an empty in-memory store and no recorded saves."""
        self.store = {}
        self.saved = False

    async def load(self, namespace, key):
        """Return the previously saved value for a key, or None if nothing was saved."""
        return self.store.get((namespace, key))

    async def save(self, namespace, key, value, format="json"):
        """Record that a save happened and remember the value under the given key."""
        self.saved = True
        self.store[(namespace, key)] = value


def test_annual_load(my_predbat):
    """Verify the synthetic load profile preserves totals and tilts correctly."""
    failed = False
    print("**** Testing annual_load ****")

    print("Test: tilt_shape preserves the daily total exactly")
    base = half_hour_shape()
    for direction in ["night", "day", "flat"]:
        tilted = tilt_shape(base, direction)
        total = sum(tilted)
        if abs(total - 1.0) > 1e-9:
            print("  ERROR: tilt '{}' changed the total to {}".format(direction, total))
            failed = True
        if any(value < 0 for value in tilted):
            print("  ERROR: tilt '{}' produced a negative slot".format(direction))
            failed = True

    print("Test: tilt 'night' moves energy into the night band")
    night_tilted = tilt_shape(base, "night")
    base_night = sum(base[slot] for slot in NIGHT_BAND_SLOTS)
    tilted_night = sum(night_tilted[slot] for slot in NIGHT_BAND_SLOTS)
    if tilted_night <= base_night:
        print("  ERROR: night tilt should raise the night band from {} to more, got {}".format(base_night, tilted_night))
        failed = True

    print("Test: tilt 'day' moves energy into the day band")
    day_tilted = tilt_shape(base, "day")
    base_day = sum(base[slot] for slot in DAY_BAND_SLOTS)
    tilted_day = sum(day_tilted[slot] for slot in DAY_BAND_SLOTS)
    if tilted_day <= base_day:
        print("  ERROR: day tilt should raise the day band from {} to more, got {}".format(base_day, tilted_day))
        failed = True

    print("Test: tilt 'flat' is a no-op")
    flat_tilted = tilt_shape(base, "flat")
    if flat_tilted != base:
        print("  ERROR: flat tilt should leave the shape unchanged")
        failed = True

    print("Test: the twelve monthly totals sum to annual_kwh")
    annual_kwh = 3800.0
    source = SyntheticLoadProfile(annual_kwh=annual_kwh, shape="flat", year=2025)
    year_total = 0.0
    for month in range(1, 13):
        days_in_month = calendar.monthrange(2025, month)[1]
        month_total = sum(source.daily_kwh(date(2025, month, day)) for day in range(1, days_in_month + 1))
        year_total += month_total
    if abs(year_total - annual_kwh) > 1e-6:
        print("  ERROR: twelve months summed to {}, expected {}".format(year_total, annual_kwh))
        failed = True

    print("Test: January daily consumption exceeds July")
    january = source.daily_kwh(date(2025, 1, 15))
    july = source.daily_kwh(date(2025, 7, 15))
    if january <= july:
        print("  ERROR: January daily {} should exceed July daily {}".format(january, july))
        failed = True

    print("Test: minute_profile has 1440 entries summing to the day's kWh")
    day = date(2025, 3, 10)
    profile = source.minute_profile(day)
    if len(profile) != 1440:
        print("  ERROR: expected 1440 minutes, got {}".format(len(profile)))
        failed = True
    if abs(sum(profile) - source.daily_kwh(day)) > 1e-9:
        print("  ERROR: minute profile sums to {}, expected {}".format(sum(profile), source.daily_kwh(day)))
        failed = True

    print("Test: build_load_forecast produces a cumulative series Predbat can difference")
    forecast = build_load_forecast(source, date(2025, 3, 10), 2)
    if forecast.get(0) != 0.0:
        print("  ERROR: cumulative series must start at 0, got {}".format(forecast.get(0)))
        failed = True
    if 2 * 1440 not in forecast:
        print("  ERROR: cumulative series must include the final boundary minute {}".format(2 * 1440))
        failed = True
    for minute in range(1, 2 * 1440 + 1):
        if forecast[minute] < forecast[minute - 1] - 1e-12:
            print("  ERROR: cumulative series decreased at minute {}".format(minute))
            failed = True
            break
    expected_two_days = source.daily_kwh(date(2025, 3, 10)) + source.daily_kwh(date(2025, 3, 11))
    if abs(forecast[2 * 1440] - expected_two_days) > 1e-9:
        print("  ERROR: two-day total {} expected {}".format(forecast[2 * 1440], expected_two_days))
        failed = True

    print("Test: differencing the cumulative series recovers the per-minute profile")
    first_minute = forecast[1] - forecast[0]
    if abs(first_minute - profile[0]) > 1e-12:
        print("  ERROR: differenced minute 0 gave {}, expected {}".format(first_minute, profile[0]))
        failed = True

    print("Test: a zero annual figure produces a zero profile rather than dividing by zero")
    zero_source = SyntheticLoadProfile(annual_kwh=0.0, shape="flat", year=2025)
    if sum(zero_source.minute_profile(day)) != 0.0:
        print("  ERROR: zero annual kWh should give a zero profile")
        failed = True

    return failed


def test_annual_load_octopus(my_predbat):
    """Verify Octopus consumption parsing and its fallback behaviour."""
    failed = False
    print("**** Testing annual_load Octopus source ****")

    print("Test: parse_consumption_results maps half-hourly readings onto dates")
    results = []
    for slot in range(48):
        hour = slot // 2
        minute = 30 * (slot % 2)
        results.append(
            {
                "consumption": 0.25,
                "interval_start": "2025-03-10T{:02d}:{:02d}:00Z".format(hour, minute),
                "interval_end": "2025-03-10T{:02d}:{:02d}:00Z".format(hour, minute),
            }
        )
    parsed = parse_consumption_results(results)
    target = date(2025, 3, 10)
    if target not in parsed:
        print("  ERROR: expected {} in parsed output, got {}".format(target, list(parsed.keys())))
        failed = True
    elif len(parsed[target]) != 48:
        print("  ERROR: expected 48 slots, got {}".format(len(parsed[target])))
        failed = True
    elif abs(sum(parsed[target]) - 12.0) > 1e-9:
        print("  ERROR: expected 12.0 kWh for the day, got {}".format(sum(parsed[target])))
        failed = True

    print("Test: a partial day is reported as missing rather than silently understated")
    partial = parse_consumption_results(results[:20])
    if date(2025, 3, 10) in partial:
        print("  ERROR: a day with only 20 of 48 slots must not be returned as complete")
        failed = True

    print("Test: minute_profile falls back to the synthetic source for a missing day")
    fallback = SyntheticLoadProfile(annual_kwh=3800.0, shape="flat", year=2025)
    source = OctopusConsumptionLoadProfile(api_key="x", account_id="A-1", log=print, fallback=fallback)
    source.consumption = parse_consumption_results(results)

    present = source.minute_profile(date(2025, 3, 10))
    if abs(sum(present) - 12.0) > 1e-9:
        print("  ERROR: present day should use real data summing to 12.0, got {}".format(sum(present)))
        failed = True

    absent = source.minute_profile(date(2025, 3, 11))
    if abs(sum(absent) - fallback.daily_kwh(date(2025, 3, 11))) > 1e-9:
        print("  ERROR: missing day should fall back to synthetic, got {}".format(sum(absent)))
        failed = True
    if date(2025, 3, 11) not in source.missing_days:
        print("  ERROR: a fallback day must be recorded in missing_days")
        failed = True

    print("Test: no fallback and no data yields None so the caller can exclude the day")
    bare = OctopusConsumptionLoadProfile(api_key="x", account_id="A-1", log=print)
    if bare.minute_profile(date(2025, 3, 11)) is not None:
        print("  ERROR: with no data and no fallback minute_profile must return None")
        failed = True

    print("Test: daily_kwh records a missing day in missing_days, consistent with minute_profile")
    bare_daily = OctopusConsumptionLoadProfile(api_key="x", account_id="A-1", log=print)
    bare_daily.daily_kwh(date(2025, 3, 12))
    if date(2025, 3, 12) not in bare_daily.missing_days:
        print("  ERROR: daily_kwh must record a missing day in missing_days just like minute_profile does")
        failed = True

    print("Test: a slot reported twice (e.g. the autumn clock-change day) discards that day entirely")
    duplicate_slot_results = list(results) + [dict(results[0])]
    duplicate_slot_parsed = parse_consumption_results(duplicate_slot_results)
    if date(2025, 3, 10) in duplicate_slot_parsed:
        print("  ERROR: a day with a slot reported twice must be discarded, not silently undercounted")
        failed = True

    print("Test: a page request failing mid-download is not cached and fetch() reports failure")
    calls = []

    async def fake_get_json(session, url):
        """Return a canned meter resolution, one good consumption page with a next link, then a failure."""
        calls.append(url)
        if len(calls) == 1:
            return {"properties": [{"electricity_meter_points": [{"mpan": "1200000000000", "is_export": False, "meters": [{"serial_number": "S1"}]}]}]}
        if len(calls) == 2:
            # The new Octopus host still links further pages on the old one (GH#5786)
            return {"results": results, "next": "https://api.octopus.energy/v1/electricity-meter-points/x/meters/y/consumption/?page=2"}
        return None

    fake_storage = FakeAnnualStorage()
    truncated_source = OctopusConsumptionLoadProfile(api_key="x", account_id="A-2", log=print, storage=fake_storage)
    truncated_source._get_json = fake_get_json
    fetch_result = run_async(truncated_source.fetch(2025))
    if fetch_result is not False:
        print("  ERROR: a download that fails mid-pagination must return False, got {}".format(fetch_result))
        failed = True
    if fake_storage.saved:
        print("  ERROR: a truncated download must not be written to storage")
        failed = True
    if len(calls) != 3 or not calls[2].startswith("https://api.oegb-kraken.energy/"):
        print("  ERROR: page 2 linked on the old Octopus host should be fetched from the new one, got {}".format(calls))
        failed = True

    return failed


def test_annual_load_shapes(my_predbat):
    """Verify tilt_shape's rejection and degenerate paths, the base-class contract and the parser's junk handling."""
    failed = False
    print("**** Testing annual_load shape and parsing edges ****")

    print("Test: tilt_shape rejects an unknown direction instead of guessing")
    base = half_hour_shape()
    try:
        tilt_shape(base, "sideways")
        print("  ERROR: an unknown tilt direction must raise ValueError")
        failed = True
    except ValueError as error:
        if "sideways" not in str(error):
            print("  ERROR: the ValueError should name the bad direction, got {}".format(error))
            failed = True

    print("Test: a degenerate source band leaves the shape untouched rather than dividing by zero")
    zeros = [0.0] * len(base)
    tilted = tilt_shape(zeros, "night")
    if tilted != zeros:
        print("  ERROR: an all-zero shape must come back unchanged, got a total of {}".format(sum(tilted)))
        failed = True

    print("Test: the base LoadProfileSource contract raises NotImplementedError for both methods")
    base_source = LoadProfileSource()
    for method_name in ["daily_kwh", "minute_profile"]:
        try:
            getattr(base_source, method_name)(date(2025, 3, 10))
            print("  ERROR: base {} must raise NotImplementedError".format(method_name))
            failed = True
        except NotImplementedError:
            pass

    print("Test: build_load_forecast treats a None minute profile as a zero-energy day")

    class NoneProfileSource(LoadProfileSource):
        """Stands in for a source with no data at all, as an excluded day behaves."""

        def daily_kwh(self, day):
            """Return zero, matching an unmeasured day."""
            return 0.0

        def minute_profile(self, day):
            """Always return None, the way a source without data for the day does."""
            return None

    forecast = build_load_forecast(NoneProfileSource(), date(2025, 3, 10), 2)
    if len(forecast) != 2 * 1440 + 1:
        print("  ERROR: expected 2881 cumulative entries, got {}".format(len(forecast)))
        failed = True
    elif any(value != 0.0 for value in forecast.values()):
        print("  ERROR: a None profile must contribute zeros, got a final total of {}".format(forecast[2 * 1440]))
        failed = True

    print("Test: parse_consumption_results skips rows with missing fields or unparseable timestamps")
    good_rows = []
    for slot in range(48):
        hour = slot // 2
        minute = 30 * (slot % 2)
        good_rows.append({"consumption": 0.25, "interval_start": "2025-03-10T{:02d}:{:02d}:00Z".format(hour, minute)})
    junk_rows = [
        {"consumption": 0.5},
        {"interval_start": "2025-03-10T00:00:00Z"},
        {"consumption": 0.5, "interval_start": "not-a-timestamp"},
        {"consumption": 0.5, "interval_start": 12345},
    ]
    parsed = parse_consumption_results(good_rows + junk_rows)
    if parsed.get(date(2025, 3, 10)) != [0.25] * 48:
        print("  ERROR: the good rows should still parse into a complete day, got {}".format({key: len(value) for key, value in parsed.items()}))
        failed = True
    if parse_consumption_results(None) != {}:
        print("  ERROR: a None results list must parse to an empty mapping")
        failed = True

    print("Test: a clock-change day with a duplicated slot is discarded and the discard is logged")
    lines = []
    duplicate_parsed = parse_consumption_results(list(good_rows) + [dict(good_rows[0])], log=lines.append)
    if date(2025, 3, 10) in duplicate_parsed:
        print("  ERROR: the duplicated day must be discarded")
        failed = True
    if not any("discarded" in line and "2025-03-10" in line for line in lines):
        print("  ERROR: the discard should be logged with the date, got {}".format(lines))
        failed = True

    return failed


def test_annual_load_octopus_http(my_predbat):
    """Verify the Octopus consumption source's HTTP-side paths: auth header, meter resolution, fetch caching and completion."""
    failed = False
    print("**** Testing annual_load Octopus HTTP paths ****")
    lines = []

    print("Test: _auth_header is HTTP Basic with the API key as the username")
    source = OctopusConsumptionLoadProfile(api_key="test-key", account_id="A-9", log=lines.append)
    header = source._auth_header()
    expected_token = base64.b64encode(b"test-key:").decode("ascii")
    if header.get("Authorization") != "Basic {}".format(expected_token):
        print("  ERROR: unexpected Authorization header, got {!r}".format(header.get("Authorization")))
        failed = True
    if header.get("accept") != "application/json":
        print("  ERROR: unexpected accept header, got {!r}".format(header.get("accept")))
        failed = True
    if header.get("user-agent") != "predbat/1.0":
        print("  ERROR: unexpected user-agent header, got {!r}".format(header.get("user-agent")))
        failed = True

    print("Test: _get_json decodes the body through the shared helper and passes the auth header on")
    session = create_aiohttp_mock_session(create_aiohttp_mock_response(status=200, json_data={"ok": True}))
    payload = run_async(source._get_json(session, "https://api.test/x"))
    if payload != {"ok": True}:
        print("  ERROR: _get_json should return the decoded body, got {}".format(payload))
        failed = True
    if not session.get.call_args_list:
        print("  ERROR: _get_json should have issued one GET")
        failed = True
    elif session.get.call_args_list[0][1].get("headers") != header:
        print("  ERROR: the auth header should reach the session, got {!r}".format(session.get.call_args_list[0][1].get("headers")))
        failed = True

    print("Test: _get_json returns None when the session raises, via the shared helper's error handling")
    failing_session = create_aiohttp_mock_session(exception=TimeoutError("slow"))
    if run_async(source._get_json(failing_session, "https://api.test/x")) is not None:
        print("  ERROR: a transport failure must surface as None")
        failed = True

    print("Test: resolve_meter fails cleanly when the account lookup returns nothing")
    no_data_source = OctopusConsumptionLoadProfile(api_key="x", account_id="A-NODATA", log=lines.append)
    no_data_source._get_json = none_fetch
    if run_async(no_data_source.resolve_meter(None)) is not False:
        print("  ERROR: an account lookup that returns nothing must fail resolution")
        failed = True

    print("Test: resolve_meter skips export points and resolves the import meter behind them")

    async def export_then_import(session, url):
        """Return an account whose first meter point is export and second is the import one."""
        return {
            "properties": [
                {
                    "electricity_meter_points": [
                        {"mpan": "EXPORT1", "is_export": True, "meters": [{"serial_number": "E1"}]},
                        {"mpan": "IMPORT1", "is_export": False, "meters": [{"serial_number": "S1"}, {"serial_number": "S2"}]},
                    ]
                }
            ]
        }

    export_source = OctopusConsumptionLoadProfile(api_key="x", account_id="A-EXPORT", log=lines.append)
    export_source._get_json = export_then_import
    if run_async(export_source.resolve_meter(None)) is not True:
        print("  ERROR: an import meter behind an export point must resolve")
        failed = True
    if export_source.mpan != "IMPORT1" or export_source.serial != "S2":
        print("  ERROR: the latest import meter should win, got mpan={} serial={}".format(export_source.mpan, export_source.serial))
        failed = True

    print("Test: an account with no import meter at all is reported, not resolved")
    export_only_source = OctopusConsumptionLoadProfile(api_key="x", account_id="A-EXPORT-ONLY", log=lines.append)
    export_only_source._get_json = canned_fetch({"properties": [{"electricity_meter_points": [{"mpan": "E1", "is_export": True, "meters": [{"serial_number": "E1"}]}]}]})
    if run_async(export_only_source.resolve_meter(None)) is not False:
        print("  ERROR: an export-only account must fail resolution")
        failed = True
    if not any("no usable electricity import meter" in line for line in lines):
        print("  ERROR: the unusable-account warning should be logged, got {}".format(lines))
        failed = True

    print("Test: fetch() serves a cached year without touching the network at all")
    cached_storage = FakeAnnualStorage()
    cached_slots = [0.25] * 48
    cached_storage.store[("annual", "consumption_A-CACHE_2025")] = {"2025-03-10": cached_slots}
    cache_source = OctopusConsumptionLoadProfile(api_key="x", account_id="A-CACHE", log=lines.append, storage=cached_storage)
    network_calls = []

    async def never_called(session, url):
        """Record any attempt to reach the network, which the cache hit must prevent."""
        network_calls.append(url)
        return None

    cache_source._get_json = never_called
    if run_async(cache_source.fetch(2025)) is not True:
        print("  ERROR: a cached year should fetch successfully")
        failed = True
    if cache_source.consumption != {date(2025, 3, 10): cached_slots}:
        print("  ERROR: the cached day should be loaded into consumption, got {}".format(cache_source.consumption))
        failed = True
    if network_calls:
        print("  ERROR: a cache hit must not reach the network, got {}".format(network_calls))
        failed = True
    if not any("loaded from cache" in line for line in lines):
        print("  ERROR: the cache hit should be logged, got {}".format(lines))
        failed = True

    print("Test: fetch() reports failure when meter resolution fails")
    resolve_fail_source = OctopusConsumptionLoadProfile(api_key="x", account_id="A-FAIL", log=lines.append)
    resolve_fail_source._get_json = none_fetch
    if run_async(resolve_fail_source.fetch(2025)) is not False:
        print("  ERROR: a failed meter resolution must fail the fetch")
        failed = True

    print("Test: fetch() reports failure when the download contains no complete day")
    lines.clear()
    partial_source = OctopusConsumptionLoadProfile(api_key="x", account_id="A-PARTIAL", log=lines.append)
    partial_calls = []

    async def partial_pages(session, url):
        """Return the meter properties, then one partial day with no next link."""
        partial_calls.append(url)
        if len(partial_calls) == 1:
            return {"properties": [{"electricity_meter_points": [{"mpan": "1200000000000", "is_export": False, "meters": [{"serial_number": "S1"}]}]}]}
        return {"results": partial_rows(), "next": None}

    def partial_rows():
        """Return 20 of the 48 slots for 2025-03-10, an incomplete day."""
        rows = []
        for slot in range(20):
            hour = slot // 2
            minute = 30 * (slot % 2)
            rows.append({"consumption": 0.25, "interval_start": "2025-03-10T{:02d}:{:02d}:00Z".format(hour, minute)})
        return rows

    partial_source._get_json = partial_pages
    if run_async(partial_source.fetch(2025)) is not False:
        print("  ERROR: a download with no complete day must fail the fetch")
        failed = True
    if not any("no complete days" in line for line in lines):
        print("  ERROR: the no-complete-days warning should be logged, got {}".format(lines))
        failed = True

    print("Test: a complete download is parsed, logged and saved to storage")
    lines.clear()
    full_storage = FakeAnnualStorage()
    full_source = OctopusConsumptionLoadProfile(api_key="x", account_id="A-FULL", log=lines.append, storage=full_storage)
    full_calls = []

    async def full_pages(session, url):
        """Return the meter properties, then one complete day with no next link."""
        full_calls.append(url)
        if len(full_calls) == 1:
            return {"properties": [{"electricity_meter_points": [{"mpan": "1200000000000", "is_export": False, "meters": [{"serial_number": "S1"}]}]}]}
        return {"results": complete_rows(), "next": None}

    def complete_rows():
        """Return all 48 slots for 2025-03-10, a complete day."""
        rows = []
        for slot in range(48):
            hour = slot // 2
            minute = 30 * (slot % 2)
            rows.append({"consumption": 0.25, "interval_start": "2025-03-10T{:02d}:{:02d}:00Z".format(hour, minute)})
        return rows

    full_source._get_json = full_pages
    if run_async(full_source.fetch(2025)) is not True:
        print("  ERROR: a complete download should fetch successfully")
        failed = True
    if full_source.consumption != {date(2025, 3, 10): [0.25] * 48}:
        print("  ERROR: the complete day should be parsed into consumption, got {}".format(full_source.consumption))
        failed = True
    if not full_storage.saved:
        print("  ERROR: a complete download must be saved to storage")
        failed = True
    if full_storage.store.get(("annual", "consumption_A-FULL_2025")) != {"2025-03-10": [0.25] * 48}:
        print("  ERROR: the saved cache should hold the day's slots, got {}".format(full_storage.store))
        failed = True
    if not any("downloaded" in line and "1 complete days" in line for line in lines):
        print("  ERROR: the completion should be logged, got {}".format(lines))
        failed = True

    print("Test: daily_kwh sums the cached slots and falls back for a missing day")
    hit_source = OctopusConsumptionLoadProfile(api_key="x", account_id="A-HIT", log=lines.append, fallback=SyntheticLoadProfile(annual_kwh=3800.0, shape="flat", year=2025))
    hit_source.consumption = {date(2025, 3, 10): [0.25] * 48}
    if abs(hit_source.daily_kwh(date(2025, 3, 10)) - 12.0) > 1e-9:
        print("  ERROR: a cached day should sum to its slots, got {}".format(hit_source.daily_kwh(date(2025, 3, 10))))
        failed = True
    if date(2025, 3, 10) in hit_source.missing_days:
        print("  ERROR: a cached day must not be recorded as missing")
        failed = True
    fallback_value = hit_source.fallback.daily_kwh(date(2025, 3, 11))
    if abs(hit_source.daily_kwh(date(2025, 3, 11)) - fallback_value) > 1e-9:
        print("  ERROR: a missing day should fall back to the synthetic source, got {} expected {}".format(hit_source.daily_kwh(date(2025, 3, 11)), fallback_value))
        failed = True

    return failed


async def none_fetch(session, url):
    """Stand-in for _get_json that always returns None, as a failed fetch does."""
    return None


def canned_fetch(value):
    """Return a stand-in _get_json that always returns the given canned value."""

    async def respond(session, url):
        """Return the canned value for any request."""
        return value

    return respond
