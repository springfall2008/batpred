# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""The Powerwall SoC Predbat acts on is estimated between Tesla's slow percentage_charged updates.

Tesla's cloud refreshes live_status percentage_charged only about every 5 minutes, while battery_power changes on
every 120 s poll, and the response timestamp is just the time of the request. During a 6 kW export that left the
reading about 4% behind, so a target-based export stop overshot (21% target, ended near 18%). The component now
treats a changed percentage as fresh - as of the midpoint since the previous poll - and integrates battery_power
from there, so the soc sensor carries an estimate, with the raw reading and its age as attributes.
"""

from datetime import datetime, timedelta, timezone

from tests.test_teslemetry import MockTeslemetryAPI
from tests.test_infra import run_async

SOC_ENTITY = "sensor.predbat_teslemetry_soc"
START = datetime(2026, 11, 29, 18, 38, 1, tzinfo=timezone.utc)

# A real export on a 13.5 kWh Powerwall 3, as polled every 120 s: (minute offset from START, percentage_charged, battery_power W)
EXPORT_POLLS = [
    (0, 36.77, 5979),
    (2, 36.77, 5860),
    (4, 32.75, 5770),
    (6, 32.75, 5429),
    (8, 29.09, 5430),
    (10, 29.09, 5950),
    (12, 29.09, 5911),
    (14, 25.44, 5819),
    (16, 25.44, 5761),
    (18, 21.42, 5679),
    (20, 21.42, 5459),
    (22, 21.42, 5402),
]


def make_api(capacity_kwh=13.5):
    """A mock component with a settable wall clock and, unless capacity_kwh is None, a known pack size."""
    api = MockTeslemetryAPI()
    api.clock = START
    api._wall_clock = lambda: api.clock
    if capacity_kwh is not None:
        api.publish_soc_max(capacity_kwh)
    return api


def poll(api, minute, soc, battery_power):
    """Run one live_status poll at START + minute with the given reading."""
    api.clock = START + timedelta(minutes=minute)
    api.mock_responses["/api/1/energy_sites/123456/live_status"] = {"response": {"percentage_charged": soc, "battery_power": battery_power, "grid_power": 0, "load_power": 300, "solar_power": 0}}
    run_async(api.fetch_live_status())


def test_replay_export_tracks_fresh_readings():
    """Replaying the export, each new reading lands within 2% of the estimate, where the stale reading was 3.6-4% out."""
    print("**** test_replay_export_tracks_fresh_readings ****")
    failed = False
    api = make_api()
    previous_raw = None
    for minute, soc, battery_power in EXPORT_POLLS:
        if previous_raw is not None and soc != previous_raw:
            # What the component believed one second before the new reading arrived
            api.clock = START + timedelta(minutes=minute) - timedelta(seconds=1)
            before = api.soc_estimate(api._wall_clock().timestamp())
            if abs(before - soc) > 2.0:
                print("ERROR: at minute {} the estimate was {} against a fresh reading of {}".format(minute, before, soc))
                failed = True
        poll(api, minute, soc, battery_power)
        previous_raw = soc
    return failed


def test_estimate_falls_between_readings():
    """Between Tesla updates the published soc falls with the export while the raw attribute stays put."""
    print("**** test_estimate_falls_between_readings ****")
    failed = False
    api = make_api()
    poll(api, 0, 25.44, 6000)
    poll(api, 2, 25.44, 6000)
    published = api.dashboard_items[SOC_ENTITY]
    # 6 kW for the 2 minutes since the reading was first seen is 0.2 kWh, 1.48% of 13.5 kWh
    if abs(published["state"] - 23.96) > 0.01:
        print("ERROR: published soc should be 23.96 after 2 minutes at 6 kW, got {}".format(published["state"]))
        failed = True
    if published["attributes"].get("raw_percent") != 25.44:
        print("ERROR: raw_percent attribute should stay 25.44, got {}".format(published["attributes"].get("raw_percent")))
        failed = True
    if published["attributes"].get("raw_age_seconds") != 120:
        print("ERROR: raw_age_seconds should be 120, got {}".format(published["attributes"].get("raw_age_seconds")))
        failed = True
    if api.last_soc != published["state"]:
        print("ERROR: last_soc should be the estimate {}, got {}".format(published["state"], api.last_soc))
        failed = True
    return failed


def test_new_reading_is_timed_at_poll_midpoint():
    """A changed reading is taken as fresh half way back to the previous poll, so one minute of power is already applied."""
    print("**** test_new_reading_is_timed_at_poll_midpoint ****")
    failed = False
    api = make_api()
    poll(api, 0, 36.77, 6000)
    poll(api, 2, 32.75, 6000)
    published = api.dashboard_items[SOC_ENTITY]
    # One minute at 6 kW is 0.1 kWh, 0.74% of 13.5 kWh
    if abs(published["state"] - 32.01) > 0.01 or published["attributes"].get("raw_age_seconds") != 60:
        print("ERROR: a new reading should be aged 60 s and estimated at 32.01, got {} aged {}".format(published["state"], published["attributes"].get("raw_age_seconds")))
        failed = True
    return failed


def test_discharge_counts_battery_and_inverter_losses():
    """Discharge takes more out of the battery than battery_power shows, by Predbat's battery discharge and inverter losses."""
    print("**** test_discharge_counts_battery_and_inverter_losses ****")
    failed = False
    api = make_api()
    # The losses come from get_arg (the configured loss fractions), not the efficiencies Fetch keeps on base
    losses = {"battery_loss": 0.03, "battery_loss_discharge": 0.03, "inverter_loss": 0.04}
    api.base.get_arg = lambda arg, default=None, **kwargs: losses.get(arg, default)
    poll(api, 0, 50.0, 6000)
    poll(api, 2, 50.0, 6000)
    # 0.2 kWh at the AC side is 0.2 / (0.97 x 0.96) = 0.2148 kWh from the battery, 1.59% of 13.5 kWh
    if abs(api.dashboard_items[SOC_ENTITY]["state"] - 48.41) > 0.01:
        print("ERROR: 2 minutes at 6 kW with 3% battery and 4% inverter loss should estimate 48.41%, got {}".format(api.dashboard_items[SOC_ENTITY]["state"]))
        failed = True
    return failed


def test_battery_stopped_at_reserve_keeps_reading():
    """A battery that has stopped at its reserve reads 0 W, so its new reading is the estimate - not one minute of the old draw below it.

    Taking the previous sample's power over the half poll before a new reading put a freeze held at exactly 74% at
    73.95%, so the next hold reserve (the SoC rounded down) was 73 and the freeze slid 1% at a time.
    """
    print("**** test_battery_stopped_at_reserve_keeps_reading ****")
    failed = False
    api = make_api()
    poll(api, 0, 74.02, 400)
    poll(api, 2, 74.0, 0)
    if api.dashboard_items[SOC_ENTITY]["state"] != 74.0:
        print("ERROR: a battery at rest on a fresh 74% should estimate 74%, got {}".format(api.dashboard_items[SOC_ENTITY]["state"]))
        failed = True
    return failed


def test_charging_never_raises_estimate():
    """The estimate only moves down: charging leaves it at the fresh reading, so a hold's reserve can never land above the real SoC.

    A reserve above the SoC makes a Powerwall charge from the grid, and that charge would feed back into an upward
    estimate and a higher reserve on the next cycle - the reserve ratchet PR #5823 fixed.
    """
    print("**** test_charging_never_raises_estimate ****")
    failed = False
    api = make_api()
    poll(api, 0, 50.0, -5400)
    poll(api, 2, 50.0, -5400)
    if api.dashboard_items[SOC_ENTITY]["state"] != 50.0:
        print("ERROR: charging should leave the estimate at the fresh 50%, got {}".format(api.dashboard_items[SOC_ENTITY]["state"]))
        failed = True
    # A discharge followed by a shorter charge nets out downwards: 4 minutes at 6 kW less 2 minutes at 6 kW is 0.2 kWh, 1.48%
    api = make_api()
    poll(api, 0, 50.0, 6000)
    poll(api, 4, 50.0, -6000)
    poll(api, 6, 50.0, -6000)
    if abs(api.dashboard_items[SOC_ENTITY]["state"] - 48.52) > 0.01:
        print("ERROR: a net discharge of 0.2 kWh should estimate 48.52%, got {}".format(api.dashboard_items[SOC_ENTITY]["state"]))
        failed = True
    return failed


def test_estimate_clamped_and_bounded():
    """The estimate stays within 0-100% and stops projecting 10 minutes after the last fresh reading."""
    print("**** test_estimate_clamped_and_bounded ****")
    failed = False
    api = make_api()
    # 2 minutes at 6 kW is 1.48%, more than the 1% left
    poll(api, 0, 1.0, 6000)
    poll(api, 2, 1.0, 6000)
    if api.dashboard_items[SOC_ENTITY]["state"] != 0.0:
        print("ERROR: an estimate below 0% should clamp to 0, got {}".format(api.dashboard_items[SOC_ENTITY]["state"]))
        failed = True
    api = make_api()
    poll(api, 0, 50.0, 1350)
    for minute in range(2, 31, 2):
        poll(api, minute, 50.0, 1350)
    # 1.35 kW for at most 10 minutes is 0.225 kWh, 1.67% of 13.5 kWh, however long the reading stays stuck
    if abs(api.dashboard_items[SOC_ENTITY]["state"] - 48.33) > 0.01:
        print("ERROR: a reading stuck for 30 minutes should only be projected 10 minutes (48.33), got {}".format(api.dashboard_items[SOC_ENTITY]["state"]))
        failed = True
    return failed


def test_no_capacity_publishes_raw():
    """Without a known pack size there is nothing to integrate against, so the raw reading is published as before."""
    print("**** test_no_capacity_publishes_raw ****")
    failed = False
    api = make_api(capacity_kwh=None)
    poll(api, 0, 40.0, 6000)
    poll(api, 2, 40.0, 6000)
    if api.dashboard_items[SOC_ENTITY]["state"] != 40.0 or api.last_soc != 40.0:
        print("ERROR: with no capacity the raw 40% should be published, got {}".format(api.dashboard_items[SOC_ENTITY]["state"]))
        failed = True
    return failed


def test_run_cycle_refreshes_estimate_between_polls():
    """A run() cycle between live polls moves the published soc and the scheduler's SoC on with the clock."""
    print("**** test_run_cycle_refreshes_estimate_between_polls ****")
    failed = False
    api = make_api()
    api.site_info_done = True
    api.schedule_loaded = True
    poll(api, 0, 25.44, 6000)
    poll(api, 2, 25.44, 6000)
    api.last_live_poll = 120
    api.last_energy_poll = 120
    api.clock = START + timedelta(minutes=3)
    seen = []
    api.evaluate_schedule = lambda minutes_now, soc: seen.append(soc) or {}

    async def assert_device_state(state, force=False):
        """Record nothing: the device tuple is not under test."""
        return True

    async def sync_tariff(force=False):
        """The tariff is not under test."""
        return True

    api.assert_device_state = assert_device_state
    api.sync_tariff = sync_tariff
    api.refresh_discovery = lambda: None
    run_async(api.run(seconds=180))
    # 3 minutes at 6 kW is 0.3 kWh, 2.22% of 13.5 kWh
    if not seen or abs(seen[-1] - 23.22) > 0.01:
        print("ERROR: the scheduler should see the estimate 23.22 one minute after the last poll, saw {}".format(seen))
        failed = True
    if abs(api.dashboard_items[SOC_ENTITY]["state"] - 23.22) > 0.01:
        print("ERROR: the published soc should move on to 23.22 between polls, got {}".format(api.dashboard_items[SOC_ENTITY]["state"]))
        failed = True
    return failed


def test_export_stops_on_estimate():
    """With the raw reading still above a 21% export target, the estimate below it ends the export (TBC on and off)."""
    print("**** test_export_stops_on_estimate ****")
    failed = False
    for tbc in (False, True):
        api = make_api()
        api.tbc_control = tbc
        api.schedule = {"charge": {"enable": 0}, "discharge": {"enable": 1, "start_time": "18:30:00", "end_time": "19:30:00", "soc": 21}, "reserve": 0}
        poll(api, 0, 25.44, 6000)
        poll(api, 4, 25.44, 6000)
        # 4 minutes at 6 kW is 2.96%, so the estimate is 22.48 - still above 21
        if api.evaluate_schedule(18 * 60 + 42, api.last_soc)["export_rule"] != "battery_ok":
            print("ERROR: (tbc {}) at an estimated 22.48% the export should still run".format(tbc))
            failed = True
        api.clock = START + timedelta(minutes=6)
        soc = api.soc_estimate(api._wall_clock().timestamp())
        # 6 minutes at 6 kW is 4.44%, an estimated 21.00 - at the target, so the export ends although the raw reading says 25.44
        if api.evaluate_schedule(18 * 60 + 44, soc)["export_rule"] != "pv_only":
            print("ERROR: (tbc {}) at an estimated {}% against a 21% target the export should stop".format(tbc, soc))
            failed = True
    return failed


def run_teslemetry_soc_estimate_tests(my_predbat=None):
    """Run the Powerwall SoC estimate tests, returning True on failure."""
    failed = False
    failed |= test_replay_export_tracks_fresh_readings()
    failed |= test_estimate_falls_between_readings()
    failed |= test_new_reading_is_timed_at_poll_midpoint()
    failed |= test_charging_never_raises_estimate()
    failed |= test_battery_stopped_at_reserve_keeps_reading()
    failed |= test_discharge_counts_battery_and_inverter_losses()
    failed |= test_estimate_clamped_and_bounded()
    failed |= test_no_capacity_publishes_raw()
    failed |= test_run_cycle_refreshes_estimate_between_polls()
    failed |= test_export_stops_on_estimate()
    return failed
