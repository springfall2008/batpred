"""
Test fill_load_from_power function
"""

import sys
import os
import threading

# Add the apps/predbat directory to the path
sys.path.append(os.path.join(os.path.dirname(__file__), "..", "apps", "predbat"))

from datetime import datetime, timedelta, timezone
from fetch import Fetch
from utils import dp4, minute_data


class TestFetch(Fetch):
    """Test class that inherits from Fetch to access its methods"""

    def __init__(self):
        # Initialise minimal required attributes
        self.log_messages = []
        self.load_power_warned = {}
        self.load_power_warn_lock = threading.Lock()
        self.forecast_minutes = 24 * 60  # 24 hours
        self.plan_interval_minutes = 30
        self.now_utc = datetime.now(timezone.utc)

    def log(self, message):
        """Capture log messages"""
        self.log_messages.append(message)
        print(message)

    def get_arg(self, name, default=None):
        """Mock get_arg to return default values"""
        return default


def test_fill_load_from_power_basic():
    """
    Test basic power integration with load data using 30-minute periods
    Load data spans 60 minutes (two 30-minute periods)
    Power should be integrated and scaled to match load consumption in each period
    """
    print("\n=== Test 1: Basic power integration with 30-minute periods ===")

    fetch = TestFetch()

    # Load data going backwards (minute 0 is now, higher minutes are past)
    # Create 60 minutes of data (two 30-minute periods)
    # Starts at 10.0 kWh, ends at 7.0 kWh (3.0 kWh consumed over 60 minutes)
    load_minutes = {}
    for minute in range(0, 30):
        load_minutes[minute] = 10.0  # Gap-filled data, all same value
    for minute in range(30, 60):
        load_minutes[minute] = 8.5
    load_minutes[60] = 7.0  # Boundary value

    # Power data in watts - varying realistic consumption
    load_power_data = {}
    for minute in range(0, 30):
        # Varying power between 2.5-3.5 kW (averages to 3 kW = 3.0 kWh over 60 min)
        load_power_data[minute] = 3000.0 + 500.0 * ((minute % 5) - 2)  # Varies: 2500, 2750, 3000, 3250, 3500, repeat
    for minute in range(30, 60):
        # Varying power between 2.5-3.5 kW
        load_power_data[minute] = 3000.0 + 500.0 * ((minute % 5) - 2)

    result = fetch.fill_load_from_power(load_minutes, load_power_data)

    # Check the two 30-minute periods (minutes 0-29 and 30-59)
    # Minute 0 should be highest value (around 10.0)
    assert result[0] >= 9.9, f"Minute 0 should be near 10.0, got {result[0]}"

    print(result)

    # Values should decrease smoothly through the entire period
    assert result[1] < result[0], "Load should decrease from minute 0 to 1"
    assert result[15] < result[0], "Load should decrease over time"
    assert result[29] < result[15], "Load should continue decreasing"
    assert result[30] < result[29], "Load should decrease continuously past minute 30"
    assert result[45] < result[30], "Load should decrease over time"
    assert result[59] < result[45], "Load should continue decreasing"

    # Check that total energy is approximately preserved (3.0 kWh over 60 minutes)
    total_consumption = result[0] - result[59]
    assert abs(total_consumption - 3.0) < 0.2, f"Total consumption should be near 3.0 kWh, got {dp4(total_consumption)} kWh"

    print(f"✓ Two 30-minute periods (0-59): {dp4(result[0])} -> {dp4(result[59])}, consumption: {dp4(total_consumption)} kWh")
    print("Test 1 PASSED")


def test_fill_load_from_power_no_power_data():
    """
    Test with no power data - should return original load_minutes with warning
    """
    print("\n=== Test 2: No power data (returns original) ===")

    fetch = TestFetch()

    load_minutes = {
        0: 3.0,
        1: 3.0,
        2: 3.0,
        3: 3.0,
        4: 2.0,
        5: 2.0,
    }

    # Empty power data
    load_power_data = {}

    result = fetch.fill_load_from_power(load_minutes, load_power_data)

    # Should return original load_minutes unchanged with a warning
    assert result[0] == 3.0, f"Minute 0: expected 3.0, got {result[0]}"
    assert result[1] == 3.0, f"Minute 1: expected 3.0, got {result[1]}"
    assert result[2] == 3.0, f"Minute 2: expected 3.0, got {result[2]}"
    assert result[3] == 3.0, f"Minute 3: expected 3.0, got {result[3]}"
    assert result[4] == 2.0, f"Minute 4: expected 2.0, got {result[4]}"
    assert result[5] == 2.0, f"Minute 5: expected 2.0, got {result[5]}"

    # Check warning was logged
    assert any("No power data" in msg for msg in fetch.log_messages), "Should log warning about no power data"

    print(f"✓ Original data returned: {dp4(result[0])}, {dp4(result[4])}")
    print("Test 2 PASSED")


def test_fill_load_from_power_partial_power_data():
    """
    Test with power data in first part of 30-minute period but not the rest
    """
    print("\n=== Test 3: Partial power data ===")

    fetch = TestFetch()

    # Create 60 minutes of data (two 30-minute periods)
    load_minutes = {}
    for minute in range(0, 61):
        load_minutes[minute] = 5.0 - (minute / 60.0) * 4.0  # Linear decrease from 5.0 to 1.0

    # Power data only for first 30 minutes
    load_power_data = {}
    for minute in range(0, 30):
        # Varying power around 4 kW (averages 2.0 kWh over 30 min)
        load_power_data[minute] = 4000.0 + 400.0 * ((minute % 3) - 1)  # Varies: 3600, 4000, 4400, repeat
    # No data for minutes 30-59

    result = fetch.fill_load_from_power(load_minutes, load_power_data)

    # With 30-minute periods and power only in first 30 minutes:
    # First period (0-29): consumption = 1.5 kWh (from 5.0 to 3.5)
    # Power integrated (~2.0 kWh) gets scaled to match 1.5 kWh
    # Second period (30-59): consumption = 2.5 kWh (from 3.5 to 1.0)
    # No power data, so evenly distributed
    assert result[0] >= 4.9, f"Minute 0 should be near 5.0, got {result[0]}"
    assert result[1] < result[0], "Should decrease with power integration"
    assert result[29] < result[1], "Should continue decreasing"

    # Period boundary at minute 30 should show transition
    assert result[30] < result[29], "Should continue decreasing into second period"
    assert result[59] < result[30], "Should decrease through second period"

    # Check total consumption is preserved
    total_consumption = result[0] - result[59]
    assert abs(total_consumption - 4.0) < 0.2, f"Total consumption should be near 4.0 kWh, got {dp4(total_consumption)} kWh"

    print(f"✓ Two 30-minute periods: Power in first period, distributed in second")
    print(f"  {dp4(result[0])} -> {dp4(result[29])} -> {dp4(result[59])}")
    print("Test 3 PASSED")


def test_fill_load_from_power_single_minute_period():
    """
    Test with short data span (less than 30 minutes)
    """
    print("\n=== Test 4: Short data span (< 30 minutes) ===")

    fetch = TestFetch()

    # Only 10 minutes of data - all in one 30-minute period
    load_minutes = {}
    for minute in range(0, 10):
        load_minutes[minute] = 5.0  # Gap-filled, constant
    load_minutes[10] = 4.0  # Total consumption: 1.0 kWh

    load_power_data = {}
    for minute in range(0, 10):
        # Varying power around 6 kW (averages to 1.0 kWh over 10 min)
        load_power_data[minute] = 6000.0 + 600.0 * ((minute % 3) - 1)  # Varies: 5400, 6000, 6600, repeat

    result = fetch.fill_load_from_power(load_minutes, load_power_data)

    # All within first 30-minute period
    # Minute 0 should be around 5.0
    assert abs(result[0] - 5.0) < 0.01, f"Minute 0: expected 5.0, got {result[0]}"
    # Should decrease smoothly
    assert result[1] < result[0], "Load should decrease"
    assert result[9] < result[1], "Load should continue decreasing"
    # Last value should be around 4.0
    assert abs(result[9] - 4.0) < 0.1, f"Minute 9: expected ~4.0, got {result[9]}"

    print(f"✓ Short span handled: {dp4(result[0])} -> {dp4(result[9])}")
    print("Test 4 PASSED")


def test_fill_load_from_power_zero_load():
    """
    Test with zero load values and no power data
    Zero values should be preserved when there's no power data
    """
    print("\n=== Test 5: Zero load handling ===")

    fetch = TestFetch()

    # 30 minutes of zero load
    load_minutes = {}
    for minute in range(0, 30):
        load_minutes[minute] = 0.0
    load_minutes[30] = 0.0

    # No power data - testing zero load preservation
    load_power_data = {}

    result = fetch.fill_load_from_power(load_minutes, load_power_data)

    # With zero load and no power data, result should remain at zero
    for minute in range(0, 30):
        assert result[minute] == 0.0, f"Minute {minute} should be 0.0, got {result[minute]}"

    print("✓ Zero load values preserved")
    print("Test 5 PASSED")


def test_fill_load_from_power_backwards_time():
    """
    Test that backwards time indexing is handled correctly
    Minute 0 is now, minute 10 is 10 minutes ago
    Load should decrease as we go back in time
    """
    print("\n=== Test 6: Backwards time indexing ===")

    fetch = TestFetch()

    # Simulate real-world scenario: load accumulates over time
    # At minute 0 (now): 15.5 kWh consumed today
    # At minute 30 (30 min ago): 14.75 kWh consumed
    # At minute 60 (1 hour ago): 14.0 kWh consumed
    # At minute 90 (1.5 hours ago): 13.0 kWh consumed
    # At minute 120 (2 hours ago): 12.0 kWh consumed
    # Make load data slightly vary to avoid being detected as constant/zero periods
    load_minutes = {}
    for minute in range(0, 30):
        # Slight variation around 15.5 to avoid constant detection
        load_minutes[minute] = 15.5 + 0.001 * (minute % 5)
    for minute in range(30, 60):
        # Slight variation around 14.75
        load_minutes[minute] = 14.75 + 0.001 * (minute % 5)
    for minute in range(60, 90):
        # Slight variation around 14.0
        load_minutes[minute] = 14.0 + 0.001 * (minute % 5)
    for minute in range(90, 120):
        # Slight variation around 13.0
        load_minutes[minute] = 13.0 + 0.001 * (minute % 5)
    for minute in range(120, 240):
        # Slight variation around 12.0 (extend to 240 to span more periods)
        load_minutes[minute] = 12.0 + 0.001 * (minute % 5)

    # Power data showing consumption pattern
    load_power_data = {}
    for minute in range(0, 30):
        # Varying around 1.5 kW average in first 30 min
        load_power_data[minute] = 1500.0 + 150.0 * ((minute % 3) - 1)  # Varies: 1350, 1500, 1650, repeat
    for minute in range(30, 60):
        # Varying around 1.5 kW average in second 30 min
        load_power_data[minute] = 1500.0 + 150.0 * ((minute % 3) - 1)
    for minute in range(60, 90):
        # Varying around 2.0 kW average in third 30 min
        load_power_data[minute] = 2000.0 + 200.0 * ((minute % 3) - 1)  # Varies: 1800, 2000, 2200, repeat
    for minute in range(90, 120):
        # Varying around 2.0 kW average in fourth 30 min
        load_power_data[minute] = 2000.0 + 200.0 * ((minute % 3) - 1)
    for minute in range(120, 240):
        # Varying around 1.0 kW average in remaining periods
        load_power_data[minute] = 1000.0 + 100.0 * ((minute % 3) - 1)  # Varies: 900, 1000, 1100, repeat

    result = fetch.fill_load_from_power(load_minutes, load_power_data)

    # Check that load is highest at minute 0 (now) and decreases going backwards
    assert result[0] >= result[29], "Load at minute 0 should be >= minute 29"
    assert result[29] >= result[30], "Load at minute 29 should be >= minute 30"
    assert result[30] >= result[59], "Load at minute 30 should be >= minute 59"
    assert result[59] >= result[60], "Load at minute 59 should be >= minute 60"
    assert result[60] >= result[89], "Load at minute 60 should be >= minute 89"
    assert result[89] >= result[90], "Load at minute 89 should be >= minute 90"
    assert result[90] >= result[119], "Load at minute 90 should be >= minute 119"

    # Check that load decreases across 30-minute period boundaries
    assert result[119] >= result[120], "Load should be continuous across period boundary at 120"
    assert result[120] >= result[150], "Load at minute 120 should be >= minute 150"

    # Check that total energy is preserved in first two 30-minute periods (0-59)
    # First 60 minutes: consumption should be ~1.5 kWh
    first_hour_consumption = result[0] - result[59]
    assert abs(first_hour_consumption - 1.5) < 0.5, f"First hour should have ~1.5 kWh consumption, got {dp4(first_hour_consumption)}"

    print(f"✓ Backwards time: minute 0 (now) = {dp4(result[0])} kWh")
    print(f"✓ Backwards time: minute 60 (1h ago) = {dp4(result[60])} kWh")
    print(f"✓ Backwards time: minute 120 (2h ago) = {dp4(result[120])} kWh")
    print("Test 6 PASSED")


def test_fill_load_from_power_data_extends_beyond_load():
    """
    Regression test: power data extends further back in time than load data.

    This simulates the real-world scenario where the load_power sensor has a longer
    history than the load_energy_today sensor (e.g. load sensor installed 27 days ago,
    power sensor installed 28+ days ago).  Previously, max_minute was computed as
    max(load_minutes.keys(), load_power_data.keys()), so the extra 1440 minutes of
    power-only data were iterated.  All those minutes defaulted to 0 in load_minutes
    and triggered a spurious "zero load period" warning every single run.
    """
    print("\n=== Test 7: power data extends beyond load data range (regression) ===")

    fetch = TestFetch()

    # Load data goes back 60 minutes (2 x 30-min periods)
    load_minutes = {}
    for minute in range(0, 61):
        load_minutes[minute] = 10.0 - (minute / 60.0) * 4.0  # 10.0 -> 6.0

    # Power data goes back 1500 minutes (an extra 1440 minutes beyond the load data)
    load_power_data = {}
    for minute in range(0, 1500):
        load_power_data[minute] = 2000.0  # 2 kW constant

    result = fetch.fill_load_from_power(load_minutes, load_power_data)

    # No spurious "zero load period" warning should be logged for the extended range
    zero_period_msgs = [m for m in fetch.log_messages if "zero load" in m.lower() and "period" in m.lower()]
    assert not zero_period_msgs, "Should NOT log zero-load-period warnings for power-data-only range, got: {}".format(zero_period_msgs)

    # Processing should still work correctly within the load data range
    assert result[0] >= result[30], "Load at minute 0 should be >= minute 30"
    assert result[30] >= result[60], "Load at minute 30 should be >= minute 60"

    # Verify that the extra minutes (beyond 60) are NOT inflated into the result
    # They may not exist in the result dict at all, which is the correct behaviour.
    assert 1440 not in result or result[1440] == 0, "Minute 1440 should not be populated from power-only range"

    print("✓ No spurious zero-load warning when power data extends past load data range")
    print("Test 7 PASSED")


def test_fill_load_from_power_quantised_counter_not_double_counted():
    """
    A load counter that only moves in 0.1 kWh steps sits flat between steps while load_power shows
    the real draw. Each plateau is filled from the power, but the counter's own step at the end of the
    plateau already holds that energy, so the filled history must add up to the counter, not about
    twice it, and must never step backwards (#5855)
    """
    print("\n=== Test: quantised counter plateaus are not counted twice ===")

    fetch = TestFetch()

    # 8 hours at a constant 170 W (1.36 kWh); minute 0 is now, the counter rounds down to 0.1 kWh
    minutes = 8 * 60
    load_minutes = {minute: 5.0 + int(0.170 * (minutes - minute) / 60 * 10) / 10.0 for minute in range(0, minutes + 1)}
    load_power_data = {minute: 170.0 for minute in range(0, minutes + 1)}

    result = fetch.fill_load_from_power(load_minutes, load_power_data)

    assert any("periods of zero load" in msg for msg in fetch.log_messages), "Expected the plateaus to be found and filled"
    counter_delta = load_minutes[0] - load_minutes[minutes]
    filled_delta = result[0] - result[minutes]
    assert abs(filled_delta - counter_delta) <= 0.01, "Filled history should add up to the counter ({} kWh), got {} kWh".format(dp4(counter_delta), dp4(filled_delta))
    for minute in range(0, minutes):
        assert result[minute] >= result[minute + 1] - 1e-4, "Cumulative load must not step backwards: minute {} = {} < minute {} = {}".format(minute, result[minute], minute + 1, result[minute + 1])
    print("✓ Counter {} kWh, filled {} kWh".format(dp4(counter_delta), dp4(filled_delta)))
    print("Quantised counter test PASSED")


def test_fill_load_from_power_gap_without_catch_up_is_filled():
    """
    A fine-grained counter (it moves every minute) that sat still for an hour while the power showed
    1 kW has lost readings: a step can't explain a flat hour. It never made them up, so the hour is
    filled from the power and the later minutes lifted by it - while the good hour after the gap keeps
    its own energy (#5855). A counter that didn't exist yet (0.0 before it starts) is left alone.
    """
    print("\n=== Test: a gap a fine counter never makes up is filled from the power ===")

    fetch = TestFetch()

    # 1 kW throughout; the counter rises 1/60 kWh a minute except for minutes 60-119, where it stalled
    load_minutes = {}
    value = 10.0
    for minute in range(180, -1, -1):
        load_minutes[minute] = round(value, 6)
        if not 60 <= minute < 120:
            value += 1.0 / 60
    load_power_data = {minute: 1000.0 for minute in range(0, 181)}

    result = fetch.fill_load_from_power(load_minutes, load_power_data)

    counter_delta = load_minutes[0] - load_minutes[180]
    filled_delta = result[0] - result[180]
    assert abs(filled_delta - 3.0) < 0.02, "3 h at 1 kW is 3.0 kWh (the counter lost the middle hour, {} kWh), got {} kWh".format(dp4(counter_delta), dp4(filled_delta))
    # The good hour after the gap keeps its energy rather than being spread back into the gap
    assert abs((result[0] - result[60]) - 1.0) < 0.02, "The hour after the gap read 1.0 kWh and should keep it, got {} kWh".format(dp4(result[0] - result[60]))

    # A counter that didn't exist yet (0.0 before it starts) keeps its real history: 5 h at 1 kW
    load_minutes = {minute: (0.0 if minute >= 300 else round((300 - minute) / 60, 6)) for minute in range(0, 901)}
    result = fetch.fill_load_from_power(load_minutes, {minute: 1000.0 for minute in range(0, 901)})
    assert abs((result[0] - result[300]) - 5.0) < 0.02 and abs(result[300] - result[900]) < 0.001, "A new counter's 5 kWh should stay where it was counted, got {} kWh after and {} kWh before".format(
        dp4(result[0] - result[300]), dp4(result[300] - result[900])
    )
    for minute in range(0, 180):
        assert result[minute] >= result[minute + 1] - 1e-4, "Cumulative load must not step backwards at minute {}".format(minute)
    print("✓ Counter {} kWh, filled {} kWh".format(dp4(counter_delta), dp4(filled_delta)))
    print("Gap without catch-up test PASSED")


def test_fill_load_from_power_power_reading_high_adds_nothing():
    """
    A load_power sensor that reads 30% high shapes the flat runs but adds no energy to the counter's
    total (#5855)
    """
    print("\n=== Test: load_power reading high adds nothing ===")

    minutes = 8 * 60
    load_minutes = _load_history_through_loader(lambda minute: 5.0 + int(0.1 * (minutes + 60 - minute) / 60 * 10 + 1e-9) / 10.0, minutes, 5)
    fetch = TestFetch()
    result = fetch.fill_load_from_power(load_minutes, {minute: 130.0 for minute in range(0, minutes + 1)})
    counter_delta = load_minutes[0] - load_minutes[minutes]
    filled_delta = result[0] - result[minutes]
    assert abs(filled_delta - counter_delta) < 0.001, "A power sensor reading high should not change the counter's {} kWh, got {} kWh".format(dp4(counter_delta), dp4(filled_delta))
    print("✓ Counter {} kWh, filled {} kWh".format(dp4(counter_delta), dp4(filled_delta)))
    print("Power reading high test PASSED")


def test_fill_load_from_power_gap_with_catch_up_not_double_counted():
    """
    A counter that stalled for two hours and then caught up in one jump already holds the missed
    energy, so the fill spreads it over the gap instead of adding it again (#5855)
    """
    print("\n=== Test: a gap the counter catches up is not counted twice ===")

    fetch = TestFetch()

    # 1 kW throughout; the counter stalls for minutes 60-179 then jumps 2 kWh at minute 59
    load_minutes = {}
    value = 10.0
    for minute in range(240, -1, -1):
        load_minutes[minute] = round(value, 6)
        if minute == 60:
            value += 2.0 + 1.0 / 60
        elif not 60 <= minute < 180:
            value += 1.0 / 60
    load_power_data = {minute: 1000.0 for minute in range(0, 241)}

    result = fetch.fill_load_from_power(load_minutes, load_power_data)

    counter_delta = load_minutes[0] - load_minutes[240]
    filled_delta = result[0] - result[240]
    assert abs(filled_delta - counter_delta) < 0.001, "The counter caught up ({} kWh for about 4 h at 1 kW), so the fill should match it, got {} kWh".format(dp4(counter_delta), dp4(filled_delta))
    for minute in range(0, 240):
        assert result[minute] >= result[minute + 1] - 1e-4, "Cumulative load must not step backwards at minute {}".format(minute)
    print("✓ Filled {} kWh".format(dp4(filled_delta)))
    print("Gap with catch-up test PASSED")


def test_fill_load_from_power_plateau_at_now_takes_power_energy():
    """
    A plateau that runs up to minute 0 has not been counted yet, so it is ramped by the power's
    energy as it stands (#5855)
    """
    print("\n=== Test: a plateau at minute 0 ===")

    fetch = TestFetch()

    # Flat at 6.0 for the last 40 minutes at 600 W, before that rising 0.01 kWh a minute
    load_minutes = {minute: 6.0 for minute in range(0, 40)}
    for minute in range(40, 101):
        load_minutes[minute] = round(6.0 - (minute - 39) * 0.01, 6)
    load_power_data = {minute: 600.0 for minute in range(0, 101)}

    result = fetch.fill_load_from_power(load_minutes, load_power_data)

    # 40 flat minutes at 600 W up to now, not counted yet: 0.39 kWh from the power (39 one-minute steps after the oldest reading)
    assert abs(result[0] - (6.0 + 39 * 0.6 / 60)) < 0.001, "The plateau up to now should be ramped by the power to {}, got minute 0 = {}".format(6.0 + 39 * 0.6 / 60, result[0])
    for minute in range(0, 100):
        assert result[minute] >= result[minute + 1] - 1e-4, "Cumulative load must not step backwards at minute {}".format(minute)
    print("✓ Minute 0 = {}".format(dp4(result[0])))
    print("Plateau at now test PASSED")


def _load_history_through_loader(counter_at, minutes, poll_minutes):
    """Build load_today history readings every poll_minutes and load it the way Predbat does (minute_data)"""
    now = datetime(2026, 10, 30, 12, 0, tzinfo=timezone.utc)
    history = []
    for minute in range(minutes, -1, -poll_minutes):
        history.append({"state": str(counter_at(minute)), "last_updated": (now - timedelta(minutes=minute)).isoformat(), "attributes": {"unit_of_measurement": "kWh"}})
    load_minutes, _ = minute_data(history, 1, now, "state", "last_updated", backwards=True, smoothing=True, clean_increment=True, required_unit="kWh", interpolate=True)
    return {minute: value for minute, value in load_minutes.items() if minute <= minutes}


def test_fill_load_from_power_reported_every_few_minutes():
    """
    Through the real loader, a counter that reports every 5 minutes has each step spread over those
    5 minutes, so the energy of the flat run before it shows up over several minutes, not one. The fill
    must still match the counter, for a 0.1 kWh-step counter and for a stall it catches up (#5855)
    """
    print("\n=== Test: counters reported every 5 minutes, through minute_data ===")

    # 100 W for 8 h on a 0.1 kWh-step counter: true 0.8 kWh
    minutes = 8 * 60
    load_minutes = _load_history_through_loader(lambda minute: 5.0 + int(0.1 * (minutes + 60 - minute) / 60 * 10 + 1e-9) / 10.0, minutes, 5)
    fetch = TestFetch()
    result = fetch.fill_load_from_power(load_minutes, {minute: 100.0 for minute in range(0, minutes + 1)})
    filled_delta = result[0] - result[minutes]
    assert abs(filled_delta - 0.8) < 0.001, "100 W for 8 h is 0.8 kWh, got {} kWh".format(dp4(filled_delta))
    for minute in range(0, minutes):
        assert result[minute] >= result[minute + 1] - 1e-4, "Cumulative load must not step backwards at minute {}".format(minute)
    print("✓ Quantised counter: filled {} kWh".format(dp4(filled_delta)))

    # 1 kW for 4 h, the counter stalls for 2 h (minutes 60-179) and then catches up: true 4.0 kWh
    def stalled(minute):
        """Counter reading at a minute ago: stalled for minutes 60-179, caught up from minute 59"""
        if minute >= 180:
            return 10.0 + (240 - minute) / 60
        if minute >= 60:
            return 11.0
        return 11.0 + 2.0 + (60 - minute) / 60

    load_minutes = _load_history_through_loader(stalled, 240, 5)
    fetch = TestFetch()
    result = fetch.fill_load_from_power(load_minutes, {minute: 1000.0 for minute in range(0, 241)})
    filled_delta = result[0] - result[240]
    assert abs(filled_delta - 4.0) < 0.02, "1 kW for 4 h is 4.0 kWh and the counter caught up, got {} kWh".format(dp4(filled_delta))
    print("✓ Stall caught up: filled {} kWh".format(dp4(filled_delta)))

    # Every 40 minutes, the counter's rise after each flat run lasts two readings (80 minutes): it must all
    # be counted against the flat run, or the part left out is added again
    load_minutes = _load_history_through_loader(lambda minute: 5.0 + int(0.1 * (minutes + 60 - minute) / 60 * 10 + 1e-9) / 10.0, minutes, 40)
    fetch = TestFetch()
    result = fetch.fill_load_from_power(load_minutes, {minute: 100.0 for minute in range(0, minutes + 1)})
    counter_delta = load_minutes[0] - load_minutes[minutes]
    filled_delta = result[0] - result[minutes]
    assert abs(filled_delta - 0.8) < 0.01, "Every 40 minutes: 100 W for 8 h is 0.8 kWh (counter {} kWh), got {} kWh".format(dp4(counter_delta), dp4(filled_delta))
    print("✓ Reported every 40 minutes: counter {} kWh, filled {} kWh".format(dp4(counter_delta), dp4(filled_delta)))
    print("Reported every few minutes test PASSED")


def test_load_counter_quantum():
    """
    The load counter's step is found from the gaps between the levels it sits at, including when two
    flat stretches are several steps apart; a counter that never sits still reads as fine (#5855)
    """
    print("\n=== Test: load counter step size ===")

    fetch = TestFetch()
    # 0.1 kWh steps, flat for 40 minutes between each
    coarse = {minute: 5.0 + 0.1 * ((600 - minute) // 40) for minute in range(0, 601)}
    assert abs(fetch.load_counter_quantum(coarse, 600) - 0.1) < 1e-9, "Expected 0.1 kWh steps, got {}".format(fetch.load_counter_quantum(coarse, 600))
    # 0.01 kWh steps, but flat stretches 16 and 17 steps apart
    levels = [5.0, 5.16, 5.33, 5.49, 5.66, 5.82]
    sparse = {}
    for index, level in enumerate(levels):
        for minute in range(index * 60, index * 60 + 10):
            sparse[600 - minute] = level
        for minute in range(index * 60 + 10, index * 60 + 60):
            sparse[600 - minute] = round(level + (levels[min(index + 1, len(levels) - 1)] - level) * (minute - index * 60 - 9) / 51, 6)
    sparse = {minute: value for minute, value in sparse.items() if minute >= 0}
    assert abs(fetch.load_counter_quantum(sparse, max(sparse)) - 0.01) < 1e-9, "Expected 0.01 kWh steps from gaps of 0.16/0.17, got {}".format(fetch.load_counter_quantum(sparse, max(sparse)))
    # A fine counter that only sits still where it stalled twice: one-off gaps say nothing about its step
    stalled = {}
    value = 10.0
    for minute in range(600, -1, -1):
        stalled[minute] = round(value, 6)
        if not (100 <= minute < 160 or 400 <= minute < 460):
            value += 1.0 / 60
    assert fetch.load_counter_quantum(stalled, 600) == 0.0, "Two stalls on a fine counter should not read as a step, got {}".format(fetch.load_counter_quantum(stalled, 600))
    result = fetch.fill_load_from_power(stalled, {minute: 1000.0 for minute in range(0, 601)})
    assert abs((result[0] - result[600]) - 10.0) < 0.05, "Both stalls should be filled: 10 h at 1 kW is 10.0 kWh, got {}".format(dp4(result[0] - result[600]))
    # Moves every minute: as fine as the history shows
    fine = {minute: 10.0 - minute / 60 for minute in range(0, 601)}
    assert fetch.load_counter_quantum(fine, 600) == 0.0, "A counter that never sits still should read as fine"
    print("Load counter step size test PASSED")


def test_fill_load_from_power_negative_power_corrupts_load_total():
    """
    Regression test: negative power values in a zero-load period corrupt the day total.

    Phase 1 (zero-period fill) does not clamp negative power values to zero before
    accumulating amount_to_fill.  When the power sensor reports negative readings
    (e.g. net solar export exceeds house load), amount_to_fill becomes negative and
    is added to all recent cumulative-load entries via the "fill to start" loop,
    reducing result[0] below its true value.

    Phase 2 has the same mismatch: integrated_energy clamps negatives to 0 (line
    with max(..., 0)), inflating scale_factor, but the running_total update uses the
    raw negative power, so the period subtotal no longer matches the original load data.

    Expected: result[0] - result[max_minute] should match the original load data
    total regardless of whether power sensor values are positive or negative.
    """
    print("\n=== Test 9: Negative power corrupts load total (regression) ===")

    fetch = TestFetch()

    # 60 minutes of load data.
    # Minutes 0-30: all 10.0 kWh (sensor stuck for ~30 min, triggers Phase 1 zero-period fill).
    # Minutes 31-60: linear decrease from ~9.93 down to 8.0 (normal cumulative data).
    load_minutes = {}
    for minute in range(0, 31):
        load_minutes[minute] = 10.0
    for minute in range(31, 61):
        load_minutes[minute] = 10.0 - (minute - 30) * (2.0 / 30)  # 9.933 → 8.0

    expected_total = load_minutes[0] - load_minutes[60]  # 10.0 - 8.0 = 2.0 kWh

    # Power sensor with mostly negative values (net solar export dominating).
    # One small positive value every 10 minutes so Phase 1's has_power check passes.
    load_power_data = {}
    for minute in range(0, 61):
        if minute % 10 == 0:
            load_power_data[minute] = 500.0  # Small positive (ensures has_power is True)
        else:
            load_power_data[minute] = -3000.0  # Negative (solar export exceeds house load)

    result = fetch.fill_load_from_power(load_minutes, load_power_data)

    actual_total = result[0] - result[60]

    print(f"  Expected total: {expected_total:.4f} kWh")
    print(f"  Actual total:   {actual_total:.4f} kWh")
    print(f"  result[0]:      {result[0]:.4f} kWh  (should be ~10.0)")
    print(f"  result[60]:     {result[60]:.4f} kWh (should be ~8.0)")

    assert abs(actual_total - expected_total) < 0.5, (
        f"Load total corrupted by negative power data: " f"expected {expected_total:.4f} kWh, got {actual_total:.4f} kWh " f"(delta {actual_total - expected_total:+.4f}). " f"Negative power values must be clamped to zero in both Phase 1 and Phase 2."
    )

    print("Test 9 PASSED")


def check_load_warnings(fetch, now, gaps, expected, minutes=240, watts=600, power_minutes=None):
    """Feed a fresh backwards series. Each pair gives the oldest and newest reading of a hold, in minutes ago."""
    fetch.now_utc = now
    load = {m: (minutes - m - sum(max(0, start - max(m, end)) for start, end in gaps)) / 100 for m in range(minutes + 1)}
    power = {m: watts for m in range((minutes if power_minutes is None else power_minutes) + 1)}
    before = load.copy()
    fetch.log_messages.clear()
    result = fetch.fill_load_from_power(load, power)
    warnings = [s for s in fetch.log_messages if s.startswith("Warn: Found") and "periods of zero load" in s]
    details = [s for s in fetch.log_messages if s.startswith("Zero load period")]
    assert len(warnings) == int(bool(expected)), f"{now} {gaps}: expected {expected} new periods, got {warnings}"
    if expected:
        assert f"Found {expected} periods" in warnings[0], warnings
    assert len(details) == min(5, expected), details
    assert load == before, "The input counter changed"
    if watts == 600 and power_minutes is None and minutes == 240 and all(start < minutes and start - end >= 31 for start, end in gaps):
        assert result == {m: (minutes - m) / 100 for m in load}, "A repeated fill must still reconstruct every minute"
    return details


def test_load_warning_changes():
    """Distinguish new, recurring, extending and replaced runs even when the count stays the same."""
    fetch = TestFetch()
    now = datetime(2026, 1, 15, 23, 55, tzinfo=timezone.utc)
    later = now + timedelta(minutes=5)
    check_load_warnings(fetch, now, [(180, 120)], 1)
    check_load_warnings(fetch, later, [(185, 125)], 0)
    details = check_load_warnings(fetch, later, [(185, 125), (80, 40)], 1)
    assert "(40 minutes)" in details[0], details
    check_load_warnings(fetch, later, [(80, 40)], 0)
    check_load_warnings(fetch, later, [(185, 125)], 1)
    check_load_warnings(fetch, later, [], 0)
    check_load_warnings(fetch, later, [(185, 125)], 1)
    check_load_warnings(fetch, later, [(195, 125)], 1)
    check_load_warnings(fetch, later, [(185, 125)], 1)
    check_load_warnings(fetch, later, [(40, 0)], 1)
    check_load_warnings(fetch, later + timedelta(minutes=5), [(45, 0)], 0)
    check_load_warnings(fetch, later + timedelta(minutes=10), [(50, 5)], 0)
    check_load_warnings(TestFetch(), later, [(40, 0)], 1)

    # A delayed ML scan taken before the run reached the threshold cannot clear a newer warning.
    fetch = TestFetch()
    check_load_warnings(fetch, later, [(30, 0)], 1)
    check_load_warnings(fetch, now, [(25, 0)], 0)
    check_load_warnings(fetch, later + timedelta(minutes=5), [(35, 0)], 0)


def test_load_warning_history():
    """ML, prediction and tariff comparison share the fill with different history lengths."""
    fetch = TestFetch()
    now = datetime(2026, 1, 15, 12, tzinfo=timezone.utc)
    gaps = [(180, 120), (80, 40)]
    check_load_warnings(fetch, now, gaps, 2, minutes=480)
    for minutes in (110, 60, 240, 480):
        check_load_warnings(fetch, now, gaps, 0, minutes=minutes)
    check_load_warnings(fetch, now, [(180, 120), (75, 35)], 1)
    check_load_warnings(fetch, now, gaps, 1)
    # A failed read, no load, a truncated power history and a flat padded history cannot prove recovery.
    fetch.fill_load_from_power({m: m for m in range(241)}, {})
    fetch.fill_load_from_power({}, {0: 600})
    check_load_warnings(fetch, now, gaps, 0, power_minutes=20)
    fetch.fill_load_from_power({0: 1.0, 80: 0.2, 180: 0.1, 240: 0}, {0: 600})
    check_load_warnings(fetch, now, gaps, 0, minutes=180)
    fetch.fill_load_from_power(dict.fromkeys(range(241), 0), dict.fromkeys(range(241), 600))
    for watts in (0, -600):
        check_load_warnings(fetch, now, gaps, 0, watts=watts)
    check_load_warnings(fetch, now, gaps, 0)
    # A complete clean read can re-arm a gap previously seen in a longer history.
    check_load_warnings(fetch, now, [], 0)
    check_load_warnings(fetch, now, gaps, 2)
    check_load_warnings(fetch, now + timedelta(minutes=60), [(240, 180)], 0)
    check_load_warnings(fetch, now + timedelta(minutes=240), [], 0)
    assert not fetch.load_power_warned, "Expired gaps retained"


def test_load_warning_boundaries():
    """A short view must not evict a wider observation or claim recovery at its oldest sample."""
    fetch = TestFetch()
    now = datetime(2026, 1, 15, 12, tzinfo=timezone.utc)

    def scan(t, width, present=True):
        """Observe the same historical onset t minutes later."""
        fetch.now_utc = now + timedelta(minutes=t)
        load = {m: (width - m - (max(0, 180 + t - max(m, 120 + t)) if present else 0)) / 100 for m in range(width + 1)}
        fetch.log_messages.clear()
        fetch.fill_load_from_power(load, dict.fromkeys(load, 600))
        return sum(line.startswith("Warn: Found") for line in fetch.log_messages)

    # Widen exactly at the old expiry, then read a shorter window.
    assert [scan(0, 240), scan(60, 480), scan(65, 120, False), scan(70, 480)] == [1, 0, 0, 0]
    # A delayed positive must not let an older clean scan erase a later report.
    assert [scan(10, 480), scan(15, 480, False), scan(75, 480)] == [0, 0, 0]
    # The oldest sample cannot prove recovery. Expire at the full 480 minutes.
    assert [scan(80, 260, False), scan(85, 480)] == [0, 0]
    assert [scan(300, 120, False), scan(305, 600)] == [0, 1]
    assert [scan(310, 600, False), scan(315, 600)] == [0, 1]
    scan(-360, 120, False)
    assert not fetch.load_power_warned
    for elapsed in range(30, 241, 5):
        check_load_warnings(fetch, now + timedelta(minutes=elapsed), [(elapsed, 0)], int(elapsed == 30), minutes=480)


def test_load_warning_partial_sensors():
    """A missing member of a sum changes its apparent onset without changing either meter."""
    now = datetime(2026, 1, 15, 12, tzinfo=timezone.utc)
    sensors = ["sensor.main", "sensor.other"]

    def history(entity_id, days, **kwargs):
        """The two counters freeze at 22:30 and 23:00 before resetting at midnight."""
        backfill = entity_id == "predbat.load_energy_h0"
        if entity_id in missing:
            return []
        records = []
        for back in range(5760 if backfill else 2880, -1, -5):
            stamp = fetch.now_utc - timedelta(minutes=back)
            value = stamp.hour * 60 + stamp.minute
            if backfill:
                value = 6000 - back
            elif stamp.day == 14 and not clean:
                value = min(value, 1350 if aligned or entity_id == sensors[0] else 1380)
            records.append({"state": str(value / 100), "last_updated": stamp.isoformat(), "attributes": {"unit_of_measurement": "kWh"}})
        return [records]

    partial = sensors[1:]
    for views in ([[], partial] * 3, [partial, []] * 3):
        fetch = TestFetch()
        fetch.get_arg = lambda key, default=None, **kwargs: sensors if key == "load_today" else default
        fetch.get_history_wrapper = history
        fetch.max_days_previous = 4
        fetch.prefix = "predbat"
        fetch.local_tz = timezone.utc
        counts = []
        # Both meters confirm the partial onset, recover, then show the hold again either side of a read with only backfill.
        for i, missing in enumerate(views + [[], [], [], sensors, []]):
            aligned, clean = i >= 6, i == 7
            fetch.now_utc = now + timedelta(minutes=5 * i)
            fetch.log_messages.clear()
            if i < 2:
                load, _ = fetch.minute_data_load(fetch.now_utc, "load_today", 4, required_unit="kWh", interpolate=True, pad=False)
            else:
                fetch.minutes_now = fetch.now_utc.hour * 60 + fetch.now_utc.minute
                fetch.fetch_load_today()
                # Copying a partial sum or backfill alone must not turn it into evidence of recovery.
                load = fetch.load_minutes.copy()
                assert fetch.load_minutes_age == 4 and load[0] > load[1440], "Expected measured backfill"
            fetch.fill_load_from_power(load, dict.fromkeys(range(1441), 600))
            assert sum("Unable to fetch history for sensor." in line for line in fetch.log_messages) == len(missing)
            counts.append(sum(line.startswith("Warn: Found") for line in fetch.log_messages))
        assert counts[:8] == [1, 1, 0, 0, 0, 0, 0, 0], counts
        assert counts[8:] == [1, 0, 0], counts[8:]  # Backfill alone cannot establish recovery.


def test_load_warning_lock():
    """Two concurrent readers must check and remember the same onset under the instance lock."""
    from concurrent.futures import ThreadPoolExecutor

    fetch = TestFetch()
    fetch.now_utc = datetime(2026, 1, 15, 12, tzinfo=timezone.utc)
    ready = threading.Barrier(2, timeout=30)
    load = {m: (240 - max(45, m)) / 100 for m in range(241)}

    class Reports(dict):
        """Check the critical section even if the scheduler runs one reader to completion."""

        def __contains__(self, start):
            """Check that looking up a report is protected."""
            assert fetch.load_power_warn_lock.locked(), "Unprotected warning lookup"
            return super().__contains__(start)

        def __setitem__(self, start, value):
            """Check that recording a report is protected."""
            assert fetch.load_power_warn_lock.locked(), "Unprotected warning update"
            super().__setitem__(start, value)

    def read():
        """Start both fills together without relying on a sleep."""
        ready.wait()
        return fetch.fill_load_from_power(load, dict.fromkeys(load, 600))

    fetch.load_power_warned = Reports()
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(read), pool.submit(read)
        assert first.result() == second.result()
    assert sum(line.startswith("Warn: Found") for line in fetch.log_messages) == 1


def test_load_warning_threads():
    """An ML read begun before a hold must not retire a newer prediction's warning when it finishes."""
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from load_ml_component import LoadMLComponent
    from tests.test_fetch_sensor_data import _run_fetch
    from unit_test import create_predbat

    base = create_predbat()
    fetch = base.fetch_sensor_data
    start = datetime(2026, 1, 15, 12, tzinfo=timezone.utc)
    waiting, resume = threading.Event(), threading.Event()
    logs = []

    def history(now, name, *args, **kwargs):
        """Pause ML at its power read while the main loop observes the first eight minutes of a hold."""
        if name == "load_power":
            if now == start:
                waiting.set()
                assert resume.wait(30)
            return dict.fromkeys(range(241), 600), 1
        age = int((now - start).total_seconds() // 60) - 2
        return {m: (240 - max(age, m)) / 100 for m in range(241)}, 1

    def count():
        """Count just the target warning between synchronisation points."""
        total = sum(line.startswith("Warn: Found") and "periods of zero load" in line for line in logs)
        logs.clear()
        return total

    def interleave(save):
        """Run both production fetch paths on the same instance with a fixed completion order."""
        base.update_time(now=start)
        ml = LoadMLComponent(base, load_ml_enable=True, load_ml_max_days_history=1)
        with ThreadPoolExecutor(max_workers=1) as worker:
            pending = worker.submit(asyncio.run, ml._fetch_load_data())
            try:
                assert waiting.wait(30)
                base.update_time(now=start + timedelta(minutes=10))
                fetch(save=True)
                counts = [count()]
            finally:
                resume.set()
            assert pending.result()[0]
        counts.append(count())
        base.update_time(now=start + timedelta(minutes=15))
        fetch(save=True)
        counts.append(count())
        assert counts == [1, 0, 0], counts

    args = dict(load_today="sensor.energy", load_power="sensor.power", load_filter_threshold=5, car_charging_hold=False, timezone="Europe/London")
    _run_fetch(base, args=args, logs=logs, patches=dict(fetch_sensor_data=interleave, minute_data_load=history, load_forecast_only=True))
    assert base.load_power_warned and not create_predbat().load_power_warned


def test_load_warning_clocks():
    """Use real elapsed minutes across both clock changes, including two distinct local 01:10 starts."""
    import pytz

    zone = pytz.timezone("Europe/London")
    for month, day in [(3, 29), (10, 25)]:
        fetch = TestFetch()
        now = datetime(2026, month, day, 0, 55, tzinfo=timezone.utc)
        check_load_warnings(fetch, now.astimezone(zone), [(180, 120)], 1)
        check_load_warnings(fetch, (now + timedelta(minutes=5)).astimezone(zone), [(185, 125)], 0)
    now = datetime(2026, 10, 25, 2, tzinfo=timezone.utc).astimezone(zone)
    check_load_warnings(fetch, now, [(110, 75)], 1)
    check_load_warnings(fetch, now, [(110, 75), (50, 15)], 1)


def test_load_warning_limit():
    """Remember all runs, even when a newly discovered one falls beyond the first five."""
    fetch = TestFetch()
    now = datetime(2026, 1, 15, tzinfo=timezone.utc)
    gaps = [(m, m - 40) for m in range(60, 361, 60)]
    check_load_warnings(fetch, now, gaps, 6, minutes=480)
    check_load_warnings(fetch, now, gaps, 0, minutes=480)
    details = check_load_warnings(fetch, now, gaps + [(420, 380)], 1, minutes=480)
    assert "(380 minutes)" in details[0], details


def test_load_warning_snapshot(my_predbat):
    """The live lock and warning history must never be written to a debug snapshot."""
    now = datetime(2026, 1, 15, tzinfo=timezone.utc)
    load = {m: max(0, 60 - m) + max(0, 180 - max(120, m)) for m in range(181)}
    power = dict.fromkeys(load, 600)
    my_predbat.fill_load_from_power(load, power, load_time=now)
    assert set(my_predbat.load_power_warned) == {int(now.timestamp() // 60) - 120}
    dump = my_predbat.create_debug_yaml(write_file=False)
    assert "load_power_warned" not in dump and "load_power_warn_lock" not in dump


def run_all_tests(my_predbat=None):
    """Run all tests"""
    print("\n" + "=" * 60)
    print("Running fill_load_from_power tests")
    print("=" * 60)

    try:
        test_load_warning_changes()
        test_load_warning_history()
        test_load_warning_boundaries()
        test_load_warning_partial_sensors()
        test_load_warning_lock()
        test_load_warning_threads()
        test_load_warning_clocks()
        test_load_warning_limit()
        if my_predbat is not None:
            test_load_warning_snapshot(my_predbat)
        test_fill_load_from_power_basic()
        test_fill_load_from_power_no_power_data()
        test_fill_load_from_power_partial_power_data()
        test_fill_load_from_power_single_minute_period()
        test_fill_load_from_power_zero_load()
        test_fill_load_from_power_backwards_time()
        test_fill_load_from_power_data_extends_beyond_load()
        test_fill_load_from_power_distorted_power_inflation()
        test_fill_load_from_power_negative_power_corrupts_load_total()
        test_load_counter_quantum()
        test_fill_load_from_power_quantised_counter_not_double_counted()
        test_fill_load_from_power_gap_without_catch_up_is_filled()
        test_fill_load_from_power_power_reading_high_adds_nothing()
        test_fill_load_from_power_gap_with_catch_up_not_double_counted()
        test_fill_load_from_power_plateau_at_now_takes_power_energy()
        test_fill_load_from_power_reported_every_few_minutes()

        print("\n" + "=" * 60)
        print("✅ ALL TESTS PASSED")
        print("=" * 60)
        return 0  # Return 0 for success
    except AssertionError as e:
        print("\n" + "=" * 60)
        print(f"❌ TEST FAILED: {e}")
        print("=" * 60)
        return 1  # Return 1 for failure
    except Exception as e:
        print("\n" + "=" * 60)
        print(f"❌ ERROR: {e}")
        import traceback

        traceback.print_exc()
        print("=" * 60)
        return 1  # Return 1 for error


def test_fill_load_from_power_distorted_power_inflation():
    """
    Regression test for issue #3692: ML load actual ~2x real consumption.

    When load_power data is loaded via minute_data_load with clean_increment=True,
    clean_incrementing_reverse treats the fluctuating instantaneous power (W) values
    as a cumulative sensor and accumulates all positive increments into an ever-growing
    series.  fill_load_from_power Phase 1 (zero-period filling) then integrates these
    inflated values, bumping all more-recent cumulative entries by the total inflated
    fill.  Phase 2 preserves these bumped endpoints, so the overall energy
    (data[0] - data[max]) is inflated even though per-window redistribution is correct.

    This test verifies that:
    1. clean_incrementing_reverse grossly distorts non-cumulative power data
    2. fill_load_from_power with distorted power inflates the total cumulative energy
    3. fill_load_from_power with correct power produces a reasonable total
    """
    print("\n=== Test 8: Power data distortion causes load inflation (issue #3692) ===")

    from utils import clean_incrementing_reverse

    fetch = TestFetch()

    # Simulate 240 minutes (4 hours) of load data with a 60-minute flat (zero) period
    # from minute 60 to minute 120. Backwards format: minute 0 is now (highest value).
    load_minutes = {}
    # Minute 0-59: smooth ramp (0.05 kWh/min consumed)
    for minute in range(0, 60):
        load_minutes[minute] = 15.0 - minute * 0.05
    # Minute 60-120: flat at 12.0 kWh (sensor didn't increment - zero period)
    for minute in range(60, 121):
        load_minutes[minute] = 12.0
    # Minute 121-240: smooth ramp
    for minute in range(121, 241):
        load_minutes[minute] = 12.0 - (minute - 120) * 0.05

    total_original = load_minutes[0] - load_minutes[240]

    # Realistic fluctuating power data (~600W, varying 300-900W) -
    # this is what minute_data_load should return when clean_increment=False
    correct_power_data = {}
    for minute in range(241):
        correct_power_data[minute] = 600.0 + 100.0 * ((minute % 7) - 3)

    # Simulate the bug: clean_incrementing_reverse on non-cumulative power data
    distorted_power_data = clean_incrementing_reverse(correct_power_data)

    # Verify distortion magnitude
    max_correct = max(correct_power_data.values())
    max_distorted = max(distorted_power_data.values())
    print(f"  Max correct power: {max_correct:.0f}W, Max distorted: {max_distorted:.0f}W")
    assert max_distorted > max_correct * 10, f"Distorted power should be >>10x correct; got {max_distorted:.0f} vs {max_correct:.0f}"

    # Run fill_load_from_power with CORRECT power data
    result_correct = fetch.fill_load_from_power(load_minutes.copy(), correct_power_data)

    # Run fill_load_from_power with DISTORTED power data (the bug)
    result_distorted = fetch.fill_load_from_power(load_minutes.copy(), distorted_power_data)

    # Check total energy (data[0] - data[max]): the Phase 1 bump inflates data[0]
    total_correct = result_correct[0] - result_correct.get(240, result_correct.get(239, 0))
    total_distorted = result_distorted[0] - result_distorted.get(240, result_distorted.get(239, 0))

    print(f"  Total energy original:           {total_original:.2f} kWh")
    print(f"  Total energy (correct power):    {total_correct:.2f} kWh")
    print(f"  Total energy (distorted power):  {total_distorted:.2f} kWh")
    print(f"  Inflation ratio (distorted/orig): {total_distorted / total_original:.2f}x")

    # Correct power fill should add a reasonable amount (60 min at ~600W = ~0.6 kWh)
    correct_fill_excess = total_correct - total_original
    assert correct_fill_excess < 2.0, f"Correct fill should add <2 kWh over original; added {correct_fill_excess:.2f}"

    # Distorted power fill should cause significant inflation (the bug)
    distorted_fill_excess = total_distorted - total_original
    assert distorted_fill_excess > 2.0, f"Distorted fill should inflate by >2 kWh; only added {distorted_fill_excess:.2f}. " "If this assertion fails, Phase 2 may be fully correcting Phase 1 and the bug " "mechanism is different than expected."

    # The distorted total should be noticeably larger than the correct total
    assert total_distorted > total_correct * 1.2, f"Distorted total ({total_distorted:.2f}) should be >1.2x correct ({total_correct:.2f})"

    print("  PASS: Distorted power data causes measurable cumulative inflation")


if __name__ == "__main__":
    success = run_all_tests()
    sys.exit(0 if success else 1)
