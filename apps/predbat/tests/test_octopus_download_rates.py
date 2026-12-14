# fmt: off
# pylint: disable=line-too-long
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import pytz


def test_octopus_download_rates_wrapper(my_predbat):
    """
    Wrapper function to run the octopus download rates tests
    """
    return test_octopus_download_rates(my_predbat)


def test_octopus_download_rates(my_predbat):
    """
    Test suite for download_octopus_rates function which downloads Octopus Energy tariff rates

    Tests cover:
    1. Successful download with single page response
    2. Cache hit - returns cached data when fresh
    3. Cache miss - downloads when cache expired (>30 min)
    4. Download failure - returns stale cache when available
    5. Download failure - raises ValueError when no cache available
    6. Retry mechanism - succeeds on second attempt
    7. download_octopus_rates_func - successful single page
    8. download_octopus_rates_func - pagination (multiple pages)
    9. download_octopus_rates_func - ConnectionError
    10. download_octopus_rates_func - HTTP error status
    11. download_octopus_rates_func - JSON decode error
    12. download_octopus_rates_func - missing 'results' key
    13. No current/future rates (#2726) - falls back to stale cache when available
    14. No current/future rates (#2726) - raises ValueError when no cache available
    15. download_octopus_rates_func - ReadTimeout (#5743)
    16. download_octopus_rates - ReadTimeout on every retry falls back to stale cache (#5743)
    17. download_octopus_rates_func - empty standard-unit-rates on an IOG product uses day/night rates (#4921)
    18. download_octopus_rates_func - Economy 7 standard-unit-rates answering HTTP 404 (live) or 400 "day and night rates" uses the UTC night window (#4921)
    18b. download_octopus_rates_func - Economy 7 standard-unit-rates answering 200 with no results also uses the UTC night window (#4921)
    18c. download_octopus_rates_func - an unrelated HTTP 400/404, or the day/night detail on a 500, stays a failed download, with no day/night fetch (#4921)
    19. download_octopus_rates_func - empty standard-unit-rates and no day/night rates stays empty (#4921)
    20. download_octopus_rates_func - IOG day/night fallback keeps its window on local time during BST (#4921)
    21. download_octopus_rates_func - Economy 7 day/night fallback keeps its window on UTC during BST (#4921)
    22. download_octopus_rates_func - an announced day/night price change applies from its valid_from date (#4921)
    23. download_octopus_rates_func - an announced change dated 00:00 splits the IOG 23:30-05:30 night window (#4921)
    """
    print("\n=== Test Octopus download_octopus_rates ===")
    failed = False

    # Test 1: Successful download with single page response
    print("\nTest 1: Successful download with single page response")
    my_predbat.octopus_url_cache = {}
    my_predbat.midnight_utc = datetime.strptime("2024-06-12T00:00:00+00:00", "%Y-%m-%dT%H:%M:%S%z")
    # now_utc has to move with midnight_utc - ComponentBase.midnight_utc derives today's
    # midnight from now_utc (GH#4804), and this pin is left behind for later test modules.
    my_predbat.now_utc = my_predbat.midnight_utc
    my_predbat.debug_enable = False
    my_predbat.failures_total = 0
    # All the mock rate data below starts at minute 0 and covers forward from there - pin "now"
    # to 0 so the #2726 "has current rates" check (added below, tested explicitly in Test 13/14)
    # passes for scenarios that aren't about that check, regardless of real wall-clock time or
    # whatever a previous test left minutes_now as.
    my_predbat.minutes_now = 0

    # Mock the download_octopus_rates_func to return rate data
    mock_rate_data = {
        0: 10.5,   # 00:00
        60: 12.0,  # 01:00
        120: 15.5  # 02:00
    }

    with patch.object(my_predbat, 'download_octopus_rates_func', return_value=mock_rate_data):
        result = my_predbat.download_octopus_rates("https://api.oegb-kraken.energy/v1/products/AGILE-24-04-03/electricity-tariffs/E-1R-AGILE-24-04-03-A/standard-unit-rates/")

    if result != mock_rate_data:
        print(f"✗ Test 1 failed - Expected rate data, got {result}")
        failed = True
    elif "https://api.oegb-kraken.energy/v1/products/AGILE-24-04-03/electricity-tariffs/E-1R-AGILE-24-04-03-A/standard-unit-rates/" not in my_predbat.octopus_url_cache:
        print("✗ Test 1 failed - URL not in cache")
        failed = True
    else:
        print("✓ Test 1 passed - Single page download successful")

    # Test 2: Cache hit - returns cached data when fresh
    print("\nTest 2: Cache hit - returns cached data when fresh")
    test_url = "https://api.oegb-kraken.energy/test"
    cached_data = {0: 5.0, 60: 6.0}
    fresh_timestamp = datetime.now() - timedelta(minutes=10)  # 10 minutes ago (fresh)

    my_predbat.octopus_url_cache = {
        test_url: {
            "stamp": fresh_timestamp,
            "midnight_utc": my_predbat.midnight_utc,
            "data": cached_data
        }
    }

    # Mock download_octopus_rates_func - should NOT be called due to cache hit
    with patch.object(my_predbat, 'download_octopus_rates_func') as mock_download:
        result = my_predbat.download_octopus_rates(test_url)

    if result != cached_data:
        print(f"✗ Test 2 failed - Expected cached data {cached_data}, got {result}")
        failed = True
    elif mock_download.called:
        print("✗ Test 2 failed - download_octopus_rates_func should not be called")
        failed = True
    else:
        print("✓ Test 2 passed - Cache hit returns fresh data")

    # Test 3: Cache miss - downloads when cache expired (>30 min)
    print("\nTest 3: Cache miss - downloads when cache expired")
    test_url = "https://api.oegb-kraken.energy/test-stale"
    stale_data = {0: 5.0}
    new_data = {0: 10.0, 60: 12.0}
    stale_timestamp = datetime.now() - timedelta(minutes=40)  # 40 minutes ago (stale)

    my_predbat.octopus_url_cache = {
        test_url: {
            "stamp": stale_timestamp,
            "midnight_utc": my_predbat.midnight_utc,
            "data": stale_data
        }
    }

    with patch.object(my_predbat, 'download_octopus_rates_func', return_value=new_data):
        result = my_predbat.download_octopus_rates(test_url)

    if result != new_data:
        print(f"✗ Test 3 failed - Expected new data {new_data}, got {result}")
        failed = True
    elif my_predbat.octopus_url_cache[test_url]["data"] != new_data:
        print("✗ Test 3 failed - Cache not updated with new data")
        failed = True
    else:
        print("✓ Test 3 passed - Cache miss triggers download")

    # Test 4: Download failure - returns stale cache when available
    print("\nTest 4: Download failure - returns stale cache when available")
    test_url = "https://api.oegb-kraken.energy/test-fail"
    cached_data = {0: 7.5}
    my_predbat.octopus_url_cache = {
        test_url: {
            "stamp": datetime.now() - timedelta(minutes=50),
            "midnight_utc": my_predbat.midnight_utc,
            "data": cached_data
        }
    }

    # Mock download to return empty dict (failure)
    with patch.object(my_predbat, 'download_octopus_rates_func', return_value={}):
        result = my_predbat.download_octopus_rates(test_url)

    if result != cached_data:
        print(f"✗ Test 4 failed - Expected stale cached data {cached_data}, got {result}")
        failed = True
    else:
        print("✓ Test 4 passed - Download failure returns stale cache")

    # Test 4a: Cache invalidation - midnight crossing
    print("\nTest 4a: Cache invalidation - midnight crossing")
    test_url = "https://api.oegb-kraken.energy/test-midnight"
    yesterday_midnight = my_predbat.midnight_utc - timedelta(days=1)
    cached_data = {0: 5.0, 60: 6.0}
    new_data = {0: 10.0, 60: 12.0}
    fresh_timestamp = datetime.now() - timedelta(minutes=10)  # 10 minutes ago (normally fresh)

    my_predbat.octopus_url_cache = {
        test_url: {
            "stamp": fresh_timestamp,
            "midnight_utc": yesterday_midnight,  # Different midnight (yesterday)
            "data": cached_data
        }
    }

    # Mock download_octopus_rates_func - SHOULD be called due to midnight change
    with patch.object(my_predbat, 'download_octopus_rates_func', return_value=new_data) as mock_download:
        result = my_predbat.download_octopus_rates(test_url)

    if result != new_data:
        print(f"✗ Test 4a failed - Expected new data {new_data}, got {result}")
        failed = True
    elif not mock_download.called:
        print("✗ Test 4a failed - download_octopus_rates_func should be called after midnight crossing")
        failed = True
    elif my_predbat.octopus_url_cache[test_url]["midnight_utc"] != my_predbat.midnight_utc:
        print(f"✗ Test 4a failed - Cache should be updated with new midnight_utc {my_predbat.midnight_utc}, got {my_predbat.octopus_url_cache[test_url]['midnight_utc']}")
        failed = True
    else:
        print("✓ Test 4a passed - Cache invalidated after midnight crossing")

    # Test 5: Download failure - raises ValueError when no cache available
    print("\nTest 5: Download failure - raises ValueError when no cache")
    my_predbat.octopus_url_cache = {}  # No cache
    test_url = "https://api.oegb-kraken.energy/test-fail-no-cache"

    with patch.object(my_predbat, 'download_octopus_rates_func', return_value={}):
        try:
            result = my_predbat.download_octopus_rates(test_url)
            print("✗ Test 5 failed - Expected ValueError to be raised")
            failed = True
        except ValueError:
            print("✓ Test 5 passed - ValueError raised when no cache available")

    # Test 6: Retry mechanism - succeeds on second attempt
    print("\nTest 6: Retry mechanism - succeeds on second attempt")
    my_predbat.octopus_url_cache = {}
    test_url = "https://api.oegb-kraken.energy/test-retry"
    success_data = {0: 20.0}

    # First call returns empty, second call succeeds
    with patch.object(my_predbat, 'download_octopus_rates_func', side_effect=[{}, success_data]):
        result = my_predbat.download_octopus_rates(test_url)

    if result != success_data:
        print(f"✗ Test 6 failed - Expected success data {success_data}, got {result}")
        failed = True
    else:
        print("✓ Test 6 passed - Retry mechanism works correctly")

    # Test 13: No current/future rates (#2726) - falls back to stale cache when available.
    # A retired Octopus product's URL can still return a valid 200/JSON response with genuine
    # historical results, so this can't be caught by any of the existing failure paths above -
    # it needs its own check that the data actually reaches "now" onward.
    print("\nTest 13: No current/future rates (#2726) - falls back to stale cache")
    test_url = "https://api.oegb-kraken.energy/test-stale-product"
    stale_cached_data = {0: 8.0, 60: 9.0}
    my_predbat.octopus_url_cache = {
        test_url: {
            "stamp": datetime.now() - timedelta(minutes=50),  # expired, forces a fresh download
            "midnight_utc": my_predbat.midnight_utc,
            "data": stale_cached_data,
        }
    }
    my_predbat.minutes_now = 120
    # Every key is before "now" (120) - looks like a retired product still serving historical data.
    historical_only_data = {0: 5.0, 60: 6.0}

    with patch.object(my_predbat, 'download_octopus_rates_func', return_value=historical_only_data):
        result = my_predbat.download_octopus_rates(test_url)

    if result != stale_cached_data:
        print(f"✗ Test 13 failed - Expected stale cached data {stale_cached_data}, got {result}")
        failed = True
    else:
        print("✓ Test 13 passed - No current rates falls back to stale cache")

    # Test 14: No current/future rates (#2726) - raises ValueError when no cache available
    print("\nTest 14: No current/future rates (#2726) - raises ValueError when no cache")
    test_url = "https://api.oegb-kraken.energy/test-stale-product-no-cache"
    my_predbat.octopus_url_cache = {}
    my_predbat.minutes_now = 120
    historical_only_data = {0: 5.0, 60: 6.0}

    with patch.object(my_predbat, 'download_octopus_rates_func', return_value=historical_only_data):
        try:
            result = my_predbat.download_octopus_rates(test_url)
            print("✗ Test 14 failed - Expected ValueError to be raised")
            failed = True
        except ValueError:
            print("✓ Test 14 passed - ValueError raised when no current rates and no cache")

    my_predbat.minutes_now = 0  # restore for the remaining tests below

    # Test 7: download_octopus_rates_func - successful single page
    print("\nTest 7: download_octopus_rates_func - successful single page")
    my_predbat.debug_enable = False
    my_predbat.failures_total = 0
    my_predbat.midnight_utc = datetime.strptime("2024-06-12T00:00:00+00:00", "%Y-%m-%dT%H:%M:%S%z")
    # now_utc has to move with midnight_utc - ComponentBase.midnight_utc derives today's
    # midnight from now_utc (GH#4804), and this pin is left behind for later test modules.
    my_predbat.now_utc = my_predbat.midnight_utc

    test_url = "https://api.oegb-kraken.energy/test-func"

    # Mock http_get
    mock_response = Mock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "results": [
            {"valid_from": "2024-06-12T00:00:00Z", "valid_to": "2024-06-12T00:30:00Z", "value_inc_vat": 10.5},
            {"valid_from": "2024-06-12T00:30:00Z", "valid_to": "2024-06-12T01:00:00Z", "value_inc_vat": 12.0}
        ],
        "next": None
    }

    from http_sync import HttpConnectionError, HttpJSONDecodeError, HttpTimeout
    with patch('octopus.http_get', return_value=mock_response):
        result = my_predbat.download_octopus_rates_func(test_url)

    # minute_data expands to every minute in the range, so check key points
    if result.get(0) != 10.5 or result.get(29) != 10.5 or result.get(30) != 12.0 or result.get(59) != 12.0:
        print(f"✗ Test 7 failed - Expected rate data at key minutes, got {result.get(0)}, {result.get(29)}, {result.get(30)}, {result.get(59)}")
        failed = True
    else:
        print("✓ Test 7 passed - download_octopus_rates_func single page success")

    # Test 8: download_octopus_rates_func - pagination (multiple pages)
    print("\nTest 8: download_octopus_rates_func - pagination")
    my_predbat.debug_enable = False
    my_predbat.failures_total = 0

    test_url = "https://api.oegb-kraken.energy/test-pagination"

    # Mock two pages of results
    mock_response_1 = Mock()
    mock_response_1.status_code = 200
    mock_response_1.json.return_value = {
        "results": [
            {"valid_from": "2024-06-12T00:00:00Z", "valid_to": "2024-06-12T00:30:00Z", "value_inc_vat": 10.5}
        ],
        "next": "https://api.oegb-kraken.energy/test-pagination?page=2"
    }

    mock_response_2 = Mock()
    mock_response_2.status_code = 200
    mock_response_2.json.return_value = {
        "results": [
            {"valid_from": "2024-06-12T00:30:00Z", "valid_to": "2024-06-12T01:00:00Z", "value_inc_vat": 12.0}
        ],
        "next": None
    }

    with patch('octopus.http_get', side_effect=[mock_response_1, mock_response_2]):
        result = my_predbat.download_octopus_rates_func(test_url)

    # Check that both pages were fetched and combined
    if result.get(0) != 10.5 or result.get(29) != 10.5 or result.get(30) != 12.0 or result.get(59) != 12.0:
        print(f"✗ Test 8 failed - Expected combined rate data, got minute 0: {result.get(0)}, minute 29: {result.get(29)}, minute 30: {result.get(30)}, minute 59: {result.get(59)}")
        failed = True
    else:
        print("✓ Test 8 passed - Pagination works correctly")

    # Test 9: download_octopus_rates_func - ConnectionError
    print("\nTest 9: download_octopus_rates_func - ConnectionError")
    my_predbat.debug_enable = False
    my_predbat.failures_total = 0
    test_url = "https://api.oegb-kraken.energy/test-connection-error"

    with patch('octopus.http_get', side_effect=HttpConnectionError()):
        result = my_predbat.download_octopus_rates_func(test_url)

    if result != {}:
        print(f"✗ Test 9 failed - Expected empty dict, got {result}")
        failed = True
    else:
        print("✓ Test 9 passed - ConnectionError handled correctly")

    # Test 10: download_octopus_rates_func - HTTP error status
    print("\nTest 10: download_octopus_rates_func - HTTP error status")
    my_predbat.debug_enable = False
    my_predbat.failures_total = 0
    test_url = "https://api.oegb-kraken.energy/test-404"

    mock_response = Mock()
    mock_response.status_code = 404

    with patch('octopus.http_get', return_value=mock_response):
        result = my_predbat.download_octopus_rates_func(test_url)

    if result != {}:
        print(f"✗ Test 10 failed - Expected empty dict, got {result}")
        failed = True
    else:
        print("✓ Test 10 passed - HTTP error status handled")

    # Test 11: download_octopus_rates_func - JSON decode error
    print("\nTest 11: download_octopus_rates_func - JSON decode error")
    my_predbat.debug_enable = False
    my_predbat.failures_total = 0
    test_url = "https://api.oegb-kraken.energy/test-json-error"

    mock_response = Mock()
    mock_response.status_code = 200
    mock_response.json.side_effect = HttpJSONDecodeError("Invalid JSON")

    with patch('octopus.http_get', return_value=mock_response):
        result = my_predbat.download_octopus_rates_func(test_url)

    if result != {}:
        print(f"✗ Test 11 failed - Expected empty dict, got {result}")
        failed = True
    elif my_predbat.failures_total != 1:
        print(f"✗ Test 11 failed - Expected failures_total=1, got {my_predbat.failures_total}")
        failed = True
    else:
        print("✓ Test 11 passed - JSON decode error handled")

    # Test 12: download_octopus_rates_func - missing 'results' key
    print("\nTest 12: download_octopus_rates_func - missing 'results' key")
    my_predbat.debug_enable = False
    my_predbat.failures_total = 0
    test_url = "https://api.oegb-kraken.energy/test-no-results"

    mock_response = Mock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"data": "some data"}  # Missing 'results' key

    with patch('octopus.http_get', return_value=mock_response):
        result = my_predbat.download_octopus_rates_func(test_url)

    if result != {}:
        print(f"✗ Test 12 failed - Expected empty dict, got {result}")
        failed = True
    else:
        print("✓ Test 12 passed - Missing 'results' key handled")

    # Test 15: download_octopus_rates_func - ReadTimeout (#5743). ReadTimeout is not a
    # ConnectionError subclass, so it used to escape the handler and abort update_pred().
    print("\nTest 15: download_octopus_rates_func - ReadTimeout")
    test_url = "https://api.octopus.energy/test-read-timeout"
    try:
        with patch('octopus.http_get', side_effect=HttpTimeout("Read timed out. (read timeout=20)")):
            result = my_predbat.download_octopus_rates_func(test_url)
        if result != {}:
            print(f"✗ Test 15 failed - Expected empty dict, got {result}")
            failed = True
        else:
            print("✓ Test 15 passed - ReadTimeout handled correctly")
    except HttpTimeout:
        print("✗ Test 15 failed - ReadTimeout escaped download_octopus_rates_func")
        failed = True

    # Test 16: download_octopus_rates - ReadTimeout on every retry falls back to the stale cache (#5743)
    print("\nTest 16: download_octopus_rates - ReadTimeout falls back to stale cache")
    test_url = "https://api.octopus.energy/test-read-timeout-cache"
    stale_cached_data = {0: 7.0, 60: 8.0}
    my_predbat.octopus_url_cache = {
        test_url: {
            "stamp": datetime.now() - timedelta(minutes=50),  # expired, forces a fresh download
            "midnight_utc": my_predbat.midnight_utc,
            "data": stale_cached_data,
        }
    }
    try:
        with patch('octopus.http_get', side_effect=HttpTimeout("Read timed out. (read timeout=20)")) as mock_get:
            result = my_predbat.download_octopus_rates(test_url)
        if result != stale_cached_data:
            print(f"✗ Test 16 failed - Expected stale cached data {stale_cached_data}, got {result}")
            failed = True
        elif mock_get.call_count != 3:
            print(f"✗ Test 16 failed - Expected 3 download attempts, got {mock_get.call_count}")
            failed = True
        else:
            print("✓ Test 16 passed - ReadTimeout retried then fell back to stale cache")
    except HttpTimeout:
        print("✗ Test 16 failed - ReadTimeout escaped download_octopus_rates")
        failed = True

    # Tests 17-19: a day/night product answers standard-unit-rates with HTTP 200 and no results,
    # and publishes its prices only on day-unit-rates / night-unit-rates (#4921).
    my_predbat.midnight_utc = datetime.strptime("2024-06-12T00:00:00+00:00", "%Y-%m-%dT%H:%M:%S%z")
    my_predbat.now_utc = my_predbat.midnight_utc
    my_predbat.debug_enable = False
    day_rate = 34.75
    night_rate = 8.0

    def make_day_night_get(day_results, night_results, requested, standard_status=200, standard_detail="This tariff has day and night rates, not standard."):
        """Answer day/night-unit-rates with the given rows and standard-unit-rates with no results (200), or with an HTTP error carrying standard_detail."""
        def fake_get(url, **kwargs):
            requested.append(url)
            response = Mock()
            response.status_code = 200
            if "day-unit-rates" in url:
                response.json.return_value = {"results": day_results, "next": None}
            elif "night-unit-rates" in url:
                response.json.return_value = {"results": night_results, "next": None}
            elif standard_status == 200:
                response.json.return_value = {"results": [], "next": None}
            else:
                response.status_code = standard_status
                response.json.return_value = {"detail": standard_detail}
            return response
        return fake_get

    day_rows = [{"value_exc_vat": 33.096, "value_inc_vat": day_rate, "valid_from": "2024-06-01T00:00:00Z", "valid_to": None, "payment_method": None}]
    night_rows = [{"value_exc_vat": 7.619, "value_inc_vat": night_rate, "valid_from": "2024-06-01T00:00:00Z", "valid_to": None, "payment_method": None}]

    # Test 17: Intelligent Octopus Go - night rate on the guaranteed 23:30-05:30 local window
    print("\nTest 17: download_octopus_rates_func - IOG product with empty standard-unit-rates")
    test_url = "https://api.octopus.energy/v1/products/IOG-SMB-FIX-12M-26-09-02/electricity-tariffs/E-1R-IOG-SMB-FIX-12M-26-09-02-G/standard-unit-rates/"
    requested = []
    with patch('octopus.http_get', side_effect=make_day_night_get(day_rows, night_rows, requested)):
        result = my_predbat.download_octopus_rates_func(test_url)
    expected = {0: night_rate, 5 * 60 + 29: night_rate, 5 * 60 + 30: day_rate, 12 * 60: day_rate, 23 * 60 + 29: day_rate, 23 * 60 + 30: night_rate, 24 * 60 + 5 * 60 + 29: night_rate, 24 * 60 + 5 * 60 + 30: day_rate}
    got = {minute: result.get(minute) for minute in expected}
    if got != expected:
        print(f"✗ Test 17 failed - Expected {expected}, got {got}")
        failed = True
    elif not any("day-unit-rates" in url for url in requested) or not any("night-unit-rates" in url for url in requested):
        print(f"✗ Test 17 failed - Expected day and night rate URLs to be fetched, got {requested}")
        failed = True
    else:
        print("✓ Test 17 passed - IOG day/night rates used when standard-unit-rates is empty")

    # Test 18: Economy 7 (E-2R-) - a dual-register tariff answers standard-unit-rates with
    # "This tariff has day and night rates, not standard.". The live API gave HTTP 404 in December 2026;
    # #2724 and the Kraken fix for GH#5166 saw HTTP 400, so both are accepted. Night rate on the fixed
    # 00:30-07:30 UTC window
    test_url = "https://api.octopus.energy/v1/products/VAR-22-11-01/electricity-tariffs/E-2R-VAR-22-11-01-G/standard-unit-rates/"
    expected = {0: day_rate, 29: day_rate, 30: night_rate, 7 * 60 + 29: night_rate, 7 * 60 + 30: day_rate, 23 * 60 + 59: day_rate}
    for standard_status in [404, 400]:
        print(f"\nTest 18: download_octopus_rates_func - Economy 7 whose standard-unit-rates answers HTTP {standard_status}")
        with patch('octopus.http_get', side_effect=make_day_night_get(day_rows, night_rows, [], standard_status=standard_status)):
            result = my_predbat.download_octopus_rates_func(test_url)
        got = {minute: result.get(minute) for minute in expected}
        if got != expected:
            print(f"✗ Test 18 failed - HTTP {standard_status}: Expected {expected}, got {got}")
            failed = True
        else:
            print(f"✓ Test 18 passed - Economy 7 day/night rates used when standard-unit-rates answers {standard_status} day and night rates")

    # Test 18b: the same Economy 7 URL answering 200 with no results also falls back
    print("\nTest 18b: download_octopus_rates_func - Economy 7 with empty standard-unit-rates")
    with patch('octopus.http_get', side_effect=make_day_night_get(day_rows, night_rows, [])):
        result = my_predbat.download_octopus_rates_func(test_url)
    got = {minute: result.get(minute) for minute in expected}
    if got != expected:
        print(f"✗ Test 18b failed - Expected {expected}, got {got}")
        failed = True
    else:
        print("✓ Test 18b passed - Economy 7 day/night rates used when standard-unit-rates is empty")

    # Test 18c: any other HTTP 400/404, or the day/night detail on another error status, is still a
    # failed download - no day/night fetch, empty result
    for standard_status, standard_detail in [(400, "Invalid tariff code"), (404, "Not found."), (500, "This tariff has day and night rates, not standard.")]:
        print(f"\nTest 18c: download_octopus_rates_func - HTTP {standard_status} '{standard_detail}' is not a day/night fallback")
        requested = []
        with patch('octopus.http_get', side_effect=make_day_night_get(day_rows, night_rows, requested, standard_status=standard_status, standard_detail=standard_detail)):
            result = my_predbat.download_octopus_rates_func(test_url)
        if result != {} or any("day-unit-rates" in url or "night-unit-rates" in url for url in requested):
            print(f"✗ Test 18c failed - HTTP {standard_status}: Expected empty dict and no day/night fetch, got {len(result)} minutes, requested {requested}")
            failed = True
        else:
            print(f"✓ Test 18c passed - HTTP {standard_status} '{standard_detail}' stays a failed download")

    # Test 19: no rates on the day/night endpoints either - still empty, so download_octopus_rates retries and warns as before
    print("\nTest 19: download_octopus_rates_func - empty standard-unit-rates and no day/night rates")
    test_url = "https://api.octopus.energy/v1/products/IOG-SMB-FIX-12M-26-09-02/electricity-tariffs/E-1R-IOG-SMB-FIX-12M-26-09-02-G/standard-unit-rates/"
    requested = []
    with patch('octopus.http_get', side_effect=make_day_night_get([], night_rows, requested)):
        result = my_predbat.download_octopus_rates_func(test_url)
    if result != {}:
        print(f"✗ Test 19 failed - Expected empty dict, got {len(result)} minutes")
        failed = True
    else:
        print("✓ Test 19 passed - No day/night rates leaves the download empty")

    # Tests 20-21: with a Europe/London clock in British Summer Time the IOG window must stay on
    # local wall-clock time and the Economy 7 window on UTC. Tests 17-18 run on a UTC clock, where
    # the two coincide, so they cannot tell which clock download_octopus_day_night_rates anchors to.
    london = pytz.timezone("Europe/London")
    saved_now_utc = my_predbat.now_utc
    saved_midnight_utc = my_predbat.midnight_utc
    my_predbat.now_utc = london.localize(datetime(2024, 6, 12, 12, 0, 0))
    my_predbat.midnight_utc = london.localize(datetime(2024, 6, 12, 0, 0, 0))

    # Test 20: IOG during BST - night rate from 23:30 to 05:30 local (22:30-04:30 UTC)
    print("\nTest 20: download_octopus_rates_func - IOG day/night rates on a BST clock stay on local time")
    test_url = "https://api.octopus.energy/v1/products/IOG-SMB-FIX-12M-26-09-02/electricity-tariffs/E-1R-IOG-SMB-FIX-12M-26-09-02-G/standard-unit-rates/"
    with patch('octopus.http_get', side_effect=make_day_night_get(day_rows, night_rows, [])):
        result = my_predbat.download_octopus_rates_func(test_url)
    expected = {0: night_rate, 5 * 60 + 29: night_rate, 5 * 60 + 30: day_rate, 12 * 60: day_rate, 23 * 60 + 29: day_rate, 23 * 60 + 30: night_rate, 24 * 60 + 5 * 60 + 29: night_rate, 24 * 60 + 5 * 60 + 30: day_rate}
    got = {minute: result.get(minute) for minute in expected}
    if got != expected:
        print(f"✗ Test 20 failed - Expected IOG night 23:30-05:30 local, expected {expected}, got {got}")
        failed = True
    else:
        print("✓ Test 20 passed - IOG night window is 23:30-05:30 local during BST")

    # Test 21: Economy 7 during BST - night rate from 00:30 to 07:30 UTC, which is 01:30-08:30 local
    print("\nTest 21: download_octopus_rates_func - Economy 7 day/night rates on a BST clock stay on UTC")
    test_url = "https://api.octopus.energy/v1/products/VAR-22-11-01/electricity-tariffs/E-2R-VAR-22-11-01-G/standard-unit-rates/"
    with patch('octopus.http_get', side_effect=make_day_night_get(day_rows, night_rows, [])):
        result = my_predbat.download_octopus_rates_func(test_url)
    expected = {0: day_rate, 30: day_rate, 89: day_rate, 90: night_rate, 8 * 60 + 29: night_rate, 8 * 60 + 30: day_rate, 23 * 60 + 59: day_rate}
    got = {minute: result.get(minute) for minute in expected}
    if got != expected:
        print(f"✗ Test 21 failed - Expected Economy 7 night 00:30-07:30 UTC (01:30-08:30 local), expected {expected}, got {got}")
        failed = True
    else:
        print("✓ Test 21 passed - Economy 7 night window is 00:30-07:30 UTC during BST")

    my_predbat.now_utc = saved_now_utc
    my_predbat.midnight_utc = saved_midnight_utc

    # Test 22: a price change announced for tomorrow applies from tomorrow, as it does on the
    # standard-unit-rates path. Octopus publishes it as a future-dated row while the current row
    # ends on the change date, so a lookup that ignored future rows would leave tomorrow unpriced.
    print("\nTest 22: download_octopus_rates_func - announced day/night price change applies from its date")
    test_url = "https://api.octopus.energy/v1/products/VAR-22-11-01/electricity-tariffs/E-2R-VAR-22-11-01-G/standard-unit-rates/"
    new_day_rate = 30.25
    new_night_rate = 9.5
    announced_day_rows = [
        {"value_inc_vat": new_day_rate, "valid_from": "2024-06-13T00:00:00Z", "valid_to": None, "payment_method": None},
        {"value_inc_vat": day_rate, "valid_from": "2024-06-01T00:00:00Z", "valid_to": "2024-06-13T00:00:00Z", "payment_method": None},
    ]
    announced_night_rows = [
        {"value_inc_vat": new_night_rate, "valid_from": "2024-06-13T00:00:00Z", "valid_to": None, "payment_method": None},
        {"value_inc_vat": night_rate, "valid_from": "2024-06-01T00:00:00Z", "valid_to": "2024-06-13T00:00:00Z", "payment_method": None},
    ]
    with patch('octopus.http_get', side_effect=make_day_night_get(announced_day_rows, announced_night_rows, [])):
        result = my_predbat.download_octopus_rates_func(test_url)
    expected = {60: night_rate, 12 * 60: day_rate, 24 * 60 + 60: new_night_rate, 24 * 60 + 12 * 60: new_day_rate, 2 * 24 * 60 + 60: new_night_rate}
    got = {minute: result.get(minute) for minute in expected}
    if got != expected:
        print(f"✗ Test 22 failed - Expected the announced rates from 13 June, expected {expected}, got {got}")
        failed = True
    else:
        print("✓ Test 22 passed - Announced day/night price change applies from its date")

    # Test 23: a change dated 00:00 falls inside Intelligent Go's 23:30-05:30 night window. The
    # standard-unit-rates path switches price at 00:00 exactly, so the fallback must split that
    # night at the change rather than keep the old night rate until 05:30.
    print("\nTest 23: download_octopus_rates_func - announced change inside an IOG night window splits it")
    test_url = "https://api.octopus.energy/v1/products/IOG-SMB-FIX-12M-26-09-02/electricity-tariffs/E-1R-IOG-SMB-FIX-12M-26-09-02-G/standard-unit-rates/"
    with patch('octopus.http_get', side_effect=make_day_night_get(announced_day_rows, announced_night_rows, [])):
        result = my_predbat.download_octopus_rates_func(test_url)
    expected = {12 * 60: day_rate, 23 * 60 + 30: night_rate, 23 * 60 + 59: night_rate, 24 * 60: new_night_rate, 24 * 60 + 5 * 60 + 29: new_night_rate, 24 * 60 + 5 * 60 + 30: new_day_rate}
    got = {minute: result.get(minute) for minute in expected}
    if got != expected:
        print(f"✗ Test 23 failed - Expected the new night rate from 00:00 inside the night window, expected {expected}, got {got}")
        failed = True
    else:
        print("✓ Test 23 passed - Announced change splits the IOG night window at 00:00")

    if failed:
        print("\n=== Some download_octopus_rates tests FAILED ===")
        return True
    else:
        print("\n=== All download_octopus_rates tests PASSED ===")
        return False
