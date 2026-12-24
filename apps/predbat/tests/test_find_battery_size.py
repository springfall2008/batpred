# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

from tests.test_infra import TestHAInterface
from predbat import PredBat
from inverter import Inverter
from datetime import timedelta
from const import BATTERY_SIZE_RETRY_MINUTES


def setup_predbat(my_predbat):
    """
    Setup Predbat for testing
    """
    my_predbat.args["soc_percent"] = ["sensor.soc_percent"]
    my_predbat.args["battery_power"] = ["sensor.battery_power"]
    my_predbat.args["battery_power_invert"] = [False]
    my_predbat.debug_enable = True  # Enable debug for more info


def create_test_history_data(my_predbat, num_days=2, battery_size_kwh=10.0, power_scale=1.0):
    """
    Create mock history data for testing find_battery_size

    power_scale multiplies the battery power reported to Predbat but not the energy the SoC follows, as a mis-scaled
    power sensor would (#6454)

    Creates realistic battery charging data with:
    - SoC percentage data that transitions based on actual power added
    - Battery power data (negative = charging)

    History data is indexed by minutes in the past (0 = now, higher = older)
    """
    ha = my_predbat.ha_interface
    base_time = my_predbat.midnight_utc - timedelta(days=num_days)

    # Create history data structure for each sensor
    history_dict = {"sensor.soc_percent": [], "sensor.battery_power": []}
    ha.dummy_items["sensor.soc_percent"] = 100
    ha.dummy_items["sensor.battery_power"] = -2600

    total_minutes = num_days * 24 * 60

    # Use charge power above 90% of max to be detected by algorithm
    max_power_w = 2600
    charge_power_w = max_power_w * 0.94  # 2444W

    # Generate data for each minute going forwards in time from base_time
    current_soc = 20.0  # Start at 20%

    for minutes in range(0, total_minutes, 5):
        timestamp = base_time + timedelta(minutes=minutes)
        timestamp_str = timestamp.strftime("%Y-%m-%dT%H:%M:%S%z")

        hour = timestamp.hour

        # Determine if we're in a charging period
        # Morning charge: 2am-4am (120 minutes) - charges ~49% for 10kWh battery
        if 2 <= hour < 4:
            battery_power = -charge_power_w
            # Calculate SoC increase for this 5-minute interval
            energy_added_wh = charge_power_w * 5 / 60.0  # Wh for 5 minutes
            soc_increase = (energy_added_wh / (battery_size_kwh * 1000.0)) * 100.0
            current_soc = min(100.0, current_soc + soc_increase)

        elif 18 <= hour < 20:
            # Evening charge: 6pm-8pm (120 minutes)
            battery_power = -charge_power_w
            energy_added_wh = charge_power_w * 5 / 60.0
            soc_increase = (energy_added_wh / (battery_size_kwh * 1000.0)) * 100.0
            current_soc = min(100.0, current_soc + soc_increase)

        else:
            # Idle period
            battery_power = 0
            # Reset SoC to 20% before next charge session
            if hour == 1 or hour == 17:
                current_soc = 20.0

        soc_rounded = round(current_soc)

        history_dict["sensor.soc_percent"].append({"state": str(soc_rounded), "last_updated": timestamp_str, "attributes": {"unit_of_measurement": "%"}})
        history_dict["sensor.battery_power"].append({"state": round(battery_power * power_scale, 1), "last_updated": timestamp_str, "attributes": {"unit_of_measurement": "W"}})

    def mock_get_history(entity_id, now=None, days=30):
        if entity_id in history_dict:
            return [history_dict[entity_id]]
        return None

    my_predbat.ha_interface.get_history = mock_get_history


def create_test_history_data_soc_kw(my_predbat, num_days=2, battery_size_kwh=10.0):
    """
    Like create_test_history_data but exposes soc_kw (kWh absolute) instead of soc_percent.
    The find_battery_size code infers soc_max from the observed maximum kWh value, so the
    charging cycles must reach 100% (battery_size_kwh) at least once so that soc_max is
    accurately calibrated and percentage-based estimates are correct.
    """
    ha = my_predbat.ha_interface
    base_time = my_predbat.midnight_utc - timedelta(days=num_days)

    history_dict = {"sensor.soc_kw": [], "sensor.battery_power": []}
    ha.dummy_items["sensor.soc_kw"] = battery_size_kwh
    ha.dummy_items["sensor.battery_power"] = -2600

    total_minutes = num_days * 24 * 60
    max_power_w = 2600
    charge_power_w = max_power_w * 0.94  # above 90% threshold

    # Start near-empty so the 5-hour charge window reaches 100%, giving an accurate
    # observed soc_max for percentage derivation.
    current_soc_kwh = battery_size_kwh * 0.05  # Start at 5%

    for minutes in range(0, total_minutes, 5):
        timestamp = base_time + timedelta(minutes=minutes)
        timestamp_str = timestamp.strftime("%Y-%m-%dT%H:%M:%S%z")
        hour = timestamp.hour

        # Morning charge: 00:00–05:00 (5 hours). At 2444 W that adds ~12.2 kWh,
        # which is more than enough to top up a 10 kWh battery from 5%.
        if 0 <= hour < 5:
            battery_power = -charge_power_w
            energy_added_kwh = charge_power_w * 5 / 60.0 / 1000.0
            current_soc_kwh = min(battery_size_kwh, current_soc_kwh + energy_added_kwh)
        # Evening charge: 18:00–23:00 (same logic)
        elif 18 <= hour < 23:
            battery_power = -charge_power_w
            energy_added_kwh = charge_power_w * 5 / 60.0 / 1000.0
            current_soc_kwh = min(battery_size_kwh, current_soc_kwh + energy_added_kwh)
        else:
            battery_power = 0
            # Reset to near-empty before each charge session
            if hour == 17:
                current_soc_kwh = battery_size_kwh * 0.05

        history_dict["sensor.soc_kw"].append({"state": str(round(current_soc_kwh, 3)), "last_updated": timestamp_str, "attributes": {"unit_of_measurement": "kWh"}})
        history_dict["sensor.battery_power"].append({"state": round(battery_power, 1), "last_updated": timestamp_str, "attributes": {"unit_of_measurement": "W"}})

    def mock_get_history(entity_id, now=None, days=30):
        if entity_id in history_dict:
            return [history_dict[entity_id]]
        return None

    my_predbat.ha_interface.get_history = mock_get_history


def create_test_history_data_with_soc_glitches(my_predbat, battery_size_kwh=10.0):
    """
    Create one real charge period plus short SoC jumps that should be rejected.
    """
    ha = my_predbat.ha_interface
    base_time = my_predbat.midnight_utc - timedelta(hours=8)

    history_dict = {"sensor.soc_percent": [], "sensor.battery_power": []}
    ha.dummy_items["sensor.soc_percent"] = 70
    ha.dummy_items["sensor.battery_power"] = 0

    charge_power_w = 2500
    current_soc = 20.0
    glitch_soc = {300: 30.0, 301: 50.0, 302: 70.0, 303: 80.0, 360: 25.0, 361: 60.0, 362: 85.0}

    for minutes in range(0, 8 * 60):
        timestamp = base_time + timedelta(minutes=minutes)
        timestamp_str = timestamp.strftime("%Y-%m-%dT%H:%M:%S%z")

        if 60 <= minutes < 180:
            battery_power = -charge_power_w
            energy_added_wh = charge_power_w / 60.0
            current_soc = min(100.0, current_soc + (energy_added_wh / (battery_size_kwh * 1000.0)) * 100.0)
            soc = current_soc
        elif minutes in glitch_soc:
            battery_power = -charge_power_w
            soc = glitch_soc[minutes]
        else:
            battery_power = 0
            soc = current_soc

        history_dict["sensor.soc_percent"].append({"state": str(round(soc)), "last_updated": timestamp_str, "attributes": {"unit_of_measurement": "%"}})
        history_dict["sensor.battery_power"].append({"state": round(battery_power, 1), "last_updated": timestamp_str, "attributes": {"unit_of_measurement": "W"}})

    def mock_get_history(entity_id, now=None, days=30):
        if entity_id in history_dict:
            return [history_dict[entity_id]]
        return None

    my_predbat.ha_interface.get_history = mock_get_history


def create_test_history_data_charge_discharge(my_predbat, num_days=2, battery_size_kwh=10.0, sensor_inverted=False):
    """
    Two charges and two discharges a day (2.44 kW for two hours each, 20% <-> ~69%), with the battery power
    sensor in Predbat's convention (negative = charging) or, with sensor_inverted, the opposite one.
    """
    ha = my_predbat.ha_interface
    base_time = my_predbat.midnight_utc - timedelta(days=num_days)
    history_dict = {"sensor.soc_percent": [], "sensor.battery_power": []}
    ha.dummy_items["sensor.soc_percent"] = 20
    ha.dummy_items["sensor.battery_power"] = 0
    power_w = 2600 * 0.94
    soc_step = (power_w * 5 / 60.0) / (battery_size_kwh * 1000.0) * 100.0
    sign = -1 if sensor_inverted else 1
    current_soc = 20.0

    for minutes in range(0, num_days * 24 * 60, 5):
        timestamp = base_time + timedelta(minutes=minutes)
        timestamp_str = timestamp.strftime("%Y-%m-%dT%H:%M:%S%z")
        hour = timestamp.hour
        if 2 <= hour < 4 or 18 <= hour < 20:
            battery_power = -power_w  # charging
            current_soc = min(100.0, current_soc + soc_step)
        elif 8 <= hour < 10 or 21 <= hour < 23:
            battery_power = power_w  # discharging
            current_soc = max(0.0, current_soc - soc_step)
        else:
            battery_power = 0
        history_dict["sensor.soc_percent"].append({"state": str(round(current_soc)), "last_updated": timestamp_str, "attributes": {"unit_of_measurement": "%"}})
        history_dict["sensor.battery_power"].append({"state": round(sign * battery_power, 1), "last_updated": timestamp_str, "attributes": {"unit_of_measurement": "W"}})

    def mock_get_history(entity_id, now=None, days=30):
        if entity_id in history_dict:
            return [history_dict[entity_id]]
        return None

    my_predbat.ha_interface.get_history = mock_get_history


def create_test_history_data_soc_jitter(my_predbat, num_days=2):
    """
    Short PV-style charges (1 kW for 30 minutes, hourly from 10:00 to 16:00) on a SoC sensor that jitters by a point:
    it reads 50% for the first 10 minutes of each charge and 49% otherwise, so every charge clips to a 1% fall.
    """
    ha = my_predbat.ha_interface
    base_time = my_predbat.midnight_utc - timedelta(days=num_days)
    history_dict = {"sensor.soc_percent": [], "sensor.battery_power": []}
    ha.dummy_items["sensor.soc_percent"] = 49
    ha.dummy_items["sensor.battery_power"] = 0

    for minutes in range(0, num_days * 24 * 60, 5):
        timestamp = base_time + timedelta(minutes=minutes)
        timestamp_str = timestamp.strftime("%Y-%m-%dT%H:%M:%S%z")
        charging = 10 <= timestamp.hour < 17 and timestamp.minute < 30
        battery_power = -1000 if charging else 0
        soc = 50 if charging and timestamp.minute < 10 else 49
        history_dict["sensor.soc_percent"].append({"state": str(soc), "last_updated": timestamp_str, "attributes": {"unit_of_measurement": "%"}})
        history_dict["sensor.battery_power"].append({"state": battery_power, "last_updated": timestamp_str, "attributes": {"unit_of_measurement": "W"}})

    def mock_get_history(entity_id, now=None, days=30):
        if entity_id in history_dict:
            return [history_dict[entity_id]]
        return None

    my_predbat.ha_interface.get_history = mock_get_history


def create_test_history_data_fast_charge(my_predbat, num_days=2, soc_axis_kwh=4.178, charge_power_w=2700):
    """
    One overnight charge a day at one-minute resolution: charge_power_w from 4% at 00:30 until the SoC reads 100%, the SoC
    climbing as charge_power_w fills soc_axis_kwh. Reset to 4% at noon with no battery power.
    """
    ha = my_predbat.ha_interface
    base_time = my_predbat.midnight_utc - timedelta(days=num_days)
    history_dict = {"sensor.soc_percent": [], "sensor.battery_power": []}
    ha.dummy_items["sensor.soc_percent"] = 4
    ha.dummy_items["sensor.battery_power"] = 0
    soc_step = (charge_power_w / 60.0) / (soc_axis_kwh * 1000.0) * 100.0
    current_soc = 4.0

    for minutes in range(0, num_days * 24 * 60):
        timestamp = base_time + timedelta(minutes=minutes)
        timestamp_str = timestamp.strftime("%Y-%m-%dT%H:%M:%S%z")
        minute_of_day = timestamp.hour * 60 + timestamp.minute
        if minute_of_day >= 30 and minute_of_day < 12 * 60 and current_soc < 100.0:
            battery_power = -charge_power_w
            current_soc = min(100.0, current_soc + soc_step)
        else:
            battery_power = 0
            if minute_of_day == 12 * 60:
                current_soc = 4.0
        history_dict["sensor.soc_percent"].append({"state": str(int(current_soc)), "last_updated": timestamp_str, "attributes": {"unit_of_measurement": "%"}})
        history_dict["sensor.battery_power"].append({"state": round(battery_power, 1), "last_updated": timestamp_str, "attributes": {"unit_of_measurement": "W"}})

    def mock_get_history(entity_id, now=None, days=30):
        if entity_id in history_dict:
            return [history_dict[entity_id]]
        return None

    my_predbat.ha_interface.get_history = mock_get_history


def remove_test_history_data(my_predbat):
    def mock_get_history(entity_id, now=None, days=30):
        return None

    my_predbat.ha_interface.get_history = mock_get_history


def test_find_battery_size_basic(my_predbat):
    """
    Test basic battery size detection

    This test creates realistic charging data where SoC changes match the
    actual energy added (power * time), so the algorithm should estimate
    the battery size accurately.
    """
    print("*** Running test: find_battery_size_basic ***")
    failed = False

    # Setup inverter with known battery size
    expected_battery_size = 10.0  # kWh
    inv = Inverter(my_predbat, 0)
    inv.battery_rate_max_charge = 2600 / 60000  # Watts / MINUTE_WATT
    inv.battery_rate_max_discharge = 2600 / 60000
    inv.soc_max = expected_battery_size
    inv.battery_scaling = 1.0

    # Setup configuration
    setup_predbat(my_predbat)

    # Create test data with physically realistic charging data
    create_test_history_data(my_predbat, num_days=2, battery_size_kwh=expected_battery_size)

    # Test battery size estimation
    try:
        estimated_size = inv.find_battery_size()
        if estimated_size:
            print("Estimated battery size: {} kWh (expected: {} kWh)".format(estimated_size, expected_battery_size))
            # Verify estimate is within 20% of expected (tight tolerance since test data is physically accurate)
            tolerance = 0.2
            lower_bound = expected_battery_size * (1 - tolerance)
            upper_bound = expected_battery_size * (1 + tolerance)
            if not (lower_bound <= estimated_size <= upper_bound):
                print("ERROR: Estimated battery size {} kWh is outside acceptable range [{}, {}] kWh".format(estimated_size, lower_bound, upper_bound))
                failed = True
            else:
                print("SUCCESS: Estimated battery size within 20% tolerance")
        else:
            print("ERROR: No battery size estimate returned - expected to find estimate from charging data")
            failed = True
    except Exception as e:
        print("ERROR: find_battery_size raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    return failed


def test_find_battery_size_soc_kw(my_predbat):
    """
    Test find_battery_size when soc_kw (absolute kWh) is provided instead of soc_percent.

    The code must determine soc_max from the maximum kWh value in the history and convert
    to percentages internally.  The resulting estimate should still be within tolerance of
    the true battery size.
    """
    print("*** Running test: find_battery_size_soc_kw ***")
    failed = False

    expected_battery_size = 10.0  # kWh
    inv = Inverter(my_predbat, 0)
    inv.battery_rate_max_charge = 2600 / 60000
    inv.battery_rate_max_discharge = 2600 / 60000
    inv.soc_max = expected_battery_size
    inv.battery_scaling = 1.0

    # Configure soc_kw instead of soc_percent
    my_predbat.args["soc_kw"] = ["sensor.soc_kw"]
    my_predbat.args.pop("soc_percent", None)
    my_predbat.args["battery_power"] = ["sensor.battery_power"]
    my_predbat.args["battery_power_invert"] = [False]
    my_predbat.debug_enable = True

    create_test_history_data_soc_kw(my_predbat, num_days=2, battery_size_kwh=expected_battery_size)

    try:
        estimated_size = inv.find_battery_size()
        if estimated_size:
            print("Estimated battery size (soc_kw path): {} kWh (expected: {} kWh)".format(estimated_size, expected_battery_size))
            tolerance = 0.30
            lower_bound = expected_battery_size * (1 - tolerance)
            upper_bound = expected_battery_size * (1 + tolerance)
            if not (lower_bound <= estimated_size <= upper_bound):
                print("ERROR: Estimated battery size {} kWh is outside acceptable range [{}, {}] kWh".format(estimated_size, lower_bound, upper_bound))
                failed = True
            else:
                print("SUCCESS: soc_kw path estimated battery size within 30% tolerance")
        else:
            print("ERROR: No battery size estimate returned from soc_kw path")
            failed = True
    except Exception as e:
        print("ERROR: find_battery_size raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    # Restore soc_percent for subsequent tests
    setup_predbat(my_predbat)
    return failed


def test_find_battery_size_no_data(my_predbat):
    """
    Test find_battery_size with missing history data
    """
    print("*** Running test: find_battery_size_no_data ***")
    failed = False

    # Setup inverter
    inv = Inverter(my_predbat, 0)
    inv.battery_rate_max_charge = 2600 / 60000  # Watts / MINUTE_WATT
    inv.battery_rate_max_discharge = 2600 / 60000
    inv.soc_max = 10.0
    inv.battery_scaling = 1.0

    # Setup configuration
    setup_predbat(my_predbat)

    # No history data created - should return None
    remove_test_history_data(my_predbat)
    estimated_size = inv.find_battery_size()

    if estimated_size:
        print("ERROR: find_battery_size should return None with no history data")
        failed = True
    else:
        print("Correctly returned None with no history data")

    return failed


def test_find_battery_size_no_sensors(my_predbat):
    """
    Test find_battery_size when sensors are not configured
    """
    print("*** Running test: find_battery_size_no_sensors ***")
    failed = False

    # Setup inverter
    inv = Inverter(my_predbat, 0)
    inv.battery_rate_max_charge = 2600 / 60000
    inv.battery_rate_max_discharge = 2600 / 60000
    inv.soc_max = 10.0
    inv.battery_scaling = 1.0

    # Don't setup sensors - they should be None. inverter_type stays, as the later tests still build inverters
    my_predbat.args = {"inverter_type": ["GE"]}
    my_predbat.debug_enable = True

    # Should return None when sensors not configured
    try:
        estimated_size = inv.find_battery_size()
        if estimated_size:
            print("ERROR: find_battery_size should return None when sensors not configured")
            failed = True
        else:
            print("Correctly returned None with no sensors configured")
    except Exception as e:
        print("ERROR: find_battery_size raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    return failed


def test_find_battery_size_inverted_power(my_predbat):
    """
    Test find_battery_size with inverted battery power
    """
    print("*** Running test: find_battery_size_inverted_power ***")
    failed = False

    expected_battery_size = 10.0
    inv = Inverter(my_predbat, 0)
    inv.battery_rate_max_charge = 2600 / 60000
    inv.battery_rate_max_discharge = 2600 / 60000
    inv.soc_max = expected_battery_size
    inv.battery_scaling = 1.0

    # Setup configuration with inverted battery power
    my_predbat.args["soc_percent"] = ["sensor.soc_percent"]
    my_predbat.args["battery_power"] = ["sensor.battery_power"]
    my_predbat.args["battery_power_invert"] = [True]  # Inverted
    my_predbat.debug_enable = True

    # Create test data (will be inverted by the function)
    create_test_history_data(my_predbat, num_days=7, battery_size_kwh=expected_battery_size)

    # Test should handle inverted power correctly
    try:
        estimated_size = inv.find_battery_size()
        # With inverted power the sign will be wrong, so we might not find valid data
        # This is a smoke test to ensure it doesn't crash
        if estimated_size:
            print("Estimated battery size with inverted power: {} kWh".format(estimated_size))
            # If we got an estimate, verify it's reasonable
            tolerance = 0.15
            lower_bound = expected_battery_size * (1 - tolerance)
            upper_bound = expected_battery_size * (1 + tolerance)
            if not (lower_bound <= estimated_size <= upper_bound):
                print("WARN: Estimated battery size {} kWh with inverted power is outside expected range".format(estimated_size))
                # Not failing this as inverted power handling may vary
        else:
            print("No estimate with inverted power - this may be expected")
    except Exception as e:
        print("ERROR: find_battery_size raised exception with inverted power: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    return failed


def test_find_battery_size_wrong_sign_hint(my_predbat):
    """
    A battery_power sensor with the wrong sign turns every discharge into a "charge" whose SoC falls: the warning
    must say so and name the battery_power_invert value to try (#6375). A right-way-round sensor gets an estimate,
    and a rejection that is not about the sign gets no hint.
    """
    print("*** Running test: find_battery_size_wrong_sign_hint ***")
    failed = False
    expected_battery_size = 10.0
    hint = "probably has the wrong sign"

    def run_case(sensor_inverted, invert_flag, battery_size_kwh=expected_battery_size, charge_only=False, soc_jitter=False, size_power=False):
        """Run find_battery_size on one history and return (estimate, unable-to-find warnings)."""
        inv = Inverter(my_predbat, 0)
        inv.battery_rate_max_charge = 2600 / 60000
        inv.battery_rate_max_discharge = 2600 / 60000
        inv.soc_max = expected_battery_size
        inv.battery_scaling = 1.0
        setup_predbat(my_predbat)
        my_predbat.args["battery_power_invert"] = [invert_flag]
        if size_power:
            # The power history is on battery_size_power, and battery_power points at a sensor with none
            my_predbat.args["battery_power"] = ["sensor.battery_power_no_history"]
            my_predbat.args["battery_size_power"] = ["sensor.battery_power"]
        if charge_only:
            create_test_history_data(my_predbat, num_days=2, battery_size_kwh=battery_size_kwh)
        elif soc_jitter:
            create_test_history_data_soc_jitter(my_predbat, num_days=2)
        else:
            create_test_history_data_charge_discharge(my_predbat, num_days=2, battery_size_kwh=battery_size_kwh, sensor_inverted=sensor_inverted)
        logs = []
        inv.log = logs.append
        estimate = inv.find_battery_size()
        return estimate, [line for line in logs if "Unable to find any suitable charge periods" in line]

    try:
        # Sensor inverted, flag not set: no estimate, and the warning points at the sign
        estimate, warnings = run_case(sensor_inverted=True, invert_flag=False)
        if estimate is not None:
            print("ERROR: a wrong-sign sensor should give no estimate, got {}".format(estimate))
            failed = True
        if len(warnings) != 1 or hint not in warnings[0] or "battery_power_invert to true" not in warnings[0] or "periods where battery_power said" not in warnings[0]:
            print("ERROR: expected the warning to point at the sign and suggest battery_power_invert true, got {}".format(warnings))
            failed = True

        # The same sensor with battery_power_invert set: the charges are found
        estimate, warnings = run_case(sensor_inverted=True, invert_flag=True)
        if not estimate or not (expected_battery_size * 0.8 <= estimate <= expected_battery_size * 1.2):
            print("ERROR: with battery_power_invert set the estimate should be near {} kWh, got {}".format(expected_battery_size, estimate))
            failed = True

        # A right-way-round sensor with battery_power_invert wrongly set: the hint says to turn it off
        estimate, warnings = run_case(sensor_inverted=False, invert_flag=True)
        if estimate is not None or len(warnings) != 1 or "battery_power_invert to false" not in warnings[0]:
            print("ERROR: expected no estimate and a hint to set battery_power_invert false, got {} {}".format(estimate, warnings))
            failed = True

        # Charges too small to measure (a 100 kWh battery gains ~5%): rejected, but the SoC rose, so no sign hint
        estimate, warnings = run_case(sensor_inverted=False, invert_flag=False, battery_size_kwh=100.0, charge_only=True)
        if estimate is not None or len(warnings) != 1 or "soc_change_too_small" not in warnings[0] or hint in warnings[0]:
            print("ERROR: small charges should be rejected without a sign hint, got {} {}".format(estimate, warnings))
            failed = True

        # A SoC that jitters by a point makes every short charge clip to a 1% fall: noise, not a sign problem, so no hint
        estimate, warnings = run_case(sensor_inverted=False, invert_flag=False, soc_jitter=True)
        if estimate is not None or len(warnings) != 1 or "soc_change_too_small" not in warnings[0] or hint in warnings[0]:
            print("ERROR: one-point SoC falls should be rejected without a sign hint, got {} {}".format(estimate, warnings))
            failed = True

        # The power history on battery_size_power with the wrong sign: the hint names battery_size_power, not battery_power
        estimate, warnings = run_case(sensor_inverted=True, invert_flag=False, size_power=True)
        if estimate is not None or len(warnings) != 1 or "periods where battery_size_power said" not in warnings[0] or "so battery_size_power probably has the wrong sign" not in warnings[0]:
            print("ERROR: expected the hint to name battery_size_power, got {} {}".format(estimate, warnings))
            failed = True
        my_predbat.args.pop("battery_size_power", None)

        if not failed:
            print("SUCCESS: wrong-sign battery power is named in the warning, and only then")
    except Exception as e:
        print("ERROR: test_find_battery_size_wrong_sign_hint raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    setup_predbat(my_predbat)
    remove_test_history_data(my_predbat)
    return failed


def test_find_battery_size_different_size(my_predbat):
    """
    Test find_battery_size with a different battery size (5 kWh)
    """
    print("*** Running test: find_battery_size_different_size ***")
    failed = False

    expected_battery_size = 5.0  # kWh - smaller battery
    inv = Inverter(my_predbat, 0)
    inv.battery_rate_max_charge = 2600 / 60000  # Same charge rate
    inv.battery_rate_max_discharge = 2600 / 60000
    inv.soc_max = expected_battery_size
    inv.battery_scaling = 1.0

    setup_predbat(my_predbat)
    # Create test data for 5kWh battery
    create_test_history_data(my_predbat, num_days=2, battery_size_kwh=expected_battery_size)

    try:
        estimated_size = inv.find_battery_size()
        if estimated_size:
            print("Estimated battery size: {} kWh (expected: {} kWh)".format(estimated_size, expected_battery_size))
            # Verify estimate is within 30% of expected
            tolerance = 0.30
            lower_bound = expected_battery_size * (1 - tolerance)
            upper_bound = expected_battery_size * (1 + tolerance)
            if not (lower_bound <= estimated_size <= upper_bound):
                print("ERROR: Estimated battery size {} kWh is outside acceptable range [{}, {}] kWh".format(estimated_size, lower_bound, upper_bound))
                failed = True
            else:
                print("SUCCESS: Estimated battery size within 30% tolerance")
        else:
            print("ERROR: No battery size estimate returned")
            failed = True
    except Exception as e:
        print("ERROR: find_battery_size raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    return failed


def test_find_battery_size_rejects_soc_glitches(my_predbat):
    """
    Test that short, physically impossible SoC jumps do not drag down the capacity estimate.
    """
    print("*** Running test: find_battery_size_rejects_soc_glitches ***")
    failed = False

    expected_battery_size = 10.0
    inv = Inverter(my_predbat, 0)
    inv.battery_rate_max_charge = 2600 / 60000
    inv.battery_rate_max_discharge = 2600 / 60000
    inv.soc_max = expected_battery_size
    inv.nominal_capacity = expected_battery_size
    inv.battery_scaling = 1.0

    setup_predbat(my_predbat)
    create_test_history_data_with_soc_glitches(my_predbat, battery_size_kwh=expected_battery_size)

    try:
        estimated_size = inv.find_battery_size(expected_battery_size)
        if estimated_size is None:
            print("ERROR: No battery size estimate returned")
            failed = True
        else:
            print("Estimated battery size with SoC glitches: {} kWh (expected: {} kWh)".format(estimated_size, expected_battery_size))
            tolerance = 0.15
            lower_bound = expected_battery_size * (1 - tolerance)
            upper_bound = expected_battery_size * (1 + tolerance)
            if not (lower_bound <= estimated_size <= upper_bound):
                print("ERROR: Estimated battery size {} kWh is outside acceptable range [{}, {}] kWh".format(estimated_size, lower_bound, upper_bound))
                failed = True
            else:
                print("SUCCESS: SoC glitches were rejected from the estimate")
    except Exception as e:
        print("ERROR: find_battery_size raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    return failed


def test_find_battery_size_small_pack_fast_charge(my_predbat):
    """
    A real charge on a small pack climbs faster than one SoC point a minute and must still be measured (#6914).

    A 5.222 kWh pack at battery_scaling 0.8 has a 4.178 kWh SoC axis, so a 2.7 kW charge (2610 W rated) climbs ~1.08
    points/minute. The fixed 1 point/minute gate rejected every such charge as soc_jump_too_fast. The widened bound is
    still a gate: a SoC climbing three times faster than the power can fill it is rejected as a jump, and a 10 kWh pack
    keeps the 1 point/minute floor.
    """
    print("*** Running test: find_battery_size_small_pack_fast_charge ***")
    failed = False

    def run_case(nominal_kwh, scaling, rate_w, soc_axis_kwh, charge_power_w, pass_nominal=True):
        """Run find_battery_size on one fast-charge history and return (estimate, unable-to-find warnings)."""
        inv = Inverter(my_predbat, 0)
        inv.battery_rate_max_charge = rate_w / 60000
        inv.battery_rate_max_discharge = rate_w / 60000
        inv.soc_max = nominal_kwh * scaling
        inv.nominal_capacity = nominal_kwh if pass_nominal else 0
        inv.battery_scaling = scaling
        inv.battery_scaling_config = scaling
        setup_predbat(my_predbat)
        create_test_history_data_fast_charge(my_predbat, num_days=2, soc_axis_kwh=soc_axis_kwh, charge_power_w=charge_power_w)
        logs = []
        inv.log = logs.append
        estimate = inv.find_battery_size(nominal_kwh if pass_nominal else 0)
        return estimate, [line for line in logs if "Unable to find any suitable charge periods" in line]

    try:
        # The reporter's system: measured, raw size close to the 4.178 kWh SoC axis
        estimate, warnings = run_case(5.222, 0.8, 2610, 4.178, 2700)
        if not estimate or warnings:
            print("ERROR: a 2.7 kW charge into a 4.178 kWh SoC axis should be measured, got {} {}".format(estimate, warnings))
            failed = True
        elif not (4.178 * 0.8 <= estimate <= 4.178 * 1.2):
            print("ERROR: small-pack estimate {} kWh should be near the 4.178 kWh SoC axis".format(estimate))
            failed = True

        # The same pack with a SoC climbing three times faster than the power can fill it: still a jump
        estimate, warnings = run_case(5.222, 0.8, 2610, 4.178 / 3.0, 2700)
        if estimate is not None or len(warnings) != 1 or "soc_jump_too_fast" not in warnings[0] or "capacity_too_low" in warnings[0]:
            print("ERROR: a SoC climbing ~3.2 points/minute on a 2610 W, 5.222 kWh pack should be rejected as soc_jump_too_fast, got {} {}".format(estimate, warnings))
            failed = True

        # A 10 kWh pack at 2600 W keeps the 1 point/minute floor: a 2 points/minute climb is a jump
        estimate, warnings = run_case(10.0, 1.0, 2600, 2.0, 2444)
        if estimate is not None or len(warnings) != 1 or "soc_jump_too_fast" not in warnings[0]:
            print("ERROR: a 2 points/minute climb on a 10 kWh pack should be rejected as soc_jump_too_fast, got {} {}".format(estimate, warnings))
            failed = True

        # soc_max set but no nominal: no plausibility band backs the sample up, so the gate keeps its 1 point/minute floor
        estimate, warnings = run_case(5.222, 0.8, 2610, 4.178, 2700, pass_nominal=False)
        if estimate is not None or len(warnings) != 1 or "soc_jump_too_fast" not in warnings[0]:
            print("ERROR: with no nominal the small-pack charge should still be rejected as soc_jump_too_fast, got {} {}".format(estimate, warnings))
            failed = True

        if not failed:
            print("SUCCESS: small-pack fast charge measured, SoC jumps still rejected")
    except Exception as e:
        print("ERROR: test_find_battery_size_small_pack_fast_charge raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    setup_predbat(my_predbat)
    remove_test_history_data(my_predbat)
    return failed


def test_find_battery_size_band_floor_scales(my_predbat):
    """
    The lower edge of the plausibility band is 0.65 x nominal x the configured battery_scaling (#6914).

    The SoC axis of a 5.222 kWh pack at battery_scaling 0.8 is 4.178 kWh, so its floor is 2.715 kWh, not 3.394 kWh. The floor
    follows battery_scaling_config, not the live battery_scaling that battery_scaling_auto lowers, and the upper edge stays at
    1.2 x nominal.
    """
    print("*** Running test: find_battery_size_band_floor_scales ***")
    failed = False
    nominal_kwh = 5.222
    saved_loss = (my_predbat.battery_loss, my_predbat.inverter_loss)
    # Default losses, so an adjusted size is 0.9312 x the raw one
    my_predbat.battery_loss = 0.97
    my_predbat.inverter_loss = 0.96

    def run_case(soc_axis_kwh, charge_power_w, scaling_config=0.8, scaling_live=None):
        """Run find_battery_size on one overnight charge history and return (estimate, log lines)."""
        inv = Inverter(my_predbat, 0)
        inv.battery_rate_max_charge = 2610 / 60000
        inv.battery_rate_max_discharge = 2610 / 60000
        inv.battery_scaling_config = scaling_config
        inv.battery_scaling = scaling_config if scaling_live is None else scaling_live
        inv.soc_max = nominal_kwh * inv.battery_scaling
        inv.nominal_capacity = nominal_kwh
        setup_predbat(my_predbat)
        create_test_history_data_fast_charge(my_predbat, num_days=2, soc_axis_kwh=soc_axis_kwh, charge_power_w=charge_power_w)
        logs = []
        inv.log = logs.append
        return inv.find_battery_size(nominal_kwh), logs

    def rejected_only_as(estimate, logs, reason):
        """True when there was no estimate and every sample was rejected for this one reason."""
        warnings = [line for line in logs if "Unable to find any suitable charge periods" in line]
        if estimate is not None or len(warnings) != 1:
            return False
        rejected = warnings[0].split("rejected samples ")[1]
        return rejected.startswith("{{'{}': ".format(reason)) and "," not in rejected

    try:
        # The reporter's charge, 80 SoC points in 64 minutes, at 2750 W and at the 2610 W rated limit. The sizes measured are
        # about 3.4 and 3.3 kWh, either side of the unscaled 3.394 kWh floor, so only the second fails without the scaling
        for charge_power_w in (2750, 2610):
            soc_axis_kwh = charge_power_w * 64 / 60.0 / 0.8 / 1000.0
            expected = soc_axis_kwh * 0.97 * 0.96
            estimate, logs = run_case(soc_axis_kwh, charge_power_w)
            clipped = [line for line in logs if "Charging clipped start" in line]
            if not clipped or not all("with SoC 10%" in line and "SoC change 80%" in line for line in clipped):
                print("ERROR: the history should give 80 point charges from 10%, got {}".format(clipped))
                failed = True
            if not estimate or abs(estimate - expected) > 0.1:
                print("ERROR: 80 points in 64 minutes at {} W should measure about {:.2f} kWh, got {} {}".format(charge_power_w, expected, estimate, logs[-1]))
                failed = True

        # Below 0.65 x nominal x scaling: a 2.6 kWh axis is 2.42 kWh after losses, and climbs slowly enough to pass the rate gate
        estimate, logs = run_case(2.6, 2700)
        if not rejected_only_as(estimate, logs, "capacity_too_low"):
            print("ERROR: a 2.42 kWh sample should be rejected as capacity_too_low, got {} {}".format(estimate, logs[-1]))
            failed = True

        # The same sample once battery_scaling_auto has lowered the live scaling to its 0.64 clamp: the floor must not follow it
        estimate, logs = run_case(2.6, 2700, scaling_live=0.64)
        if not rejected_only_as(estimate, logs, "capacity_too_low"):
            print("ERROR: a lower live battery_scaling should not lower the floor, got {} {}".format(estimate, logs[-1]))
            failed = True

        # With battery_scaling 1.0 the floor is still 0.65 x nominal: 3.3 kWh after losses is rejected
        estimate, logs = run_case(2610 * 64 / 60.0 / 0.8 / 1000.0, 2610, scaling_config=1.0)
        if not rejected_only_as(estimate, logs, "capacity_too_low"):
            print("ERROR: at battery_scaling 1.0 a 3.3 kWh sample should be rejected as capacity_too_low, got {} {}".format(estimate, logs[-1]))
            failed = True

        if not failed:
            print("SUCCESS: the plausibility floor follows the configured battery_scaling only")
    except Exception as e:
        print("ERROR: test_find_battery_size_band_floor_scales raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    my_predbat.battery_loss, my_predbat.inverter_loss = saved_loss
    setup_predbat(my_predbat)
    remove_test_history_data(my_predbat)
    return failed


def _make_inv_for_scaling(my_predbat, nominal_kwh=10.0):
    """
    Create an Inverter instance ready for battery_scaling_auto tests.
    """
    inv = Inverter(my_predbat, 0)
    inv.battery_rate_max_charge = 2600 / 60000
    inv.battery_rate_max_discharge = 2600 / 60000
    inv.soc_max = nominal_kwh
    inv.nominal_capacity = nominal_kwh
    inv.battery_scaling = 1.0
    # Store soc_max_nominal in args so battery_size_tracking reads the correct nominal
    my_predbat.set_arg("soc_max_nominal", nominal_kwh, index=0)
    setup_predbat(my_predbat)
    return inv


def _clamped_auto_scaling(measured_kwh, nominal_kwh, configured_scaling=1.0):
    """
    Return battery_scaling_auto's expected total scaling.
    """
    return max(configured_scaling * 0.8, min(configured_scaling, measured_kwh / nominal_kwh))


def test_battery_scaling_auto_basic(my_predbat):
    """
    Test that battery_size_tracking with battery_scaling_auto enabled computes a trimmed mean and sets soc_max.
    """
    print("*** Running test: battery_scaling_auto_basic ***")
    failed = False
    nominal = 10.0
    inv = _make_inv_for_scaling(my_predbat, nominal)
    my_predbat.battery_scaling_auto = True

    # Pre-populate 3 days of history so the sensor has existing data (not today)
    from datetime import timedelta as td

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    today = my_predbat.now_utc.date()
    day0 = str(today - td(days=3))
    day1 = str(today - td(days=2))
    day2 = str(today - td(days=1))
    # Values: 9.0, 9.5, 10.0; today adds 9.4 → trimmed mean of [9.0,9.4,9.5,10.0] drops extremes → (9.4+9.5)/2 = 9.45
    existing_history = {day0: 9.0, day1: 9.5, day2: 10.0}
    my_predbat.ha_interface.dummy_items[sensor_name] = {"state": "9.5", "history": existing_history}

    # Mock find_battery_size to return a known value for today
    inv.find_battery_size = lambda _nc=0: 9.4

    try:
        inv.battery_size_tracking()
        expected_mean = (9.4 + 9.5) / 2  # trimmed: drop 9.0 and 10.0
        # scaling = max(0.8, min(1.0, 9.45/10.0)) = 0.945; soc_max = dp3(10.0 * 0.945) = 9.45
        expected_scaling = _clamped_auto_scaling(expected_mean, nominal)
        expected_soc_max = round(nominal * expected_scaling, 3)
        if abs(inv.soc_max - expected_soc_max) > 0.01:
            print("ERROR: soc_max {} does not match expected {:.3f}".format(inv.soc_max, expected_soc_max))
            failed = True
        if abs(inv.battery_scaling - expected_scaling) > 0.001:
            print("ERROR: battery_scaling {} does not match expected {:.3f}".format(inv.battery_scaling, expected_scaling))
            failed = True
        # Check today's key was added to the sensor history
        sensor_state = my_predbat.ha_interface.dummy_items.get(sensor_name, {})
        history_attr = sensor_state.get("history", {}) if isinstance(sensor_state, dict) else {}
        if str(my_predbat.now_utc.date()) not in history_attr:
            print("ERROR: today's date not in history attribute")
            failed = True
        if not failed:
            print("SUCCESS: trimmed mean {:.2f} kWh stored correctly".format(expected_mean))
    except Exception as e:
        print("ERROR: test_battery_scaling_auto_basic raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    my_predbat.battery_scaling_auto = False
    return failed


def test_battery_scaling_auto_single_sample(my_predbat):
    """
    Test that with only 1 sample the plain average (equal to the single value) is used.
    """
    print("*** Running test: battery_scaling_auto_single_sample ***")
    failed = False
    nominal = 10.0
    inv = _make_inv_for_scaling(my_predbat, nominal)
    my_predbat.battery_scaling_auto = True

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    # Clear any prior state
    my_predbat.ha_interface.dummy_items.pop(sensor_name, None)

    try:
        trimmed_mean = inv.update_soc_max_calculated_sensor(8.5)
        if abs(trimmed_mean - 8.5) > 0.01:
            print("ERROR: single-sample mean should be 8.5, got {:.3f}".format(trimmed_mean))
            failed = True
        else:
            print("SUCCESS: single-sample mean {:.3f} kWh correct".format(trimmed_mean))
    except Exception as e:
        print("ERROR: test_battery_scaling_auto_single_sample raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    my_predbat.battery_scaling_auto = False
    return failed


def test_battery_scaling_auto_clamping(my_predbat):
    """
    Test that battery_size_tracking clamps soc_max to [0.8, 1.0]*nominal when nominal is set in sensor.
    """
    print("*** Running test: battery_scaling_auto_clamping ***")
    failed = False
    nominal = 10.0
    my_predbat.battery_scaling_auto = True
    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)

    # Test lower clamp: find_battery_size returns 7.0, ratio 0.7 → clamped to 0.8 → soc_max=8.0
    inv = _make_inv_for_scaling(my_predbat, nominal)
    my_predbat.ha_interface.dummy_items.pop(sensor_name, None)
    inv.find_battery_size = lambda _nc=0: 7.0
    inv.battery_size_tracking()
    expected_lower = round(nominal * 0.8, 3)
    if abs(inv.soc_max - expected_lower) > 0.001:
        print("ERROR: lower clamp failed, expected {:.3f} got {:.3f}".format(expected_lower, inv.soc_max))
        failed = True
    elif abs(inv.battery_scaling - 0.8) > 0.001:
        print("ERROR: lower clamp battery_scaling failed, expected 0.800 got {:.3f}".format(inv.battery_scaling))
        failed = True
    else:
        print("SUCCESS: lower clamp to 0.8 correct")

    # Test upper clamp: find_battery_size returns 11.0, ratio 1.1 → clamped to 1.0 → soc_max=10.0
    inv2 = _make_inv_for_scaling(my_predbat, nominal)
    my_predbat.ha_interface.dummy_items.pop(sensor_name, None)
    inv2.find_battery_size = lambda _nc=0: 11.0
    inv2.battery_size_tracking()
    expected_upper = round(nominal * 1.0, 3)
    if abs(inv2.soc_max - expected_upper) > 0.001:
        print("ERROR: upper clamp failed, expected {:.3f} got {:.3f}".format(expected_upper, inv2.soc_max))
        failed = True
    elif abs(inv2.battery_scaling - 1.0) > 0.001:
        print("ERROR: upper clamp battery_scaling failed, expected 1.000 got {:.3f}".format(inv2.battery_scaling))
        failed = True
    else:
        print("SUCCESS: upper clamp to 1.0 correct")

    my_predbat.battery_scaling_auto = False
    return failed


def test_battery_scaling_auto_preserves_configured_scaling(my_predbat):
    """
    Test that battery_scaling_auto clamps relative to configured battery_scaling.

    An 80% DoD battery has configured battery_scaling=0.8. If historical charge data
    measures 7.2 kWh from a 10 kWh nominal battery, the total effective scaling should
    become 0.72, not be clamped back up to 0.8 or expanded above the configured DoD.
    """
    print("*** Running test: battery_scaling_auto_preserves_configured_scaling ***")
    failed = False
    nominal = 10.0
    configured_scaling = 0.8
    my_predbat.battery_scaling_auto = True
    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)

    inv = _make_inv_for_scaling(my_predbat, nominal)
    inv.battery_scaling = configured_scaling
    inv.battery_scaling_config = configured_scaling
    my_predbat.ha_interface.dummy_items.pop(sensor_name, None)
    inv.find_battery_size = lambda _nc=0: 7.2
    inv.battery_size_tracking()

    expected_scaling = 0.72
    expected_soc_max = round(nominal * expected_scaling, 3)
    if abs(inv.battery_scaling - expected_scaling) > 0.001:
        print("ERROR: expected battery_scaling {:.3f} got {:.3f}".format(expected_scaling, inv.battery_scaling))
        failed = True
    elif abs(inv.soc_max - expected_soc_max) > 0.001:
        print("ERROR: expected soc_max {:.3f} got {:.3f}".format(expected_soc_max, inv.soc_max))
        failed = True

    inv2 = _make_inv_for_scaling(my_predbat, nominal)
    inv2.battery_scaling = configured_scaling
    inv2.battery_scaling_config = configured_scaling
    my_predbat.ha_interface.dummy_items.pop(sensor_name, None)
    inv2.find_battery_size = lambda _nc=0: 8.8
    inv2.battery_size_tracking()

    if abs(inv2.battery_scaling - configured_scaling) > 0.001:
        print("ERROR: expected configured upper clamp {:.3f} got {:.3f}".format(configured_scaling, inv2.battery_scaling))
        failed = True
    elif abs(inv2.soc_max - nominal * configured_scaling) > 0.001:
        print("ERROR: expected upper-clamped soc_max {:.3f} got {:.3f}".format(nominal * configured_scaling, inv2.soc_max))
        failed = True
    elif not failed:
        print("SUCCESS: auto scaling preserved configured DoD and allowed measured degradation below it")

    my_predbat.battery_scaling_auto = False
    return failed


def test_battery_scaling_auto_skip_today(my_predbat):
    """
    Test that battery_size_tracking does not call find_battery_size when today is already in the sensor history.
    """
    print("*** Running test: battery_scaling_auto_skip_today ***")
    failed = False
    nominal = 10.0
    inv = _make_inv_for_scaling(my_predbat, nominal)
    my_predbat.battery_scaling_auto = True

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    today_key = str(my_predbat.now_utc.date())

    # Pre-populate with today already present, stored mean=9.0, nominal stored in sensor
    my_predbat.ha_interface.dummy_items[sensor_name] = {"state": "9.0", "history": {today_key: 9.0}, "nominal_capacity": nominal}

    # Track whether find_battery_size was called - it must NOT be
    calls = [0]

    def mock_find_should_not_be_called():
        calls[0] += 1
        return 999.0

    inv.find_battery_size = mock_find_should_not_be_called

    try:
        inv.battery_size_tracking()
        if calls[0] > 0:
            print("ERROR: find_battery_size was called {} time(s) but should have been skipped".format(calls[0]))
            failed = True
        # stored mean=9.0, nominal=10.0 → scaling=0.9 → soc_max=9.0
        expected_scaling = _clamped_auto_scaling(9.0, nominal)
        expected_soc_max = round(nominal * expected_scaling, 3)
        if abs(inv.soc_max - expected_soc_max) > 0.001:
            print("ERROR: soc_max {} does not match expected {:.3f}".format(inv.soc_max, expected_soc_max))
            failed = True
        if abs(inv.battery_scaling - expected_scaling) > 0.001:
            print("ERROR: battery_scaling {} does not match expected {:.3f}".format(inv.battery_scaling, expected_scaling))
            failed = True
        if not failed:
            print("SUCCESS: find_battery_size correctly skipped for today, used stored mean 9.00")
    except Exception as e:
        print("ERROR: test_battery_scaling_auto_skip_today raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    my_predbat.battery_scaling_auto = False
    return failed


def test_battery_scaling_auto_history_survives_ha_restart(my_predbat):
    """
    Regression test for the soc_max_calculated history being wiped by a Home Assistant restart.

    After a HA restart the sensor.*_soc_max_calculated entity no longer exists (its state is
    ephemeral and is not restored), but the recorder still holds its last-known "history"
    attribute. battery_size_tracking / update_soc_max_calculated_sensor must fall back to the
    recorder (via load_previous_value_from_ha) instead of treating the missing entity as an
    empty history, otherwise the 7-day trimmed mean is reset to a single noisy day every restart.
    """
    print("*** Running test: battery_scaling_auto_history_survives_ha_restart ***")
    failed = False
    nominal = 10.0
    inv = _make_inv_for_scaling(my_predbat, nominal)
    my_predbat.battery_scaling_auto = True

    from datetime import timedelta as td

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    today = my_predbat.now_utc.date()
    day0 = str(today - td(days=3))
    day1 = str(today - td(days=2))
    day2 = str(today - td(days=1))
    # Same 3 days of prior history used in test_battery_scaling_auto_basic, but this time it is
    # only available via the recorder (get_history), simulating the entity being gone after a restart.
    prior_history = {day0: 9.0, day1: 9.5, day2: 10.0}

    # Simulate the HA restart: the entity is completely gone from live state.
    my_predbat.ha_interface.dummy_items.pop(sensor_name, None)

    original_get_history = my_predbat.ha_interface.get_history

    def fake_get_history(entity_id, now=None, days=30):
        if entity_id == sensor_name:
            return [[{"state": "9.5", "attributes": {"history": prior_history}, "last_changed": my_predbat.now_utc}]]
        return original_get_history(entity_id, now=now, days=days)

    my_predbat.ha_interface.get_history = fake_get_history

    # Mock find_battery_size to return a known value for today
    inv.find_battery_size = lambda _nc=0: 9.4

    try:
        inv.battery_size_tracking()
        # Same expectation as test_battery_scaling_auto_basic: trimmed mean of [9.0,9.4,9.5,10.0] drops extremes
        expected_mean = (9.4 + 9.5) / 2
        expected_scaling = _clamped_auto_scaling(expected_mean, nominal)
        expected_soc_max = round(nominal * expected_scaling, 3)

        # The republished sensor history must still contain the 3 recorder-only days plus today
        published_history = my_predbat.ha_interface.dummy_items.get(sensor_name, {}).get("history", {})
        if len(published_history) != 4:
            print("ERROR: expected republished history to retain 4 days (3 recovered + today), got {}".format(published_history))
            failed = True

        if abs(inv.soc_max - expected_soc_max) > 0.001:
            print("ERROR: soc_max {:.3f} does not match expected {:.3f} - recorder history was not used".format(inv.soc_max, expected_soc_max))
            failed = True

        if not failed:
            print("SUCCESS: history recovered from recorder after simulated HA restart, trimmed mean preserved")
    except Exception as e:
        print("ERROR: test_battery_scaling_auto_history_survives_ha_restart raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True
    finally:
        my_predbat.ha_interface.get_history = original_get_history

    my_predbat.battery_scaling_auto = False
    return failed


def test_battery_scaling_auto_state_survives_restart_after_today_recorded(my_predbat):
    """
    Regression test for battery_scaling_auto being silently skipped after a mid-day HA restart.

    When the restart happens after today's value was already recorded, the recovered history
    (via load_previous_value_from_ha) contains today's key, so find_battery_size is correctly
    skipped. But the trimmed mean must still be recovered - it needs the same recorder fallback,
    otherwise the live-only state read returns None and battery_scaling_auto is skipped for the
    rest of the day, leaving soc_max un-refined until the next calendar day.
    """
    print("*** Running test: battery_scaling_auto_state_survives_restart_after_today_recorded ***")
    failed = False
    nominal = 10.0
    inv = _make_inv_for_scaling(my_predbat, nominal)
    my_predbat.battery_scaling_auto = True

    from datetime import timedelta as td

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    today = my_predbat.now_utc.date()
    day0 = str(today - td(days=3))
    day1 = str(today - td(days=2))
    day2 = str(today - td(days=1))
    today_key = str(today)
    # Today's value was already recorded before the restart, so the recovered history includes it.
    # Trimmed mean of [9.0, 9.4, 9.5, 10.0] drops the extremes -> (9.4 + 9.5) / 2 = 9.45, which is
    # the state the recorder holds for the sensor.
    recorded_history = {day0: 9.0, day1: 9.5, day2: 10.0, today_key: 9.4}
    recorded_state = "9.45"

    # Simulate the HA restart: the entity is completely gone from live state; only the recorder has it.
    my_predbat.ha_interface.dummy_items.pop(sensor_name, None)

    original_get_history = my_predbat.ha_interface.get_history

    def fake_get_history(entity_id, now=None, days=30):
        if entity_id == sensor_name:
            return [[{"state": recorded_state, "attributes": {"history": recorded_history}, "last_changed": my_predbat.now_utc}]]
        return original_get_history(entity_id, now=now, days=days)

    my_predbat.ha_interface.get_history = fake_get_history

    # find_battery_size must NOT be called - today is already in the recovered history.
    calls = [0]

    def mock_find_should_not_be_called(_nc=0):
        calls[0] += 1
        return 999.0

    inv.find_battery_size = mock_find_should_not_be_called

    try:
        inv.battery_size_tracking()
        if calls[0] > 0:
            print("ERROR: find_battery_size was called {} time(s) but today was already recorded".format(calls[0]))
            failed = True

        expected_mean = 9.45
        expected_scaling = _clamped_auto_scaling(expected_mean, nominal)
        expected_soc_max = round(nominal * expected_scaling, 3)
        if abs(inv.soc_max - expected_soc_max) > 0.001:
            print("ERROR: soc_max {:.3f} does not match expected {:.3f} - trimmed mean not recovered from recorder after restart".format(inv.soc_max, expected_soc_max))
            failed = True
        if abs(inv.battery_scaling - expected_scaling) > 0.001:
            print("ERROR: battery_scaling {:.3f} does not match expected {:.3f}".format(inv.battery_scaling, expected_scaling))
            failed = True

        published = my_predbat.ha_interface.dummy_items.get(sensor_name, {})
        if published.get("state") != expected_mean or published.get("history") != recorded_history:
            print("ERROR: recovered sensor was not republished with its recorded state and history: {}".format(published))
            failed = True

        # Once present, subsequent cycles must not publish the same result again.
        def unexpected_update(*_args):
            """Fail if an existing sensor is republished."""
            raise AssertionError("sensor republished on next cycle")

        inv.update_soc_max_calculated_sensor = unexpected_update
        inv.battery_size_tracking()

        if not failed:
            print("SUCCESS: sensor and trimmed mean recovered after restart without repeated publication")
    except Exception as e:
        print("ERROR: test_battery_scaling_auto_state_survives_restart_after_today_recorded raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True
    finally:
        my_predbat.ha_interface.get_history = original_get_history

    my_predbat.battery_scaling_auto = False
    return failed


def test_battery_scaling_auto_none_today_survives_restart(my_predbat):
    """Republish a missing sensor without replacing today's failed measurement."""
    print("*** Running test: battery_scaling_auto_none_today_survives_restart ***")
    failed = False
    inv = _make_inv_for_scaling(my_predbat, 10.0)
    my_predbat.battery_scaling_auto = True

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    today_key = str(my_predbat.now_utc.date())
    yesterday_key = str(my_predbat.now_utc.date() - timedelta(days=1))
    recorded_history = {yesterday_key: 9.5, today_key: None}
    # Today's attempt was made inside the retry interval, so it is not retried yet
    last_attempt = (my_predbat.now_utc - timedelta(minutes=10)).isoformat()
    my_predbat.ha_interface.dummy_items.pop(sensor_name, None)
    original_get_history = my_predbat.ha_interface.get_history

    def fake_get_history(entity_id, now=None, days=30):
        if entity_id == sensor_name:
            return [[{"state": "9.5", "attributes": {"history": recorded_history, "last_attempt": last_attempt}, "last_changed": my_predbat.now_utc}]]
        return original_get_history(entity_id, now=now, days=days)

    my_predbat.ha_interface.get_history = fake_get_history

    def unexpected_find(_nc=0):
        """Fail if today's recorded result is recalculated."""
        raise AssertionError("battery size recalculated")

    inv.find_battery_size = unexpected_find

    try:
        inv.battery_size_tracking()
        published = my_predbat.ha_interface.dummy_items.get(sensor_name, {})
        if published.get("state") != 9.5 or published.get("history") != recorded_history:
            print("ERROR: failed measurement was not preserved when the sensor was republished: {}".format(published))
            failed = True
        if published.get("last_attempt") != last_attempt:
            print("ERROR: republishing must keep the recorded last_attempt {}, got {}".format(last_attempt, published.get("last_attempt")))
            failed = True

        def unexpected_update(*_args):
            """Fail if the restored sensor is republished on the next cycle."""
            raise AssertionError("sensor republished on next cycle")

        inv.update_soc_max_calculated_sensor = unexpected_update
        inv.battery_size_tracking()

        if not failed:
            print("SUCCESS: recovered sensor preserves today's None without recalculating or republishing")
    except Exception as e:
        print("ERROR: test_battery_scaling_auto_none_today_survives_restart raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True
    finally:
        my_predbat.ha_interface.get_history = original_get_history

    my_predbat.battery_scaling_auto = False
    return failed


def test_battery_scaling_auto_all_none_survives_restart(my_predbat):
    """Keep the recovered nominal mean for the first cycle with no valid samples."""
    print("*** Running test: battery_scaling_auto_all_none_survives_restart ***")
    failed = False
    inv = _make_inv_for_scaling(my_predbat, 10.0)
    inv.battery_scaling = 0.95
    inv.soc_max = 9.5
    my_predbat.battery_scaling_auto = True

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    today_key = str(my_predbat.now_utc.date())
    recorded_history = {today_key: None}
    last_attempt = (my_predbat.now_utc - timedelta(minutes=10)).isoformat()
    my_predbat.ha_interface.dummy_items.pop(sensor_name, None)
    original_get_history = my_predbat.ha_interface.get_history

    def fake_get_history(entity_id, now=None, days=30):
        if entity_id == sensor_name:
            return [[{"state": "10.0", "attributes": {"history": recorded_history, "last_attempt": last_attempt}, "last_changed": my_predbat.now_utc}]]
        return original_get_history(entity_id, now=now, days=days)

    my_predbat.ha_interface.get_history = fake_get_history

    def unexpected_find(_nc=0):
        """Fail if today's recorded failure triggers a new calculation."""
        raise AssertionError("battery size recalculated")

    inv.find_battery_size = unexpected_find

    try:
        inv.battery_size_tracking()
        published = my_predbat.ha_interface.dummy_items.get(sensor_name, {})
        if published.get("state") != 10.0 or published.get("history") != recorded_history:
            print("ERROR: all-None history was not restored: {}".format(published))
            failed = True
        if inv.soc_max != 10.0 or inv.battery_scaling != 1.0:
            print("ERROR: recovered nominal mean was lost for one cycle: soc_max {}, scaling {}".format(inv.soc_max, inv.battery_scaling))
            failed = True
        if not failed:
            print("SUCCESS: all-None history restored without a one-cycle scaling change")
    except Exception as e:
        print("ERROR: test_battery_scaling_auto_all_none_survives_restart raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True
    finally:
        my_predbat.ha_interface.get_history = original_get_history

    my_predbat.battery_scaling_auto = False
    return failed


def test_battery_scaling_auto_invalid_history_survives_restart(my_predbat):
    """Do not abort inverter refresh when a recovered history entry is malformed."""
    print("*** Running test: battery_scaling_auto_invalid_history_survives_restart ***")
    failed = False
    inv = _make_inv_for_scaling(my_predbat, 10.0)
    my_predbat.battery_scaling_auto = True

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    today_key = str(my_predbat.now_utc.date())
    yesterday_key = str(my_predbat.now_utc.date() - timedelta(days=1))
    original_get_history = my_predbat.ha_interface.get_history

    def unexpected_find(_nc=0):
        """Fail if malformed history triggers a new daily calculation."""
        raise AssertionError("battery size recalculated")

    inv.find_battery_size = unexpected_find

    try:
        for recorded_history in ({today_key: "9.4"}, {yesterday_key: "9.5", today_key: 9.4}):
            my_predbat.ha_interface.dummy_items.pop(sensor_name, None)

            def fake_get_history(entity_id, now=None, days=30):
                if entity_id == sensor_name:
                    return [[{"state": "9.45", "attributes": {"history": recorded_history}, "last_changed": my_predbat.now_utc}]]
                return original_get_history(entity_id, now=now, days=days)

            my_predbat.ha_interface.get_history = fake_get_history
            inv.battery_size_tracking()
            if sensor_name in my_predbat.ha_interface.dummy_items or inv.soc_max != 9.45:
                print("ERROR: malformed history unexpectedly published or changed planning: {}".format(recorded_history))
                failed = True
        if not failed:
            print("SUCCESS: malformed recovered measurements do not abort inverter refresh")
    except Exception as e:
        print("ERROR: test_battery_scaling_auto_invalid_history_survives_restart raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True
    finally:
        my_predbat.ha_interface.get_history = original_get_history

    my_predbat.battery_scaling_auto = False
    return failed


def test_battery_scaling_auto_no_result(my_predbat):
    """
    Test that when find_battery_size returns None and there is no prior sensor state, soc_max is unchanged.
    """
    print("*** Running test: battery_scaling_auto_no_result ***")
    failed = False
    nominal = 10.0
    inv = _make_inv_for_scaling(my_predbat, nominal)
    inv.battery_scaling = 1.0
    my_predbat.battery_scaling_auto = True

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    my_predbat.ha_interface.dummy_items.pop(sensor_name, None)

    # Mock find_battery_size to return None
    inv.find_battery_size = lambda _nc=0: None
    original_soc_max = inv.soc_max

    try:
        inv.battery_size_tracking()
        if inv.soc_max != original_soc_max:
            print("ERROR: soc_max changed from {} to {} when it should not have".format(original_soc_max, inv.soc_max))
            failed = True
        else:
            print("SUCCESS: battery_scaling unchanged when no data available")
    except Exception as e:
        print("ERROR: test_battery_scaling_auto_no_result raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    my_predbat.battery_scaling_auto = False
    return failed


def test_battery_scaling_auto_history_pruning(my_predbat):
    """
    Test that history entries older than 7 days are pruned.
    """
    print("*** Running test: battery_scaling_auto_history_pruning ***")
    failed = False
    nominal = 10.0
    inv = _make_inv_for_scaling(my_predbat, nominal)
    my_predbat.battery_scaling_auto = True

    from datetime import timedelta as td

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    my_predbat.ha_interface.dummy_items.pop(sensor_name, None)

    # Add 8 days of existing history (oldest should be pruned)
    today = my_predbat.now_utc.date()
    for days_ago in range(8, 0, -1):
        day_key = str(today - td(days=days_ago))
        inv.update_soc_max_calculated_sensor.__func__  # just reference to avoid lint
        # Call update to accumulate - feed 9.5 for each day
        # Directly call update_soc_max_calculated_sensor but spoof the date by manipulating history
        existing = my_predbat.ha_interface.dummy_items.get(sensor_name, {})
        history = existing.get("history", {}) if isinstance(existing, dict) else {}
        history[day_key] = 9.5
        sorted_keys = sorted(history.keys(), reverse=True)[:7]
        history = {k: history[k] for k in sorted_keys}
        my_predbat.ha_interface.dummy_items[sensor_name] = {"state": "9.5", "history": history}

    # Now call update with today's value which should add today and still keep only 7
    inv.update_soc_max_calculated_sensor(9.5)

    final_state = my_predbat.ha_interface.dummy_items.get(sensor_name, {})
    if isinstance(final_state, dict):
        final_history = final_state.get("history", {})
    else:
        final_history = {}

    if len(final_history) > 7:
        print("ERROR: history has {} entries, expected <= 7".format(len(final_history)))
        failed = True
    else:
        print("SUCCESS: history pruned to {} entries (<= 7)".format(len(final_history)))

    my_predbat.battery_scaling_auto = False
    return failed


def test_battery_size_tracking_auto_enable(my_predbat):
    """
    Test that battery_size_tracking auto-enables battery_scaling_auto when nominal_capacity is unset (0).
    With no history data available, soc_max should fall back to the 8 kWh default.
    """
    print("*** Running test: battery_size_tracking_auto_enable ***")
    failed = False
    # Use nominal_kwh=0 to simulate a user who never configured soc_max
    inv = _make_inv_for_scaling(my_predbat, nominal_kwh=0.0)
    my_predbat.battery_scaling_auto = False  # Starts disabled

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    my_predbat.ha_interface.dummy_items.pop(sensor_name, None)

    # No data so find_battery_size returns None
    inv.find_battery_size = lambda _nc=0: None

    try:
        inv.battery_size_tracking()
        if not my_predbat.battery_scaling_auto:
            print("ERROR: battery_scaling_auto was not enabled when soc_max=0")
            failed = True
        if abs(inv.soc_max - 8.0) > 0.001:
            print("ERROR: soc_max fallback expected 8.0, got {:.3f}".format(inv.soc_max))
            failed = True
        if not failed:
            print("SUCCESS: battery_scaling_auto auto-enabled, fallback soc_max={:.1f} kWh".format(inv.soc_max))
    except Exception as e:
        print("ERROR: test_battery_size_tracking_auto_enable raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    my_predbat.battery_scaling_auto = False
    return failed


def test_battery_size_tracking_no_nominal(my_predbat):
    """
    Test that when nominal_capacity is 0 (not configured), battery_size_tracking uses the trimmed mean
    directly as soc_max without clamping.
    """
    print("*** Running test: battery_size_tracking_no_nominal ***")
    failed = False

    # nominal_kwh=0 so nominal_capacity=0; give inv a real soc_max so auto-enable doesn't trigger
    inv = _make_inv_for_scaling(my_predbat, nominal_kwh=0.0)
    inv.soc_max = 10.0
    my_predbat.battery_scaling_auto = True

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    my_predbat.ha_interface.dummy_items.pop(sensor_name, None)

    inv.find_battery_size = lambda _nc=0: 9.2

    try:
        inv.battery_size_tracking()
        # nominal_in_sensor=0 \u2192 use trimmed_mean directly without clamping
        expected_soc_max = round(9.2, 3)
        if abs(inv.soc_max - expected_soc_max) > 0.001:
            print("ERROR: soc_max {} does not match expected {:.3f} (no-nominal path)".format(inv.soc_max, expected_soc_max))
            failed = True
        else:
            print("SUCCESS: no nominal, soc_max set to trimmed_mean {:.3f} kWh directly".format(inv.soc_max))
    except Exception as e:
        print("ERROR: test_battery_size_tracking_no_nominal raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    my_predbat.battery_scaling_auto = False
    return failed


def test_battery_size_tracking_none_stored_on_failure(my_predbat):
    """
    Test that when find_battery_size returns None, battery_size_tracking stores None in the
    sensor history under today's key so that subsequent cycles skip recalculation.
    """
    print("*** Running test: battery_size_tracking_none_stored_on_failure ***")
    failed = False
    nominal = 10.0
    inv = _make_inv_for_scaling(my_predbat, nominal)
    my_predbat.battery_scaling_auto = False

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    my_predbat.ha_interface.dummy_items.pop(sensor_name, None)

    # Mock find_battery_size to always fail
    inv.find_battery_size = lambda _nc=0: None
    original_soc_max = inv.soc_max  # 10.0

    try:
        inv.battery_size_tracking()

        # today's key must be present in history (as None) so the guard won't re-run
        sensor_state = my_predbat.ha_interface.dummy_items.get(sensor_name, {})
        history = sensor_state.get("history", {}) if isinstance(sensor_state, dict) else {}
        today_key = str(my_predbat.now_utc.date())
        if today_key not in history:
            print("ERROR: today_key '{}' not written to history after None result".format(today_key))
            failed = True
        elif history[today_key] is not None:
            print("ERROR: today_key value should be None, got {}".format(history[today_key]))
            failed = True
        else:
            print("SUCCESS: None correctly stored in history to prevent re-calculation")
        if sensor_state.get("last_attempt") != my_predbat.now_utc.isoformat():
            print("ERROR: last_attempt should record this attempt, got {}".format(sensor_state.get("last_attempt")))
            failed = True

        # soc_max must remain unchanged when find_battery_size fails and battery_scaling_auto is off
        if inv.soc_max != original_soc_max:
            print("ERROR: soc_max changed from {:.3f} to {:.3f} when it should remain unchanged after a failed find_battery_size".format(original_soc_max, inv.soc_max))
            failed = True
        else:
            print("SUCCESS: soc_max remains {:.3f} kWh after failed find_battery_size".format(inv.soc_max))
    except Exception as e:
        print("ERROR: test raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    return failed


def test_battery_size_tracking_skip_after_none(my_predbat):
    """
    Test that a day whose calculation produced None (today_key stored as None in history) is not
    recalculated every cycle, only once BATTERY_SIZE_RETRY_MINUTES have passed since last_attempt,
    so an overnight charge after the first cycle of the day is still measured that morning.
    """
    print("*** Running test: battery_size_tracking_skip_after_none ***")
    failed = False
    nominal = 10.0
    inv = _make_inv_for_scaling(my_predbat, nominal)
    my_predbat.battery_scaling_auto = False

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    today_key = str(my_predbat.now_utc.date())

    # Pre-populate history with today's key already set to None (simulating a previous failed run)
    recent_attempt = (my_predbat.now_utc - timedelta(minutes=BATTERY_SIZE_RETRY_MINUTES - 5)).isoformat()
    my_predbat.ha_interface.dummy_items[sensor_name] = {"state": "unknown", "history": {today_key: None}, "last_attempt": recent_attempt}

    calls = [0]

    def mock_find_should_not_be_called(_nc=0):
        calls[0] += 1
        return 9.5

    inv.find_battery_size = mock_find_should_not_be_called

    try:
        inv.battery_size_tracking()
        if calls[0] > 0:
            print("ERROR: find_battery_size called {} time(s) inside the retry interval after a None result".format(calls[0]))
            failed = True
        else:
            print("SUCCESS: find_battery_size correctly skipped inside the retry interval after a None result")

        # The interval has passed (e.g. the overnight charge has now finished): retried once
        my_predbat.ha_interface.dummy_items[sensor_name]["last_attempt"] = (my_predbat.now_utc - timedelta(minutes=BATTERY_SIZE_RETRY_MINUTES + 5)).isoformat()
        inv.battery_size_tracking()
        history = my_predbat.ha_interface.dummy_items.get(sensor_name, {}).get("history", {})
        if calls[0] != 1 or history.get(today_key) != 9.5:
            print("ERROR: expected one retry replacing today's None with 9.5, got {} call(s), history {}".format(calls[0], history))
            failed = True
        else:
            print("SUCCESS: a None day is retried once the retry interval has passed")

        # A recorded result with no last_attempt (published before it existed) is retried too
        my_predbat.ha_interface.dummy_items[sensor_name] = {"state": "unknown", "history": {today_key: None}}
        inv.battery_size_tracking()
        if calls[0] != 2:
            print("ERROR: a None day without last_attempt was not retried, {} call(s)".format(calls[0]))
            failed = True
    except Exception as e:
        print("ERROR: test raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    return failed


def test_update_soc_max_calculated_sensor_all_none(my_predbat):
    """
    Test that update_soc_max_calculated_sensor returns None and sets sensor state to 'unknown'
    when all history entries are None (no successful measurements ever).
    """
    print("*** Running test: update_soc_max_calculated_sensor_all_none ***")
    failed = False
    nominal = 10.0
    inv = _make_inv_for_scaling(my_predbat, nominal)

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)

    # Pre-populate history with only None values from previous failed days
    from datetime import timedelta as td

    today = my_predbat.now_utc.date()
    existing_history = {str(today - td(days=1)): None, str(today - td(days=2)): None}
    my_predbat.ha_interface.dummy_items[sensor_name] = {"state": "unknown", "history": existing_history}

    try:
        result = inv.update_soc_max_calculated_sensor(None, nominal)
        if result is not None:
            print("ERROR: expected None when all history is None, got {}".format(result))
            failed = True
        else:
            # When all history is None and nominal_capacity > 0, sensor state is set to nominal_capacity
            # (so the HA entity shows a sensible value rather than 'unknown')
            sensor_state = my_predbat.ha_interface.dummy_items.get(sensor_name, {})
            state_value = sensor_state.get("state") if isinstance(sensor_state, dict) else sensor_state
            expected_state = nominal  # nominal_capacity > 0 → state = nominal_capacity
            if state_value != expected_state:
                print("ERROR: expected sensor state {}, got '{}'".format(expected_state, state_value))
                failed = True
            else:
                print("SUCCESS: all-None history returns None and sets state to nominal capacity {}".format(nominal))

        # Also verify: when nominal_capacity=0, state falls back to "unknown"
        inv_no_nominal = _make_inv_for_scaling(my_predbat, nominal_kwh=0.0)
        inv_no_nominal.soc_max = 10.0  # prevent fallback to 8kWh default
        my_predbat.ha_interface.dummy_items.pop(sensor_name, None)
        result2 = inv_no_nominal.update_soc_max_calculated_sensor(None, 0)
        if result2 is not None:
            print("ERROR: expected None when nominal_capacity=0 and all history is None, got {}".format(result2))
            failed = True
        else:
            sensor_state2 = my_predbat.ha_interface.dummy_items.get(sensor_name, {})
            state_value2 = sensor_state2.get("state") if isinstance(sensor_state2, dict) else sensor_state2
            if state_value2 != "unknown":
                print("ERROR: expected sensor state 'unknown' when nominal=0, got '{}'".format(state_value2))
                failed = True
            else:
                print("SUCCESS: no-nominal all-None history correctly sets state to 'unknown'")
    except Exception as e:
        print("ERROR: test raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    return failed


def test_update_soc_max_calculated_sensor_mixed_none(my_predbat):
    """
    Test that update_soc_max_calculated_sensor ignores None entries when computing the trimmed mean,
    so that failed days do not corrupt the average.
    """
    print("*** Running test: update_soc_max_calculated_sensor_mixed_none ***")
    failed = False
    nominal = 10.0
    inv = _make_inv_for_scaling(my_predbat, nominal)

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)

    from datetime import timedelta as td

    # 2 valid days + 1 None day; calling with a new valid value → 3 real values total
    # values: 9.0, 9.5, 9.2 → sorted [9.0, 9.2, 9.5] → trimmed mean = 9.2
    today = my_predbat.now_utc.date()
    existing_history = {
        str(today - td(days=3)): 9.0,
        str(today - td(days=2)): None,  # failed day
        str(today - td(days=1)): 9.5,
    }
    my_predbat.ha_interface.dummy_items[sensor_name] = {"state": "9.25", "history": existing_history}

    try:
        result = inv.update_soc_max_calculated_sensor(9.2, nominal)
        if result is None:
            print("ERROR: expected a valid mean when real values exist alongside None entries")
            failed = True
        else:
            # Sorted real values: [9.0, 9.2, 9.5] → trimmed drops 9.0 and 9.5 → mean=9.2
            expected_mean = 9.2
            if abs(result - expected_mean) > 0.05:
                print("ERROR: expected trimmed mean ~{:.2f}, got {:.3f}".format(expected_mean, result))
                failed = True
            else:
                print("SUCCESS: None entries ignored in mean calculation, result {:.3f}".format(result))
    except Exception as e:
        print("ERROR: test raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    return failed


def test_find_battery_size_with_scaling(my_predbat):
    """
    Test find_battery_size with battery_scaling < 1.0 (80% depth-of-discharge).

    A 10 kWh nominal battery with battery_scaling=0.8 has a usable capacity of 8 kWh.
    The SoC sensor reports 0-100% of that 8 kWh usable range.
    find_battery_size must return ~8 kWh, not ~10 kWh.

    This regression test catches the bug where battery_scaling was applied to the SoC
    percentage values inside find_battery_size, causing the nominal capacity to be
    returned instead of the usable (scaled) capacity.
    """
    print("*** Running test: find_battery_size_with_scaling ***")
    failed = False

    nominal_kwh = 10.0
    battery_scaling = 0.8
    usable_kwh = nominal_kwh * battery_scaling  # 8 kWh

    inv = Inverter(my_predbat, 0)
    inv.battery_rate_max_charge = 2600 / 60000
    inv.battery_rate_max_discharge = 2600 / 60000
    inv.soc_max = usable_kwh
    inv.nominal_capacity = nominal_kwh
    inv.battery_scaling = battery_scaling

    setup_predbat(my_predbat)

    # History data reflects 0-100% SoC of the usable 8 kWh range
    create_test_history_data(my_predbat, num_days=2, battery_size_kwh=usable_kwh)

    try:
        estimated_size = inv.find_battery_size(nominal_kwh)
        if estimated_size is None:
            print("ERROR: find_battery_size returned None; expected ~{} kWh".format(usable_kwh))
            failed = True
        else:
            print("Estimated battery size: {:.2f} kWh (expected: {:.2f} kWh usable, nominal {:.2f} kWh)".format(estimated_size, usable_kwh, nominal_kwh))
            tolerance = 0.05  # 5% tolerance since scaling should be applied correctly
            lower_bound = usable_kwh * (1 - tolerance)
            upper_bound = usable_kwh * (1 + tolerance)
            if not (lower_bound <= estimated_size <= upper_bound):
                print(
                    "ERROR: Estimated size {:.2f} kWh is outside usable range [{:.2f}, {:.2f}] kWh. "
                    "If this is ~{:.2f} kWh the battery_scaling bug is present (SoC percent was scaled "
                    "inside find_battery_size, returning nominal instead of usable capacity).".format(estimated_size, lower_bound, upper_bound, nominal_kwh)
                )
                failed = True
            else:
                print("SUCCESS: find_battery_size returned usable capacity {:.2f} kWh (within 5% of {:.2f} kWh)".format(estimated_size, usable_kwh))
    except Exception as e:
        print("ERROR: find_battery_size raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    return failed


def test_find_battery_size_soc_kw_unavailable(my_predbat):
    """
    Test find_battery_size when soc_kw history contains 'unavailable' entries.

    This simulates a GivEnergy dual AIO setup with a Gateway that has no batteries
    directly connected, causing some history states to be 'unavailable'.
    The function should skip those entries and still compute soc_max correctly.
    """
    print("*** Running test: find_battery_size_soc_kw_unavailable ***")
    failed = False

    expected_battery_size = 10.0  # kWh
    inv = Inverter(my_predbat, 0)
    inv.battery_rate_max_charge = 2600 / 60000
    inv.battery_rate_max_discharge = 2600 / 60000
    inv.soc_max = expected_battery_size
    inv.battery_scaling = 1.0

    my_predbat.args["soc_kw"] = ["sensor.soc_kw"]
    my_predbat.args.pop("soc_percent", None)
    my_predbat.args["battery_power"] = ["sensor.battery_power"]
    my_predbat.args["battery_power_invert"] = [False]
    my_predbat.debug_enable = True

    # Build history with a mix of valid values and 'unavailable' / 'unknown' states
    create_test_history_data_soc_kw(my_predbat, num_days=2, battery_size_kwh=expected_battery_size)

    # Inject some 'unavailable' and 'unknown' entries into the soc_kw history
    original_get_history = my_predbat.ha_interface.get_history

    def patched_get_history(entity_id, now=None, days=30):
        result = original_get_history(entity_id, now=now, days=days)
        if entity_id == "sensor.soc_kw" and result:
            # Replace every 10th entry with 'unavailable' and the entry 5 slots later
            # with 'unknown', simulating a Gateway with no directly connected batteries
            # (e.g. GivEnergy dual AIO).  Using a stride of 10 keeps ~80% valid data.
            for i in range(0, len(result[0]), 10):
                result[0][i] = {"state": "unavailable", "last_updated": result[0][i]["last_updated"], "attributes": {}}
            for i in range(5, len(result[0]), 10):
                result[0][i] = {"state": "unknown", "last_updated": result[0][i]["last_updated"], "attributes": {}}
        return result

    my_predbat.ha_interface.get_history = patched_get_history

    try:
        estimated_size = inv.find_battery_size()
        if estimated_size:
            print("Estimated battery size (soc_kw with unavailable): {} kWh (expected: {} kWh)".format(estimated_size, expected_battery_size))
            # 30% tolerance matches test_find_battery_size_soc_kw; the soc_kw path
            # derives percentages from the observed max so inherits more estimation
            # error than the direct soc_percent path (which uses 20% tolerance).
            tolerance = 0.30
            lower_bound = expected_battery_size * (1 - tolerance)
            upper_bound = expected_battery_size * (1 + tolerance)
            if not (lower_bound <= estimated_size <= upper_bound):
                print("ERROR: Estimated battery size {} kWh is outside acceptable range [{}, {}] kWh".format(estimated_size, lower_bound, upper_bound))
                failed = True
            else:
                print("SUCCESS: soc_kw path with unavailable states estimated battery size within 30% tolerance")
        else:
            print("ERROR: No battery size estimate returned from soc_kw path with unavailable states")
            failed = True
    except Exception as e:
        print("ERROR: find_battery_size raised exception with unavailable states: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True
    finally:
        my_predbat.ha_interface.get_history = original_get_history

    # Restore soc_percent for subsequent tests
    setup_predbat(my_predbat)

    return failed


def test_battery_size_tracking_unset_soc_max_persists(my_predbat):
    """
    Regression test: when soc_max is not configured the first call to battery_size_tracking
    should calculate soc_max from find_battery_size and NOT fall back to the 8 kWh default.
    A second call (simulating the next 5-minute cycle, where a new Inverter is built) should keep
    the calculated value, not reset to 8 kWh - recovered from the sensor, as the estimate is never
    written back into the soc_max arg.
    """
    print("*** Running test: battery_size_tracking_unset_soc_max_persists ***")
    failed = False
    expected_size = 9.5  # kWh - the real battery size that find_battery_size measures

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)

    # --- First cycle: soc_max not set in apps.yaml ---
    inv = _make_inv_for_scaling(my_predbat, nominal_kwh=0.0)
    # battery_scaling_auto is False before the cycle runs fetch_config_options
    my_predbat.battery_scaling_auto = False
    my_predbat.ha_interface.dummy_items.pop(sensor_name, None)
    # Ensure soc_max is absent from args (simulating no apps.yaml entry)
    my_predbat.args.pop("soc_max", None)
    my_predbat.set_arg("soc_max_nominal", 0.0, index=0)

    inv.find_battery_size = lambda _nc=0: expected_size

    try:
        inv.battery_size_tracking()

        # battery_scaling_auto must have been auto-enabled
        if not my_predbat.battery_scaling_auto:
            print("ERROR: battery_scaling_auto was not auto-enabled when soc_max=0")
            failed = True

        # soc_max must be the measured value, not the 8 kWh default
        if abs(inv.soc_max - expected_size) > 0.01:
            print("ERROR: First call soc_max={:.3f} kWh, expected {:.3f} kWh (not 8.0 default)".format(inv.soc_max, expected_size))
            failed = True
        else:
            print("SUCCESS: First call set soc_max={:.3f} kWh correctly from find_battery_size".format(inv.soc_max))

        if my_predbat.get_arg("soc_max", default=0.0, index=0):
            print("ERROR: the estimate must not be written back into soc_max, got {}".format(my_predbat.get_arg("soc_max", default=0.0, index=0)))
            failed = True

        # --- Second cycle: new Inverter reads from args (soc_max still unset) ---
        # In real operation fetch_config_options resets battery_scaling_auto to whatever
        # is in apps.yaml (False when not configured).
        my_predbat.battery_scaling_auto = False

        inv2 = _make_inv_for_scaling(my_predbat, nominal_kwh=0.0)
        # Simulate Inverter.refresh_config reading soc_max from args
        inv2.nominal_capacity = my_predbat.get_arg("soc_max", default=0.0, index=0)
        inv2.soc_max = inv2.nominal_capacity * inv2.battery_scaling

        # find_battery_size must NOT be called on the second cycle (today already in history)
        second_calls = [0]

        def mock_find_second_call(_nc=0):
            second_calls[0] += 1
            return expected_size

        inv2.find_battery_size = mock_find_second_call

        inv2.battery_size_tracking()

        if second_calls[0] > 0:
            print("WARN: find_battery_size was called on second cycle (today already in history)")

        if abs(inv2.soc_max - expected_size) > 0.01:
            print("ERROR: Second call soc_max={:.3f} kWh, expected {:.3f} kWh - " "value should not have been reset to the 8 kWh fallback".format(inv2.soc_max, expected_size))
            failed = True
        else:
            print("SUCCESS: Second call preserved soc_max={:.3f} kWh correctly".format(inv2.soc_max))

        if not failed:
            print("SUCCESS: soc_max calculated on first call and persisted across second call")

    except Exception as e:
        print("ERROR: test_battery_size_tracking_unset_soc_max_persists raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    my_predbat.battery_scaling_auto = False
    return failed


def test_battery_size_tracking_transient_unavailable_recovers(my_predbat):
    """
    Regression test: a transient 'unavailable' read of a configured soc_max sensor must not
    pin the battery size to the 8 kWh default.

    Models three consecutive 5-minute cycles (a fresh Inverter is created each cycle, so only
    the base.args cache persists between them):
      1. soc_max source reads a valid 28.35 kWh -> soc_max == 28.35, soc_max_nominal persisted.
      2. soc_max source reads 'unavailable' (get_arg returns 0.0) -> soc_max restored from
         soc_max_nominal to ~28.35 (NOT 8.0), and the soc_max arg is not clobbered with 8.0.
      3. soc_max source reads valid 28.35 again -> still 28.35.
    """
    print("*** Running test: battery_size_tracking_transient_unavailable_recovers ***")
    failed = False
    real_size = 28.35  # kWh - sum of both batteries on the real-world SolarEdge dual setup

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    my_predbat.ha_interface.dummy_items.pop(sensor_name, None)
    # Configured system: battery_scaling_auto is off and starts with no persisted nominal/fallback
    my_predbat.battery_scaling_auto = False
    my_predbat.args.pop("soc_max", None)
    my_predbat.set_arg("soc_max_nominal", 0.0, index=0)
    setup_predbat(my_predbat)
    # No calibration history, so find_battery_size returns None during each cycle's construction
    remove_test_history_data(my_predbat)

    def run_cycle(soc_max_read):
        """Simulate one 5-minute cycle: a fresh Inverter reads soc_max from the args cache.

        soc_max_read is the value the configured source reports (None models an 'unavailable'
        sensor, where get_arg falls back to its 0.0 default). Inverter.__init__ runs the full
        battery_size_tracking, so this exercises the real per-cycle path.
        """
        if soc_max_read is None:
            my_predbat.args.pop("soc_max", None)
        else:
            my_predbat.set_arg("soc_max", soc_max_read, index=0)
        return Inverter(my_predbat, 0)

    try:
        # --- Cycle 1: source reads valid 28.35 ---
        inv1 = run_cycle(real_size)
        if abs(inv1.soc_max - real_size) > 0.01:
            print("ERROR: Cycle 1 soc_max={:.3f}, expected {:.3f}".format(inv1.soc_max, real_size))
            failed = True
        if abs(my_predbat.get_arg("soc_max_nominal", default=0.0, index=0) - real_size) > 0.01:
            print("ERROR: Cycle 1 did not persist soc_max_nominal={:.3f}".format(real_size))
            failed = True

        # --- Cycle 2: source 'unavailable' -> get_arg returns the 0.0 default ---
        inv2 = run_cycle(None)
        if abs(inv2.soc_max - real_size) > 0.01:
            print("ERROR: Cycle 2 soc_max={:.3f} after transient outage, expected restored {:.3f} (NOT 8.0 default)".format(inv2.soc_max, real_size))
            failed = True
        # The 8 kWh fallback must never have clobbered the configured soc_max arg
        soc_max_arg = my_predbat.get_arg("soc_max", default=0.0, index=0)
        if abs(soc_max_arg - 8.0) < 0.01:
            print("ERROR: Cycle 2 pinned soc_max arg to 8.0 - configured source would stay clobbered until restart")
            failed = True
        # soc_max_nominal must remain intact (not wiped to 0)
        if abs(my_predbat.get_arg("soc_max_nominal", default=0.0, index=0) - real_size) > 0.01:
            print("ERROR: Cycle 2 wiped soc_max_nominal recovery value")
            failed = True

        # --- Cycle 3: source recovers ---
        inv3 = run_cycle(real_size)
        if abs(inv3.soc_max - real_size) > 0.01:
            print("ERROR: Cycle 3 soc_max={:.3f} after recovery, expected {:.3f}".format(inv3.soc_max, real_size))
            failed = True

        if not failed:
            print("SUCCESS: transient unavailable soc_max recovered to {:.3f} kWh without pinning 8 kWh".format(real_size))
    except Exception as e:
        print("ERROR: test_battery_size_tracking_transient_unavailable_recovers raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    my_predbat.battery_scaling_auto = False
    return failed


def test_battery_size_tracking_fallback_non_sticky(my_predbat):
    """
    Regression test: the genuine first-run 8 kWh fallback still applies, but is non-sticky.

    With no configured soc_max, no persisted nominal and no calibration history, soc_max falls
    back to 8.0 for the cycle - but must NOT cache 8.0 into the soc_max / soc_max_nominal args,
    so a later cycle where the source becomes readable recovers the real value automatically.
    """
    print("*** Running test: battery_size_tracking_fallback_non_sticky ***")
    failed = False
    real_size = 9.5  # kWh - value the source reports once it becomes available

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    my_predbat.ha_interface.dummy_items.pop(sensor_name, None)
    my_predbat.battery_scaling_auto = False
    my_predbat.args.pop("soc_max", None)
    my_predbat.set_arg("soc_max_nominal", 0.0, index=0)
    setup_predbat(my_predbat)
    # No calibration history, so find_battery_size returns None during each cycle's construction
    remove_test_history_data(my_predbat)

    def run_cycle(soc_max_read):
        """Simulate one 5-minute cycle via a fresh Inverter (see the transient test)."""
        if soc_max_read is None:
            my_predbat.args.pop("soc_max", None)
        else:
            my_predbat.set_arg("soc_max", soc_max_read, index=0)
        return Inverter(my_predbat, 0)

    try:
        # --- Cycle 1: nothing configured, no history -> 8 kWh fallback ---
        inv = run_cycle(None)

        if abs(inv.soc_max - 8.0) > 0.001:
            print("ERROR: fallback soc_max expected 8.0, got {:.3f}".format(inv.soc_max))
            failed = True
        # The fallback must NOT have been cached into the args
        if abs(my_predbat.get_arg("soc_max", default=0.0, index=0) - 8.0) < 0.01:
            print("ERROR: fallback pinned soc_max arg to 8.0 (should stay unset so it self-heals)")
            failed = True
        if abs(my_predbat.get_arg("soc_max_nominal", default=0.0, index=0) - 8.0) < 0.01:
            print("ERROR: fallback pinned soc_max_nominal arg to 8.0")
            failed = True

        # --- Cycle 2: source now readable -> recovers to the real value, not stuck at 8.0 ---
        # battery_scaling_auto was auto-enabled by cycle 1 (nominal was 0); the recovered read now
        # provides a real nominal, so soc_max must follow the source rather than the 8 kWh fallback.
        inv2 = run_cycle(real_size)

        if abs(inv2.soc_max - real_size) > 0.01:
            print("ERROR: after source recovered soc_max={:.3f}, expected {:.3f} (fallback was sticky)".format(inv2.soc_max, real_size))
            failed = True

        if not failed:
            print("SUCCESS: 8 kWh fallback applied for the cycle and self-healed to {:.3f} kWh once readable".format(real_size))
    except Exception as e:
        print("ERROR: test_battery_size_tracking_fallback_non_sticky raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    my_predbat.battery_scaling_auto = False
    return failed


def test_battery_size_tracking_soc_max_fallback(my_predbat):
    """
    With soc_max unset and no estimate yet, soc_max_fallback is planned with instead of the 8 kWh
    default, and battery_scaling_auto is still enabled so the estimator can replace it.
    """
    print("*** Running test: battery_size_tracking_soc_max_fallback ***")
    failed = False
    inv = _make_inv_for_scaling(my_predbat, nominal_kwh=0.0)
    my_predbat.battery_scaling_auto = False
    my_predbat.args["soc_max_fallback"] = [7.2]
    # Earlier tests leave a soc_max behind; this one is about a user who never set it
    saved_soc_max = my_predbat.args.pop("soc_max", None)

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    my_predbat.ha_interface.dummy_items.pop(sensor_name, None)
    inv.find_battery_size = lambda _nc=0: None

    try:
        inv.battery_size_tracking()
        if not my_predbat.battery_scaling_auto:
            print("ERROR: battery_scaling_auto was not enabled when soc_max is unset and only soc_max_fallback is given")
            failed = True
        if abs(inv.soc_max - 7.2) > 0.001:
            print("ERROR: soc_max expected soc_max_fallback 7.2, got {:.3f}".format(inv.soc_max))
            failed = True
        if abs(inv.nominal_capacity - 7.2) > 0.001:
            print("ERROR: nominal_capacity expected 7.2 for this cycle, got {:.3f}".format(inv.nominal_capacity))
            failed = True
        if my_predbat.get_arg("soc_max", default=0.0, index=0):
            print("ERROR: the fallback must not be persisted into soc_max, got {}".format(my_predbat.get_arg("soc_max", default=0.0, index=0)))
            failed = True
        if not failed:
            print("SUCCESS: soc_max_fallback used until an estimate exists")
    except Exception as e:
        print("ERROR: test_battery_size_tracking_soc_max_fallback raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    my_predbat.args.pop("soc_max_fallback", None)
    if saved_soc_max is not None:
        my_predbat.args["soc_max"] = saved_soc_max
    my_predbat.battery_scaling_auto = False
    return failed


def test_battery_size_tracking_estimate_beats_fallback(my_predbat):
    """
    Once find_battery_size() has a figure it is used, even when it is far from soc_max_fallback:
    a bank whose inverter is set to half its Ah reports 7.2 kWh but measures ~14.4 kWh.
    """
    print("*** Running test: battery_size_tracking_estimate_beats_fallback ***")
    failed = False
    inv = _make_inv_for_scaling(my_predbat, nominal_kwh=0.0)
    my_predbat.battery_scaling_auto = False
    my_predbat.args["soc_max_fallback"] = [7.2]

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    my_predbat.ha_interface.dummy_items.pop(sensor_name, None)
    inv.find_battery_size = lambda _nc=0: 14.4

    try:
        inv.battery_size_tracking()
        if abs(inv.soc_max - 14.4) > 0.001:
            print("ERROR: soc_max expected the 14.4 kWh estimate, got {:.3f}".format(inv.soc_max))
            failed = True
        else:
            print("SUCCESS: estimate {:.2f} kWh replaced soc_max_fallback".format(inv.soc_max))
    except Exception as e:
        print("ERROR: test_battery_size_tracking_estimate_beats_fallback raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    my_predbat.args.pop("soc_max_fallback", None)
    my_predbat.battery_scaling_auto = False
    return failed


def test_find_battery_size_nominal_band_vs_fallback(my_predbat):
    """
    A wrongly-reported size bound as soc_max becomes the nominal whose 0.65-1.20 band rejects every
    real charge, so the estimator can never correct it. Bound as soc_max_fallback (nominal 0) the
    band is off and the true size is found.
    """
    print("*** Running test: find_battery_size_nominal_band_vs_fallback ***")
    failed = False
    true_size = 14.4
    reported_size = 7.2
    inv = Inverter(my_predbat, 0)
    inv.battery_rate_max_charge = 2600 / 60000
    inv.battery_rate_max_discharge = 2600 / 60000
    inv.soc_max = reported_size
    inv.battery_scaling = 1.0
    setup_predbat(my_predbat)
    create_test_history_data(my_predbat, num_days=2, battery_size_kwh=true_size)

    try:
        banded = inv.find_battery_size(reported_size)
        if banded:
            print("ERROR: with the wrong size as nominal the band should reject every sample, got {}".format(banded))
            failed = True
        estimate_no_band = inv.find_battery_size(0)
        if not estimate_no_band or not (true_size * 0.8 <= estimate_no_band <= true_size * 1.2):
            print("ERROR: with no nominal the estimate should be near {} kWh, got {}".format(true_size, estimate_no_band))
            failed = True
        if not failed:
            print("SUCCESS: banded estimate rejected, estimate with no band {} kWh".format(estimate_no_band))
    except Exception as e:
        print("ERROR: test_find_battery_size_nominal_band_vs_fallback raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    remove_test_history_data(my_predbat)
    return failed


def test_find_battery_size_prefers_battery_size_power(my_predbat):
    """
    find_battery_size() integrates battery_size_power when it is set, rather than battery_power.
    Here battery_power points at a sensor with no history, so an estimate proves the other was read.
    """
    print("*** Running test: find_battery_size_prefers_battery_size_power ***")
    failed = False
    expected_battery_size = 10.0
    inv = Inverter(my_predbat, 0)
    inv.battery_rate_max_charge = 2600 / 60000
    inv.battery_rate_max_discharge = 2600 / 60000
    inv.soc_max = expected_battery_size
    inv.battery_scaling = 1.0
    setup_predbat(my_predbat)
    create_test_history_data(my_predbat, num_days=2, battery_size_kwh=expected_battery_size)
    my_predbat.args["battery_power"] = ["sensor.battery_power_no_history"]
    my_predbat.args["battery_size_power"] = ["sensor.battery_power"]

    try:
        estimated_size = inv.find_battery_size(expected_battery_size)
        if not estimated_size or not (expected_battery_size * 0.8 <= estimated_size <= expected_battery_size * 1.2):
            print("ERROR: expected an estimate near {} kWh from battery_size_power, got {}".format(expected_battery_size, estimated_size))
            failed = True
        my_predbat.args.pop("battery_size_power", None)
        if inv.find_battery_size(expected_battery_size):
            print("ERROR: without battery_size_power the estimate should come from battery_power, which has no history here")
            failed = True
        if not failed:
            print("SUCCESS: battery_size_power used for the estimate ({} kWh)".format(estimated_size))
    except Exception as e:
        print("ERROR: test_find_battery_size_prefers_battery_size_power raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    my_predbat.args.pop("battery_size_power", None)
    setup_predbat(my_predbat)
    remove_test_history_data(my_predbat)
    return failed


def test_battery_size_tracking_stale_nominal_state_ignored(my_predbat):
    """
    With soc_max unset and no measurement in the history, the sensor state is only the nominal it was
    published with while soc_max was still set (a Sunsynk installer-entered 7.2 kWh before
    soc_max_fallback existed). It must not be planned with as if it had been measured.
    """
    print("*** Running test: battery_size_tracking_stale_nominal_state_ignored ***")
    failed = False
    inv = _make_inv_for_scaling(my_predbat, nominal_kwh=0.0)
    my_predbat.battery_scaling_auto = False
    my_predbat.args["soc_max_fallback"] = [6.0]
    saved_soc_max = my_predbat.args.pop("soc_max", None)

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    today_key = str(my_predbat.now_utc.date())
    yesterday_key = str(my_predbat.now_utc.date() - timedelta(days=1))
    recent_attempt = (my_predbat.now_utc - timedelta(minutes=10)).isoformat()
    # Set after building the Inverter, whose own tracking cycle would otherwise overwrite it
    my_predbat.ha_interface.dummy_items[sensor_name] = {"state": "7.2", "history": {yesterday_key: None, today_key: None}, "nominal_capacity": 7.2, "last_attempt": recent_attempt}
    inv.find_battery_size = lambda _nc=0: None

    try:
        inv.battery_size_tracking()
        if abs(inv.soc_max - 6.0) > 0.001:
            print("ERROR: soc_max expected soc_max_fallback 6.0, got {:.3f} - the stale 7.2 state was read as a measurement".format(inv.soc_max))
            failed = True
        if my_predbat.get_arg("soc_max", default=0.0, index=0):
            print("ERROR: soc_max arg must stay unset, got {}".format(my_predbat.get_arg("soc_max", default=0.0, index=0)))
            failed = True
        if not failed:
            print("SUCCESS: a nominal-only sensor state is not treated as a measured size when soc_max is unset")
    except Exception as e:
        print("ERROR: test_battery_size_tracking_stale_nominal_state_ignored raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    my_predbat.args.pop("soc_max_fallback", None)
    if saved_soc_max is not None:
        my_predbat.args["soc_max"] = saved_soc_max
    my_predbat.battery_scaling_auto = False
    return failed


def test_battery_size_tracking_estimate_not_pinned(my_predbat):
    """
    With soc_max unset the first estimate must not become the nominal for later days: if it did, the
    clamp and find_battery_size's plausibility band would hold every later estimate near it, so a
    low first figure (7.2 kWh) could never move to the real 13.3 kWh.
    """
    print("*** Running test: battery_size_tracking_estimate_not_pinned ***")
    failed = False
    saved_soc_max = my_predbat.args.pop("soc_max", None)
    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)

    try:
        # Day 1: soc_max unset, the estimator measures 7.2 kWh. Building an Inverter already runs a
        # tracking cycle against the real estimator, so the sensor is cleared after it.
        inv = _make_inv_for_scaling(my_predbat, nominal_kwh=0.0)
        my_predbat.ha_interface.dummy_items.pop(sensor_name, None)
        my_predbat.battery_scaling_auto = False
        inv.find_battery_size = lambda _nc=0: 7.2
        inv.battery_size_tracking()
        if abs(inv.soc_max - 7.2) > 0.001:
            print("ERROR: day 1 soc_max expected 7.2, got {:.3f}".format(inv.soc_max))
            failed = True

        # Day 2: move the recorded result to yesterday so today is calculated again
        today_key = str(my_predbat.now_utc.date())
        yesterday_key = str(my_predbat.now_utc.date() - timedelta(days=1))
        day_one = dict(my_predbat.ha_interface.dummy_items[sensor_name])
        day_one["history"] = {yesterday_key: day_one["history"][today_key]}

        my_predbat.battery_scaling_auto = False
        inv2 = _make_inv_for_scaling(my_predbat, nominal_kwh=0.0)
        my_predbat.ha_interface.dummy_items[sensor_name] = day_one
        inv2.nominal_capacity = my_predbat.get_arg("soc_max", default=0.0, index=0)
        inv2.soc_max = inv2.nominal_capacity * inv2.battery_scaling
        nominal_seen = []

        def find_real_size(nominal_capacity=0):
            """Record the nominal the estimator was banded against and return the real size."""
            nominal_seen.append(nominal_capacity)
            return 13.3

        inv2.find_battery_size = find_real_size
        inv2.battery_size_tracking()

        if nominal_seen != [0.0]:
            print("ERROR: day 2 find_battery_size must run without a nominal (no band), got {}".format(nominal_seen))
            failed = True
        expected = (7.2 + 13.3) / 2
        if abs(inv2.soc_max - expected) > 0.01:
            print("ERROR: day 2 soc_max expected the unclamped mean {:.3f}, got {:.3f}".format(expected, inv2.soc_max))
            failed = True
        if not failed:
            print("SUCCESS: an estimate made with soc_max unset stays an estimate and can move on later days")
    except Exception as e:
        print("ERROR: test_battery_size_tracking_estimate_not_pinned raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    if saved_soc_max is not None:
        my_predbat.args["soc_max"] = saved_soc_max
    my_predbat.battery_scaling_auto = False
    return failed


def test_find_battery_size_rejects_implausible_estimate(my_predbat):
    """
    With no nominal configured, a battery size estimate above BATTERY_SIZE_ESTIMATE_MAX_KWH is thrown away (#6454).

    A 10 kWh battery whose power sensor reads 1000x too high measures as about 10,000 kWh. Before the cap one such sample
    became the planned size and the plan could not finish; now every sample is rejected and no size is returned.
    """
    print("*** Running test: find_battery_size_rejects_implausible_estimate ***")
    failed = False

    inv = Inverter(my_predbat, 0)
    inv.battery_rate_max_charge = 2600 / 60000
    inv.battery_rate_max_discharge = 2600 / 60000
    inv.soc_max = 0
    inv.battery_scaling = 1.0
    setup_predbat(my_predbat)

    # The same history with a correctly scaled sensor still measures about 10 kWh, so the cap is what rejects the scaled one
    create_test_history_data(my_predbat, num_days=2, battery_size_kwh=10.0)
    good_size = inv.find_battery_size(0)
    if not good_size or not (8.0 <= good_size <= 12.0):
        print("ERROR: a correctly scaled history should measure about 10 kWh with no nominal, got {}".format(good_size))
        failed = True

    create_test_history_data(my_predbat, num_days=2, battery_size_kwh=10.0, power_scale=1000.0)
    bad_size = inv.find_battery_size(0)
    if bad_size:
        print("ERROR: an estimate 1000x too large should be rejected with no nominal configured, got {} kWh".format(bad_size))
        failed = True
    elif not failed:
        print("SUCCESS: implausible estimate rejected, correctly scaled history still measured {} kWh".format(good_size))

    remove_test_history_data(my_predbat)
    return failed


def test_update_soc_max_calculated_sensor_drops_implausible_history(my_predbat):
    """
    With no nominal configured, days stored above BATTERY_SIZE_ESTIMATE_MAX_KWH are left out of the mean (#6454).

    They were recorded before find_battery_size capped its samples and would otherwise keep the planned size wrong for a
    week. With a nominal configured the band in find_battery_size is the check, so large stored values are kept.
    """
    print("*** Running test: update_soc_max_calculated_sensor_drops_implausible_history ***")
    failed = False
    from datetime import timedelta as td

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    today = my_predbat.now_utc.date()

    inv = Inverter(my_predbat, 0)
    inv.soc_max = 0
    inv.nominal_capacity = 0
    inv.battery_scaling = 1.0
    my_predbat.ha_interface.dummy_items[sensor_name] = {"state": "6821.4", "history": {str(today - td(days=2)): 9127.67, str(today - td(days=1)): 4515.12}}
    result = inv.update_soc_max_calculated_sensor(12.4, 0)
    if result is None or abs(result - 12.4) > 0.01:
        print("ERROR: with no nominal the stored 9127.67 and 4515.12 kWh days should be ignored leaving 12.4 kWh, got {}".format(result))
        failed = True

    # Every stored value implausible and nothing new: no mean at all, so the caller falls back rather than plans with them
    my_predbat.ha_interface.dummy_items[sensor_name] = {"state": "6821.4", "history": {str(today - td(days=2)): 9127.67, str(today - td(days=1)): 4515.12}}
    result = inv.update_soc_max_calculated_sensor(None, 0)
    if result is not None:
        print("ERROR: with only implausible stored days the mean should be None, got {}".format(result))
        failed = True

    # A configured 150 kWh battery keeps its large measurements
    big = _make_inv_for_scaling(my_predbat, 150.0)
    my_predbat.ha_interface.dummy_items[sensor_name] = {"state": "142.0", "history": {str(today - td(days=2)): 140.0, str(today - td(days=1)): 144.0}}
    result = big.update_soc_max_calculated_sensor(142.0, 150.0)
    if result is None or abs(result - 142.0) > 0.01:
        print("ERROR: with a 150 kWh nominal, stored values above 100 kWh should be kept (mean 142.0), got {}".format(result))
        failed = True

    if not failed:
        print("SUCCESS: implausible stored sizes ignored only when no nominal is configured")
    return failed


def test_battery_size_tracking_drops_implausible_stored_mean(my_predbat):
    """
    With no nominal, a mean above BATTERY_SIZE_ESTIMATE_MAX_KWH already stored for today is not planned with (#6454).

    Before the cap, an instance could record 4515 kWh for today; every later cycle that day read that state back and
    planned with it. Now the stored mean is dropped and the size is measured again the same cycle.
    """
    print("*** Running test: battery_size_tracking_drops_implausible_stored_mean ***")
    failed = False

    inv = _make_inv_for_scaling(my_predbat, nominal_kwh=0.0)
    inv.soc_max = 0
    inv.nominal_capacity = 0
    my_predbat.battery_scaling_auto = True

    sensor_name = "sensor.{}_soc_max_calculated".format(my_predbat.prefix)
    today_key = str(my_predbat.now_utc.date())
    my_predbat.ha_interface.dummy_items[sensor_name] = {"state": "4515.12", "history": {today_key: 4515.12}, "last_attempt": my_predbat.now_utc.isoformat()}

    calls = []

    def measured(_nc=0):
        """Record the call and return a realistic size."""
        calls.append(_nc)
        return 12.4

    inv.find_battery_size = measured
    try:
        inv.battery_size_tracking()
        if not calls:
            print("ERROR: an implausible stored mean for today should be measured again, but find_battery_size was not called")
            failed = True
        if abs(inv.soc_max - 12.4) > 0.001:
            print("ERROR: soc_max should be the new 12.4 kWh measurement, got {}".format(inv.soc_max))
            failed = True
        if not failed:
            print("SUCCESS: implausible stored mean dropped, soc_max re-measured as {} kWh".format(inv.soc_max))
    except Exception as e:
        print("ERROR: test raised exception: {}".format(e))
        import traceback

        traceback.print_exc()
        failed = True

    my_predbat.battery_scaling_auto = False
    return failed


def run_find_battery_size_tests(my_predbat):
    """
    Run all find_battery_size tests
    """

    my_predbat = PredBat()
    my_predbat.states = {}
    my_predbat.reset()
    my_predbat.update_time()
    my_predbat.ha_interface = TestHAInterface()
    my_predbat.ha_interface.history_enable = True
    my_predbat.auto_config()
    # inverter_type no longer defaults to GE, so name it for the tests that never set one
    my_predbat.args["inverter_type"] = ["GE"]
    my_predbat.load_user_config()
    my_predbat.fetch_config_options()
    my_predbat.forecast_minutes = 48 * 60
    my_predbat.max_days_previous = 2  # Reduced from 7 for faster testing
    my_predbat.minutes_now = 1440

    failed = False
    print("**** Running find_battery_size tests ****")

    failed |= test_find_battery_size_basic(my_predbat)
    if failed:
        return failed

    failed |= test_find_battery_size_soc_kw(my_predbat)
    if failed:
        return failed

    failed |= test_find_battery_size_soc_kw_unavailable(my_predbat)
    if failed:
        return failed

    failed |= test_find_battery_size_no_data(my_predbat)
    if failed:
        return failed

    failed |= test_find_battery_size_no_sensors(my_predbat)
    if failed:
        return failed

    failed |= test_find_battery_size_inverted_power(my_predbat)
    if failed:
        return failed

    failed |= test_find_battery_size_wrong_sign_hint(my_predbat)
    if failed:
        return failed

    failed |= test_find_battery_size_different_size(my_predbat)
    if failed:
        return failed

    failed |= test_find_battery_size_rejects_soc_glitches(my_predbat)
    if failed:
        return failed

    failed |= test_find_battery_size_small_pack_fast_charge(my_predbat)
    if failed:
        return failed

    failed |= test_find_battery_size_band_floor_scales(my_predbat)
    if failed:
        return failed

    failed |= test_find_battery_size_rejects_implausible_estimate(my_predbat)
    if failed:
        return failed

    failed |= test_update_soc_max_calculated_sensor_drops_implausible_history(my_predbat)
    if failed:
        return failed

    failed |= test_battery_size_tracking_drops_implausible_stored_mean(my_predbat)
    if failed:
        return failed

    failed |= test_battery_scaling_auto_basic(my_predbat)
    if failed:
        return failed

    failed |= test_battery_scaling_auto_single_sample(my_predbat)
    if failed:
        return failed

    failed |= test_battery_scaling_auto_clamping(my_predbat)
    if failed:
        return failed

    failed |= test_battery_scaling_auto_preserves_configured_scaling(my_predbat)
    if failed:
        return failed

    failed |= test_battery_scaling_auto_skip_today(my_predbat)
    if failed:
        return failed

    failed |= test_battery_scaling_auto_history_survives_ha_restart(my_predbat)
    if failed:
        return failed

    failed |= test_battery_scaling_auto_state_survives_restart_after_today_recorded(my_predbat)
    if failed:
        return failed

    failed |= test_battery_scaling_auto_none_today_survives_restart(my_predbat)
    if failed:
        return failed

    failed |= test_battery_scaling_auto_all_none_survives_restart(my_predbat)
    if failed:
        return failed

    failed |= test_battery_scaling_auto_invalid_history_survives_restart(my_predbat)
    if failed:
        return failed

    failed |= test_battery_scaling_auto_no_result(my_predbat)
    if failed:
        return failed

    failed |= test_battery_scaling_auto_history_pruning(my_predbat)
    if failed:
        return failed

    failed |= test_battery_size_tracking_auto_enable(my_predbat)
    if failed:
        return failed

    failed |= test_battery_size_tracking_no_nominal(my_predbat)
    if failed:
        return failed

    failed |= test_battery_size_tracking_none_stored_on_failure(my_predbat)
    if failed:
        return failed

    failed |= test_battery_size_tracking_skip_after_none(my_predbat)
    if failed:
        return failed

    failed |= test_update_soc_max_calculated_sensor_all_none(my_predbat)
    if failed:
        return failed

    failed |= test_update_soc_max_calculated_sensor_mixed_none(my_predbat)
    if failed:
        return failed

    failed |= test_find_battery_size_with_scaling(my_predbat)
    if failed:
        return failed

    failed |= test_battery_size_tracking_unset_soc_max_persists(my_predbat)
    if failed:
        return failed

    failed |= test_battery_size_tracking_transient_unavailable_recovers(my_predbat)
    if failed:
        return failed

    failed |= test_battery_size_tracking_fallback_non_sticky(my_predbat)
    if failed:
        return failed

    failed |= test_battery_size_tracking_soc_max_fallback(my_predbat)
    failed |= test_battery_size_tracking_stale_nominal_state_ignored(my_predbat)
    failed |= test_battery_size_tracking_estimate_not_pinned(my_predbat)
    if failed:
        return failed

    failed |= test_battery_size_tracking_estimate_beats_fallback(my_predbat)
    if failed:
        return failed

    failed |= test_find_battery_size_nominal_band_vs_fallback(my_predbat)
    if failed:
        return failed

    failed |= test_find_battery_size_prefers_battery_size_power(my_predbat)
    if failed:
        return failed

    print("**** find_battery_size tests completed ****")
    return failed
