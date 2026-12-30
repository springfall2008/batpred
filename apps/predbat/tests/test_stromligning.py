# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
# fmt on

from datetime import datetime, timedelta, timezone
from stromligning import Stromligning


def _entry(start_minute, end_minute, price, midnight):
    """One Strømligning 15-minute price interval as the integration exposes it, anchored on the
    fixture's own local midnight so the test does not depend on the host's date or DST state."""
    start = midnight + timedelta(minutes=start_minute)
    end = midnight + timedelta(minutes=end_minute)
    return {"price": price, "start": start.isoformat(), "end": end.isoformat()}


def test_stromligning(my_predbat):
    """
    ======================================================================
    STRØMLIGNING RATE TEST SUITE
    ======================================================================
    Covers the Stromligning mixin: fetch_stromligning_rates() entity-attribute
    mapping (today/tomorrow, prices fallbacks, unit-driven scaling, overlapping
    windows resolved to the later start), the 15-minute to per-minute
    conversion (_minute_data_stromligning_rates: timestamp robustness, same-day
    wrap, forecast window, naive-midnight fallback) and _parse_iso().
    """
    print("\n" + "=" * 70)
    print("STRØMLIGNING RATE TEST SUITE")
    print("=" * 70)

    sub_tests = [
        ("rates_today_tomorrow", _test_rates_today_tomorrow, "Today and tomorrow import rates map to per-minute offsets; an overlap resolves to the later start"),
        ("kr_scaling", _test_kr_scaling, "A kr/ unit scales prices by 100 into the internal ore/cents unit"),
        ("unit_resolution", _test_unit_resolution, "Unit resolution falls through today -> tomorrow -> empty"),
        ("prices_fallback", _test_prices_fallback, "A bare 'prices' list feeds the today and tomorrow paths"),
        ("missing_data_warns", _test_missing_data_warns, "Sensors without price attributes warn and yield no rates"),
        ("invalid_timestamps", _test_invalid_timestamps, "Unparseable timestamps are dropped with a warning, not raised"),
        ("naive_midnight", _test_naive_midnight, "A naive midnight_utc subtracts via the tz-stripping fallback"),
        ("same_day_wrap", _test_same_day_wrap, "An end on the same date as its start is treated as next day"),
        ("window_bounds", _test_window_bounds, "Minutes outside the forecast window are dropped; adjust_key is accepted"),
        ("parse_iso", _test_parse_iso, "_parse_iso handles missing, Z-suffixed, offset and naive stamps"),
        ("debug_log", _test_debug_log, "debug_enable logs the sensors being fetched"),
    ]

    passed = 0
    failed = 0
    for key, test_func, description in sub_tests:
        print(f"\n[{key}] {description}")
        print("-" * 70)
        try:
            result = test_func(my_predbat)
            if result:
                print(f"✗ FAILED: {key}")
                failed += 1
            else:
                print(f"✓ PASSED: {key}")
                passed += 1
        except Exception as e:
            print(f"✗ EXCEPTION in {key}: {e}")
            import traceback

            traceback.print_exc()
            failed += 1

    print("\n" + "=" * 70)
    print(f"RESULTS: {passed} passed, {failed} failed out of {len(sub_tests)} tests")
    print("=" * 70)

    return failed > 0


def _test_rates_today_tomorrow(my_predbat):
    """The documented shape: one sensor per day, prices_today/prices_tomorrow attributes,
    intervals mapped onto per-minute offsets from local midnight. The today feed carries an
    overlapping pair fed later-start-first: only the module's sort by interval start resolves
    the overlap to the later start's price, so deleting the sort fails this sub-test."""
    failed = 0
    midnight = my_predbat.midnight_utc
    my_predbat.forecast_days = 1

    # Overlapping windows on purpose: the (0, 30) and (15, 45) pair shares minutes 15-29, and
    # the reverse feeds it later-start-first. fetch_stromligning_rates() sorts by interval
    # start before mapping, so the later start wins the overlap; without the sort the earlier
    # start's price would win minutes 15-29 instead.
    today_slots = [(0, 30, 1.0), (15, 45, 2.0), (360, 375, 10.5), (855, 870, 42.25), (1425, 1440, 7.0)]
    tomorrow_slots = [(1440, 1455, 1.5), (1500, 1515, 2.5), (1560, 1575, 3.5)]
    today_entries = [_entry(start, end, price, midnight) for start, end, price in today_slots]
    tomorrow_entries = [_entry(start, end, price, midnight) for start, end, price in tomorrow_slots]
    today_entries.reverse()

    my_predbat.ha_interface.dummy_items["sensor.stromligning_import_today"] = {
        "state": "10.5",
        "unit_of_measurement": "EUR/kWh",
        "prices_today": today_entries,
    }
    my_predbat.ha_interface.dummy_items["sensor.stromligning_import_tomorrow"] = {
        "state": "1.5",
        "unit_of_measurement": "EUR/kWh",
        "prices_tomorrow": tomorrow_entries,
    }

    rates = my_predbat.fetch_stromligning_rates("sensor.stromligning_import_today", "sensor.stromligning_import_tomorrow", adjust_key="is_intelligent_adjusted")

    expected_minutes = set()
    expected_values = {}
    # The pinned contract: after the module's sort by start, the later-start entry of an
    # overlap is processed last and wins its minutes. Built from the start-sorted feed, so a
    # deleted sort shows up as a value mismatch rather than passing silently.
    for entry in sorted(today_entries + tomorrow_entries, key=lambda e: entry_start_minute(e, midnight)):
        start_minute = entry_start_minute(entry, midnight)
        end_minute = entry_end_minute(entry, midnight)
        for minute in range(start_minute, end_minute):
            expected_minutes.add(minute)
            expected_values[minute] = round(entry["price"], 4)

    if set(rates.keys()) != expected_minutes:
        print(f"ERROR: minute keys differ: missing {sorted(expected_minutes - set(rates.keys()))}, extra {sorted(set(rates.keys()) - expected_minutes)}")
        failed = 1
    wrong = {minute: (rates.get(minute), expected_values[minute]) for minute in expected_values if rates.get(minute) != expected_values[minute]}
    if wrong:
        print(f"ERROR: rate values differ (got, expected): {wrong}")
        failed = 1

    return failed


def entry_start_minute(entry, midnight):
    """The minute offset an entry's start maps to, computed the same way the module does."""
    start = datetime.fromisoformat(entry["start"].replace("Z", "+00:00"))
    return int((start - midnight).total_seconds() / 60)


def entry_end_minute(entry, midnight):
    """The minute offset an entry's end maps to, computed the same way the module does."""
    end = datetime.fromisoformat(entry["end"].replace("Z", "+00:00"))
    return int((end - midnight).total_seconds() / 60)


def _test_kr_scaling(my_predbat):
    """A kr/ unit_of_measurement means the feed prices in kronur; Predbat's internal rate unit
    is ore/cents, so the mixin scales by 100. A non-kr unit leaves prices unscaled."""
    failed = 0
    midnight = my_predbat.midnight_utc
    my_predbat.forecast_days = 1

    entries = [_entry(0, 15, 1.5, midnight), _entry(360, 375, 2.0, midnight)]
    my_predbat.ha_interface.dummy_items["sensor.stromligning_kr"] = {"state": "1.5", "unit_of_measurement": "kr/kWh", "prices_today": entries}
    rates = my_predbat.fetch_stromligning_rates("sensor.stromligning_kr", None)
    if rates.get(0) != 150.0 or rates.get(360) != 200.0:
        print(f"ERROR: kr/kWh prices should scale x100: minute 0 = {rates.get(0)}, minute 360 = {rates.get(360)}")
        failed = 1

    # Same prices with a non-kr unit stay unscaled (the EUR path is covered by the main test).
    my_predbat.ha_interface.dummy_items["sensor.stromligning_eur"] = {"state": "1.5", "unit_of_measurement": "EUR/kWh", "prices": entries}
    rates = my_predbat.fetch_stromligning_rates("sensor.stromligning_eur", None)
    if rates.get(0) != 1.5 or rates.get(360) != 2.0:
        print(f"ERROR: EUR/kWh prices must not scale: minute 0 = {rates.get(0)}, minute 360 = {rates.get(360)}")
        failed = 1

    return failed


def _test_unit_resolution(my_predbat):
    """Line 53's chain: today's unit, else tomorrow's, else empty. Today-only, tomorrow-only
    and no-entities calls all resolve without raising."""
    failed = 0
    midnight = my_predbat.midnight_utc
    my_predbat.forecast_days = 1
    entries = [_entry(0, 15, 1.5, midnight)]

    # Today's sensor carries no unit attribute: the chain falls through to tomorrow's kr unit.
    my_predbat.ha_interface.dummy_items["sensor.stromligning_today_no_unit"] = {"state": "1.5", "prices_today": entries}
    my_predbat.ha_interface.dummy_items["sensor.stromligning_tomorrow_kr"] = {"state": "1.5", "unit_of_measurement": "kr/kWh", "prices_tomorrow": entries}
    rates = my_predbat.fetch_stromligning_rates("sensor.stromligning_today_no_unit", "sensor.stromligning_tomorrow_kr")
    if rates.get(0) != 150.0:
        print(f"ERROR: missing today unit should fall through to tomorrow's kr unit: minute 0 = {rates.get(0)}")
        failed = 1

    # Tomorrow only: unit_today is never evaluated, tomorrow's unit drives the scaling.
    rates = my_predbat.fetch_stromligning_rates(None, "sensor.stromligning_tomorrow_kr")
    if rates.get(0) != 150.0:
        print(f"ERROR: tomorrow-only fetch should scale from tomorrow's unit: minute 0 = {rates.get(0)}")
        failed = 1

    # Neither entity: nothing to read, no rates, no exception.
    rates = my_predbat.fetch_stromligning_rates(None, None)
    if rates != {}:
        print(f"ERROR: no entities should yield no rates, got {rates}")
        failed = 1

    return failed


def _test_prices_fallback(my_predbat):
    """Some integrations expose a single 'prices' list instead of per-day attributes; both the
    today and tomorrow paths fall back to it."""
    failed = 0
    midnight = my_predbat.midnight_utc
    my_predbat.forecast_days = 1

    today_entries = [_entry(0, 15, 5.0, midnight), _entry(1440, 1455, 6.0, midnight)]
    my_predbat.ha_interface.dummy_items["sensor.stromligning_bare_today"] = {"state": "5.0", "unit_of_measurement": "EUR/kWh", "prices": today_entries[:1]}
    rates = my_predbat.fetch_stromligning_rates("sensor.stromligning_bare_today", None)
    if rates.get(0) != 5.0 or set(rates.keys()) != {m for m in range(0, 15)}:
        print(f"ERROR: 'prices' fallback for today failed: minute 0 = {rates.get(0)}, keys = {sorted(rates.keys())[:5]}")
        failed = 1

    my_predbat.ha_interface.dummy_items["sensor.stromligning_bare_tomorrow"] = {"state": "5.0", "unit_of_measurement": "EUR/kWh", "prices": today_entries[1:]}
    rates = my_predbat.fetch_stromligning_rates(None, "sensor.stromligning_bare_tomorrow")
    if rates.get(1440) != 6.0 or set(rates.keys()) != {m for m in range(1440, 1455)}:
        print(f"ERROR: 'prices' fallback for tomorrow failed: minute 1440 = {rates.get(1440)}, keys = {sorted(rates.keys())[:5]}")
        failed = 1

    return failed


def _test_missing_data_warns(my_predbat):
    """A sensor that exists but carries no price attributes logs the documented warning and
    yields no rates; so does a sensor that does not exist at all."""
    failed = 0
    my_predbat.ha_interface.dummy_items["sensor.stromligning_empty"] = {"state": "0.0", "unit_of_measurement": "EUR/kWh"}

    messages = []
    saved_log = my_predbat.log
    my_predbat.log = messages.append
    try:
        rates = my_predbat.fetch_stromligning_rates("sensor.stromligning_empty", "sensor.stromligning_absent")
    finally:
        my_predbat.log = saved_log

    if rates != {}:
        print(f"ERROR: no price attributes should yield no rates, got {rates}")
        failed = 1
    warnings = [m for m in messages if "No Strømligning data" in str(m)]
    if len(warnings) != 2:
        print(f"ERROR: expected one warning per sensor without data, got {len(warnings)}: {warnings}")
        failed = 1

    return failed


def _test_invalid_timestamps(my_predbat):
    """Entries whose start or end cannot be parsed are dropped with a warning; valid entries in
    an all-invalid feed never reach the mapping, and the fetch returns no rates rather than raising.

    Note: a feed mixing parseable and unparseable start stamps would raise TypeError in the sort
    (aware vs naive datetime.min keys) - surfaced to the campaign report, not pinned here.
    """
    failed = 0
    midnight = my_predbat.midnight_utc

    # All starts unparseable on purpose: one valid start among invalid ones would mix
    # naive datetime.min and aware sort keys and raise TypeError (latent module bug,
    # surfaced in the campaign report rather than pinned here).
    entries = [
        {"price": 1.0, "start": "not-a-date", "end": "also-not-a-date"},
        {"price": 2.0, "start": None, "end": None},
        {"price": 3.0, "start": "garbage", "end": midnight.isoformat()},
    ]
    my_predbat.ha_interface.dummy_items["sensor.stromligning_bad"] = {"state": "1.0", "unit_of_measurement": "EUR/kWh", "prices_today": entries}

    messages = []
    saved_log = my_predbat.log
    my_predbat.log = messages.append
    try:
        rates = my_predbat.fetch_stromligning_rates("sensor.stromligning_bad", None)
    finally:
        my_predbat.log = saved_log

    if rates != {}:
        print(f"ERROR: an all-invalid feed should yield no rates, got {rates}")
        failed = 1
    if not any("Invalid time format" in str(m) for m in messages):
        print(f"ERROR: expected an 'Invalid time format' warning, got {messages}")
        failed = 1

    return failed


def _test_naive_midnight(my_predbat):
    """A naive midnight_utc makes the subtraction raise TypeError; the fallback strips tzinfo
    from the parsed start and maps the wall-clock minute instead."""
    failed = 0
    naive_midnight = datetime(2026, 12, 6, 0, 0, 0)
    entries = [
        {"price": 4.0, "start": "2026-12-06T06:00:00+00:00", "end": "2026-12-06T06:15:00+00:00"},
        {"price": 8.0, "start": "2026-12-06T00:30:00+00:00", "end": "2026-12-06T00:45:00+00:00"},
    ]

    rates = my_predbat._minute_data_stromligning_rates(entries, 1, naive_midnight, scale=1.0)

    if rates.get(360) != 4.0 or rates.get(374) != 4.0:
        print(f"ERROR: 06:00 entry should map to minutes 360-374 against a naive midnight: {rates.get(360)}, {rates.get(374)}")
        failed = 1
    if rates.get(30) != 8.0 or rates.get(44) != 8.0:
        print(f"ERROR: 00:30 entry should map to minutes 30-44 against a naive midnight: {rates.get(30)}, {rates.get(44)}")
        failed = 1
    if set(rates.keys()) != set(range(30, 45)) | set(range(360, 375)):
        print(f"ERROR: unexpected minute keys: {sorted(rates.keys())}")
        failed = 1

    return failed


def _test_same_day_wrap(my_predbat):
    """A feed that expresses 23:00-00:00 with the end on the same date gets the end rolled a
    day forward, filling minutes 1380-1439."""
    failed = 0
    midnight = datetime(2026, 12, 6, 0, 0, 0, tzinfo=timezone.utc)
    entries = [
        {"price": 9.0, "start": "2026-12-06T23:00:00+00:00", "end": "2026-12-06T00:00:00+00:00"},
    ]

    rates = my_predbat._minute_data_stromligning_rates(entries, 1, midnight, scale=1.0)

    if set(rates.keys()) != set(range(1380, 1440)):
        print(f"ERROR: wrapped entry should fill minutes 1380-1439, got {sorted(rates.keys())[:5]}...{sorted(rates.keys())[-5:]}")
        failed = 1
    if any(v != 9.0 for v in rates.values()):
        print(f"ERROR: wrapped entry rates should all be 9.0: {set(rates.values())}")
        failed = 1

    return failed


def _test_window_bounds(my_predbat):
    """Minutes beyond +/- forecast_days days from midnight are outside the mapping's window;
    adjust_key is accepted (the intelligent-adjustment hook is currently a no-op)."""
    failed = 0
    midnight = datetime(2026, 12, 6, 0, 0, 0, tzinfo=timezone.utc)
    entries = [
        {"price": 1.0, "start": (midnight + timedelta(minutes=720)).isoformat(), "end": (midnight + timedelta(minutes=735)).isoformat()},
        {"price": 2.0, "start": (midnight + timedelta(minutes=2000)).isoformat(), "end": (midnight + timedelta(minutes=2015)).isoformat()},
        {"price": 3.0, "start": (midnight - timedelta(minutes=2000)).isoformat(), "end": (midnight - timedelta(minutes=1985)).isoformat()},
    ]

    rates = my_predbat._minute_data_stromligning_rates(entries, 1, midnight, scale=1.0, adjust_key="is_intelligent_adjusted")

    if rates.get(720) != 1.0 or rates.get(734) != 1.0:
        print(f"ERROR: in-window entry should map to minutes 720-734: {rates.get(720)}, {rates.get(734)}")
        failed = 1
    out_of_window = [m for m in rates if m not in range(720, 735)]
    if out_of_window:
        print(f"ERROR: out-of-window minutes leaked into the map: {sorted(out_of_window)}")
        failed = 1

    # The adjust_key hook is a documented no-op today: rates are identical with and without it.
    rates_no_key = my_predbat._minute_data_stromligning_rates(entries, 1, midnight, scale=1.0)
    if rates != rates_no_key:
        print("ERROR: adjust_key changed the rate map; the hook is documented as a no-op")
        failed = 1

    return failed


def _test_parse_iso(my_predbat):
    """Stromligning._parse_iso called directly on the class: PredBat's MRO puts
    Energidataservice's byte-identical copy ahead of this module's, so calling through
    my_predbat._parse_iso would exercise that other module's function instead. The parser
    tolerates missing input, a Z suffix, an explicit offset and a naive stamp; anything
    else is None rather than an exception."""
    failed = 0

    cases = [
        (None, None),
        ("", None),
        ("garbage", None),
        ("2026-12-06T06:00:00Z", datetime(2026, 12, 6, 6, 0, 0, tzinfo=timezone.utc)),
        ("2026-12-06T06:00:00+00:00", datetime(2026, 12, 6, 6, 0, 0, tzinfo=timezone.utc)),
        ("2026-12-06T07:00:00+01:00", datetime(2026, 12, 6, 6, 0, 0, tzinfo=timezone.utc)),
    ]
    for raw, expected in cases:
        parsed = Stromligning._parse_iso(my_predbat, raw)
        if parsed != expected:
            print(f"ERROR: _parse_iso({raw!r}) = {parsed!r}, expected {expected!r}")
            failed = 1

    naive = Stromligning._parse_iso(my_predbat, "2026-12-06T06:00:00")
    if naive != datetime(2026, 12, 6, 6, 0, 0) or naive.tzinfo is not None:
        print(f"ERROR: a stamp without an offset should parse naive, got {naive!r}")
        failed = 1

    return failed


def _test_debug_log(my_predbat):
    """debug_enable turns on the fetch log line naming the sensors being read."""
    failed = 0
    my_predbat.ha_interface.dummy_items["sensor.stromligning_dbg"] = {"state": "1.0", "unit_of_measurement": "EUR/kWh", "prices_today": [_entry(0, 15, 1.0, my_predbat.midnight_utc)]}

    messages = []
    saved_debug = my_predbat.debug_enable
    saved_log = my_predbat.log
    my_predbat.debug_enable = True
    my_predbat.log = messages.append
    try:
        rates = my_predbat.fetch_stromligning_rates("sensor.stromligning_dbg", None)
    finally:
        my_predbat.debug_enable = saved_debug
        my_predbat.log = saved_log

    if rates.get(0) != 1.0:
        print(f"ERROR: debug-enabled fetch lost the rate: {rates.get(0)}")
        failed = 1
    if not any("Fetch Strømligning rates from" in str(m) for m in messages):
        print(f"ERROR: debug_enable should log the sensors being fetched: {messages}")
        failed = 1

    return failed
