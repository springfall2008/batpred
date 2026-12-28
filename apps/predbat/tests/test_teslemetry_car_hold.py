# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""A Powerwall must not discharge into the car while Predbat holds it (GH#6925).

Two causes. Predbat disables a charge window before it moves it, and on the first cycle after a restart; each commit
went to the device as it came, so the Powerwall was sent self_consumption and then autonomous a second or two later,
and sometimes kept the first. And a hold that starts just after a charge was set from Tesla's last percentage_charged,
up to about 3% behind, so the battery gave that much to the car before its reserve stopped it.
"""

import asyncio
import threading
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from tests.test_infra import run_async
from tests.test_teslemetry import SITE_INFO, MockTeslemetryAPI, _make_forced_assert_api, command_ok_responses
from tests.teslemetry_sim_harness import PlanWindow, TeslemetryHoldHarness

START = datetime(2026, 12, 23, 2, 30, 1, tzinfo=timezone.utc)
SITE = "/api/1/energy_sites/123456/"
RESERVE = "number.predbat_teslemetry_schedule_reserve"
ENABLE = "switch.predbat_teslemetry_schedule_charge_enable"
START_TIME = "select.predbat_teslemetry_schedule_charge_start_time"
WRITE = "switch.predbat_teslemetry_schedule_write"

DISABLE_CHARGE = [("switch_event", ENABLE, "turn_off"), ("switch_event", WRITE, "turn_on")]
ENABLE_CHARGE = [("switch_event", ENABLE, "turn_on"), ("switch_event", WRITE, "turn_on")]


def make_api():
    """A signal-tariff component at 02:30 on a settable clock, with a 01:00-05:30 charge window committed and already asserted."""
    api = MockTeslemetryAPI()
    api.tbc_control = True
    api.clock = START
    api._wall_clock = lambda: api.clock
    api.get_minutes_now = lambda: api.clock.hour * 60 + api.clock.minute
    api.publish_soc_max(13.5)
    command_ok_responses(api)
    api.schedule["reserve"] = api.pending_schedule["reserve"] = 4
    for schedule in (api.schedule, api.pending_schedule):
        schedule["charge"] = {"start_time": "01:00:00", "end_time": "05:30:00", "soc": 100, "enable": 1}
    poll(api, 0, 50.0, -5000)
    run_async(api.sync_tariff())
    run_async(api.assert_device_state(api.evaluate_schedule(api.get_minutes_now(), api.last_soc)))
    assert api._last_sent["operation_mode"] == "autonomous"
    api.requests_made.clear()
    return api


def poll(api, minute, soc, battery_power):
    """One live_status poll at START + minute with the given reading."""
    api.clock = START + timedelta(minutes=minute)
    api.mock_responses[SITE + "live_status"] = {"response": {"percentage_charged": soc, "battery_power": battery_power}}
    run_async(api.fetch_live_status())


def posts(api, endpoint):
    """The bodies posted to one endpoint so far."""
    return [body for method, path, body in api.requests_made if method == "POST" and path == SITE + endpoint]


def send_events(api, events, wait=0.3):
    """Deliver inverter writes to the component with its loop running, then wait well past the (shortened) settle time."""

    async def deliver():
        """Run the events on the loop the component is given."""
        api.component_loop = asyncio.get_running_loop()
        for handler, entity_id, value in events:
            await getattr(api, handler)(entity_id, value)
        await asyncio.sleep(wait)
        api.component_loop = None

    with patch("teslemetry.COMMIT_SETTLE_SECONDS", 0.05, create=True):
        run_async(deliver())


def test_disable_then_enable_sends_no_self_consumption():
    """A charge window disabled and put back at once never reaches the device as a mode change."""
    api = make_api()
    send_events(api, DISABLE_CHARGE + ENABLE_CHARGE)
    assert posts(api, "operation") == [], "a disable that was replaced sent {}".format(posts(api, "operation"))
    assert posts(api, "time_of_use_settings") == [], "a disable that was replaced pushed a tariff"
    assert api.schedule["charge"]["enable"] == 1


def test_disable_alone_reaches_the_device():
    """A disable with nothing after it is sent, once, without waiting for run()."""
    api = make_api()
    send_events(api, DISABLE_CHARGE)
    assert posts(api, "operation") == [{"default_real_mode": "self_consumption"}], posts(api, "operation")


def test_reset_reserve_then_hold_sends_only_the_hold():
    """The reserve is settled the same way: reset_inverter()'s 0 is replaced by the plan's reserve and is not sent."""
    api = make_api()
    send_events(api, DISABLE_CHARGE + [("number_event", RESERVE, 0), ("number_event", RESERVE, 30)])
    assert posts(api, "backup") == [{"backup_reserve_percent": 30}], posts(api, "backup")


def test_run_does_not_assert_between_commits():
    """A run() cycle landing between the disable and the re-enable leaves the device alone; a later one asserts what stands."""
    api = make_api()
    api.site_info_done = api.schedule_loaded = True
    api.refresh_discovery = lambda: None
    api.last_live_poll = api.last_energy_poll = 60
    for handler, entity_id, value in DISABLE_CHARGE:
        run_async(getattr(api, handler)(entity_id, value))
    run_async(api.run(seconds=60))
    assert posts(api, "operation") == [], "run() asserted a commit that had not settled"
    # With no component loop to wait on, the next cycle is what sends it
    api.clock += timedelta(seconds=60)
    run_async(api.run(seconds=120))
    assert posts(api, "operation") == [{"default_real_mode": "self_consumption"}], posts(api, "operation")


def test_commit_from_another_thread_is_asserted_on_the_component_loop():
    """Predbat commits from its own thread, on a loop that is gone once the call returns; the assert still happens."""
    api = make_api()
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    asserted_on = []
    request = api._request

    async def recording_request(method, path, json_body=None):
        """Note the loop each request is made on."""
        asserted_on.append(asyncio.get_running_loop())
        return await request(method, path, json_body)

    api._request = recording_request
    api.component_loop = loop

    async def commit():
        """The caller's side: the commit and nothing after it."""
        for handler, entity_id, value in DISABLE_CHARGE:
            await getattr(api, handler)(entity_id, value)

    try:
        with patch("teslemetry.COMMIT_SETTLE_SECONDS", 0.05, create=True):
            asyncio.run(commit())
            deadline = time.monotonic() + 5
            while not posts(api, "operation") and time.monotonic() < deadline:
                time.sleep(0.02)
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.close()
    assert posts(api, "operation") == [{"default_real_mode": "self_consumption"}], posts(api, "operation")
    assert asserted_on and all(used is loop for used in asserted_on), "the assert ran on the caller's loop"


def test_mode_is_read_back_after_a_change():
    """A Powerwall still in the old mode a minute after a change is sent the new one again, once - not an hour later."""
    api = _make_forced_assert_api()
    api.tbc_control = True
    api.clock = START
    api._wall_clock = lambda: api.clock
    api.get_minutes_now = lambda: 150
    api.schedule["charge"] = {"start_time": "01:00:00", "end_time": "05:30:00", "soc": 100, "enable": 1}
    # SITE_INFO reports self_consumption throughout: the device accepts autonomous and does not act on it
    assert SITE_INFO["response"]["default_real_mode"] == "self_consumption"
    api.schedule_loaded = True
    run_async(api.run(seconds=0, first=True))
    assert posts(api, "operation") == [{"default_real_mode": "autonomous"}], posts(api, "operation")
    sent = []
    for minute in range(1, 5):
        api.requests_made.clear()
        api.clock = START + timedelta(minutes=minute)
        run_async(api.run(seconds=60 * minute))
        sent.append((len([path for method, path, _ in api.requests_made if method == "GET" and path == SITE + "site_info"]), len(posts(api, "operation"))))
    # (site_info reads, mode writes): the re-send is read back too, and a device that still refuses it is then left to the forced re-assert
    assert sent == [(1, 1), (1, 0), (0, 0), (0, 0)], sent


def start_hold(api, minute, reserve):
    """The charge ends at START + minute and Predbat holds at reserve."""
    api.clock = START + timedelta(minutes=minute)
    send_events(api, DISABLE_CHARGE + [("number_event", RESERVE, reserve)])


def test_hold_after_a_charge_allows_for_the_stale_reading():
    """GH#6925's second example: 63.5% was last reported 3 minutes of 5 kW before the hold, which is at 65% rather than 63%."""
    api = make_api()
    poll(api, 2, 63.5, -5000)
    poll(api, 4, 63.5, -5000)
    start_hold(api, 5, 63)
    # 3 minutes at 5 kW is 0.25 kWh, 1.85% of 13.5 kWh, on top of 63.5
    assert posts(api, "backup") == [{"backup_reserve_percent": 65}], posts(api, "backup")
    assert api.entity_states[RESERVE] == 63, "the schedule entity must keep what Predbat wrote, got {}".format(api.entity_states[RESERVE])
    # The next cycle has a fresh reading, and Predbat's own figure takes over
    api.requests_made.clear()
    poll(api, 6, 65.4, 0)
    send_events(api, [("number_event", RESERVE, 65)])
    assert posts(api, "backup") == [], posts(api, "backup")


def test_hold_reserve_does_not_climb():
    """Only the first reserve of a hold is raised: a Powerwall charging to meet its reserve cannot push the reserve up."""
    api = make_api()
    poll(api, 2, 63.5, -5000)
    poll(api, 4, 63.5, -5000)
    start_hold(api, 5, 63)
    api.requests_made.clear()
    for minute, soc in ((8, 64.2), (13, 65.0), (18, 66.1)):
        # Still filling from the grid, with each reading stale by the time Predbat holds at it
        poll(api, minute, soc, -1400)
        poll(api, minute + 2, soc, -1400)
        send_events(api, [("number_event", RESERVE, int(soc))])
        assert posts(api, "backup")[-1:] in ([], [{"backup_reserve_percent": int(soc)}]), "reserve {} for a request of {}".format(posts(api, "backup"), int(soc))


def test_hold_is_only_raised_when_a_charge_explains_it():
    """No raise without a charge before the hold, for a reserve setting well below the SoC, or above the 80% a Powerwall honours."""
    api = make_api()
    api._charged_since_hold = False
    poll(api, 2, 63.5, -5000)
    poll(api, 4, 63.5, -5000)
    start_hold(api, 5, 63)
    assert posts(api, "backup") == [{"backup_reserve_percent": 63}], "no charge: {}".format(posts(api, "backup"))

    api = make_api()
    poll(api, 2, 63.5, -5000)
    poll(api, 4, 63.5, -5000)
    start_hold(api, 5, 30)
    assert posts(api, "backup") == [{"backup_reserve_percent": 30}], "a reserve setting: {}".format(posts(api, "backup"))

    api = make_api()
    poll(api, 2, 79.5, -5000)
    poll(api, 4, 79.5, -5000)
    start_hold(api, 5, 79)
    assert posts(api, "backup") == [{"backup_reserve_percent": 80}], "a hold near 80%: {}".format(posts(api, "backup"))


def test_raised_hold_expires():
    """If Predbat never writes a reserve of its own, the raised one gives way to the one it asked for."""
    api = make_api()
    poll(api, 2, 63.5, -5000)
    poll(api, 4, 63.5, -5000)
    start_hold(api, 5, 63)
    minutes = api.get_minutes_now()
    assert api.evaluate_schedule(minutes, 63.5)["reserve"] == 65
    api.clock += timedelta(minutes=16)
    assert api.evaluate_schedule(minutes, 63.5)["reserve"] == 63


def test_soc_with_charge_leans_low():
    """soc_with_charge() counts charging only where both polls saw it and only up to the last one, and discharging up to now."""
    api = make_api()
    poll(api, 2, 60.0, -5000)
    poll(api, 4, 60.0, 0)
    # The minute before the reading's first poll counts (0.62%); the charge that stopped some time in the next two does not
    assert abs(api.soc_with_charge(api.clock.timestamp()) - 60.62) < 0.01, api.soc_with_charge(api.clock.timestamp())
    poll(api, 6, 60.0, 5400)
    api.clock += timedelta(minutes=1)
    # 3 minutes at 5.4 kW is 2%
    assert abs(api.soc_with_charge(api.clock.timestamp()) - 58.62) < 0.01, api.soc_with_charge(api.clock.timestamp())
    api.soc_max_kwh = None
    assert api.soc_with_charge(api.clock.timestamp()) is None


def test_estimate_stops_at_the_reserve():
    """A battery discharging to its reserve is not projected past it, which would lower the next hold; one already below it is."""
    api = make_api()
    api._last_sent["backup_reserve"] = 60
    poll(api, 2, 60.5, 6000)
    poll(api, 4, 60.5, 6000)
    # 3 minutes at 6 kW is 2.2%, but the reserve stops it at 60
    assert api.last_soc == 60.0, api.last_soc
    api._last_sent["backup_reserve"] = 4
    api.refresh_soc()
    assert abs(api.last_soc - 58.28) < 0.01, api.last_soc
    api._last_sent["backup_reserve"] = 61
    api.refresh_soc()
    assert abs(api.last_soc - 58.28) < 0.01, "a reserve above the reading says nothing about where the battery is: {}".format(api.last_soc)


CHARGE_START = 2 * 60


CHARGE_END = CHARGE_START + 35
RUN_END = CHARGE_START + 75


def car_harness(charge_end, percent_refresh_offset=0, percent_refresh_minutes=5):
    """A charge from 45% at 02:00 with a 7 kW car charging throughout, on a cloud whose SoC moves on every percent_refresh_minutes."""
    harness = TeslemetryHoldHarness(soc_percent=45, windows=[PlanWindow(CHARGE_START, charge_end, 100)], load_w=lambda now: 7400.0, percent_refresh_minutes=percent_refresh_minutes, percent_refresh_offset=percent_refresh_offset)
    harness.startup(CHARGE_START)
    my_predbat = harness.my_predbat
    my_predbat.num_cars = 1
    my_predbat.car_charging_from_battery = False
    my_predbat.car_charging_now = [True]
    my_predbat.car_charging_slots = [[]]
    return harness


def test_sim_restart_mid_charge_sends_no_mode_change():
    """Execute's restart reset, which disables the charge window and puts it back, reaches the simulated Powerwall as nothing at all."""
    harness = car_harness(CHARGE_START + 60)
    with harness.patched():
        harness.step(CHARGE_START + 5)
        harness.step(CHARGE_START + 10)
        assert harness.fake.mode == "autonomous", harness.fake.mode
        before = len(harness.fake.commands)
        harness.my_predbat.inverter_needs_reset = True
        harness.my_predbat.reset_inverter()
        assert not harness.teslemetry.schedule["charge"]["enable"], "the reset did not disable the charge window"
        harness.fetch_and_execute(CHARGE_START + 10)
        assert harness.teslemetry.schedule["charge"]["enable"], "execute did not put the charge window back"
        harness.step(CHARGE_START + 15)
    sent = [(command.endpoint, command.body) for command in harness.fake.commands[before:] if command.endpoint == "operation"]
    assert sent == [], "the reset sent {}".format(sent)
    assert harness.fake.mode == "autonomous"


def test_sim_hold_for_car_after_a_charge():
    """When the charge ends the battery gives the car little, and the reserve never climbs, wherever Tesla's refresh falls.

    The raised reserve is an estimate, so it can land just above the real SoC and be topped up to from the grid: once,
    by a fraction of a percent (0.15 kWh is 1.1%).

    With a refresh every 5 minutes each Predbat cycle has a new reading. The slower ones leave the first cycle after the
    hold on a reading from before it (every 12 minutes at offset 5: read at 02:29, next at 02:41), which must not undo
    the raise. A reading more than HOLD_LIFT_MAX_PERCENT behind is not raised at all: at this charge rate, one 9-10 minutes old.
    """
    problems = []
    for period, offset in [(5, offset) for offset in range(5)] + [(10, offset) for offset in range(10)] + [(12, 5)]:
        harness = car_harness(CHARGE_END, percent_refresh_offset=offset, percent_refresh_minutes=period)
        with harness.patched():
            for minute in range(CHARGE_START + 5, RUN_END + 1, 5):
                harness.step(minute)
        assert any("Hold for car" in status for _, status in harness.statuses), harness.statuses
        # The cycle at the end of the charge starts the hold
        hold = harness.result(CHARGE_END + 1, RUN_END + 1)
        start_soc = [row.soc_percent for row in harness.fake.trace if row.sim_time <= harness.sim_time(CHARGE_END)][-1]
        lost = start_soc - hold.soc_min
        reserves = [reserve for _, reserve in harness.result(CHARGE_END, RUN_END + 1).reserve_writes]
        summary = "refresh every {} minutes at offset {}: SoC {:.1f}% when the hold began, lowest {:.1f}%, grid charge {:.2f} kWh, reserves {}".format(period, offset, start_soc, hold.soc_min, hold.grid_charge_kwh, reserves)
        print("Car hold after a charge, {}".format(summary))
        if lost > 1.0:
            problems.append("the car took {:.1f}% - {}".format(lost, summary))
        if hold.grid_charge_kwh > 0.15:
            problems.append("the grid filled the battery - {}".format(summary))
        if not reserves or max(reserves) > start_soc + 1.0:
            problems.append("the reserve climbed - {}".format(summary))
    assert not problems, "\n".join(problems)


def run_teslemetry_car_hold_tests(my_predbat=None):
    """Run every test, reporting each failure; returns True on failure, as the registry expects."""
    print("**** Running Teslemetry car hold tests ****")
    failed = False
    for test in (
        test_disable_then_enable_sends_no_self_consumption,
        test_disable_alone_reaches_the_device,
        test_reset_reserve_then_hold_sends_only_the_hold,
        test_run_does_not_assert_between_commits,
        test_commit_from_another_thread_is_asserted_on_the_component_loop,
        test_mode_is_read_back_after_a_change,
        test_hold_after_a_charge_allows_for_the_stale_reading,
        test_hold_reserve_does_not_climb,
        test_hold_is_only_raised_when_a_charge_explains_it,
        test_raised_hold_expires,
        test_soc_with_charge_leans_low,
        test_estimate_stops_at_the_reserve,
        test_sim_restart_mid_charge_sends_no_mode_change,
        test_sim_hold_for_car_after_a_charge,
    ):
        try:
            test()
        except (AssertionError, AttributeError) as error:
            # AttributeError too: against a component without the settle wait the simulated runs cannot start
            print("ERROR: {} failed: {}: {}".format(test.__name__, type(error).__name__, error))
            failed = True
    return failed
