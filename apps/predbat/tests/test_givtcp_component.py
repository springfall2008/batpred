# fmt: off
# pylint: disable=line-too-long
"""
Unit tests for the GivTCP component (givtcp.py) - publishes GivEnergy REST
inverter status/controls as HA entities and points Inverter's standard
apps.yaml entity keys at them via automatic_config().
"""

import copy
import json
import tempfile
from datetime import datetime, timedelta, timezone

from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

from tests.test_infra import run_async
from tests.discovery_contract import assert_definition_complete, assert_record_agrees, assert_record_binds_nothing_extra, validated_inverters
from mock_base import CoordinatorHarness, MockBase
from const import EXPORT_LIMIT_DEFAULT_W
from storage import StorageLocalFiles
from givtcp import GivTCPComponent, GIVTCP_CAPABILITIES, GIVTCP_INVERTER_TIME_FORMAT, GIVTCP_POLL_SECONDS, GIVTCP_REDISCOVER_SECONDS, DISCHARGE_TARGET_UNSUPPORTED_MODELS, GIVTCP_CONTROLS, GIVTCP_EMS_DEFAULT_RATE_W, GIVTCP_EMS_HELD_RATES, GIVTCP_SENSORS, GIVTCP_FRIENDLY_NAMES, GIVTCP_AUTO_CONFIG_USER_WINS_KEYS, apply_givtcp_legacy_bindings, givtcp_user_wins_keys


def _rest_data_blob(
    charge_rate=1000,
    discharge_rate=2000,
    target_soc=80,
    reserve=10,
    soc_kwh=5.0,
    soc_percent=50,
    charge_start="00:30:00",
    charge_end="04:30:00",
    discharge_start="16:00:00",
    discharge_end="19:00:00",
    mode="Eco",
    pause_mode="Disabled",
    pause_start="00:00:00",
    pause_end="00:00:00",
    charge_target_enable="enable",
    version="2.4.0",
):
    """A realistic-shaped GivTCP /readData response, sized to what publish_data() reads.

    Stats.GivTCP_Version is part of the blob because GivTCPRest decodes rest_v3 from it - a test
    wanting v3 behaviour passes version="3.0.4" rather than stamping a flag the real code no
    longer has.
    """
    return {
        "Stats": {"GivTCP_Version": version},
        "Control": {
            "Battery_Charge_Rate": charge_rate,
            "Battery_Discharge_Rate": discharge_rate,
            "Target_SOC": target_soc,
            "Battery_Power_Reserve": reserve,
            "Enable_Charge_Schedule": "enable",
            "Enable_Discharge_Schedule": "disable",
            "Discharge_Target_SOC_1": 20,
            "Mode": mode,
            "Battery_pause_mode": pause_mode,
            "Enable_Charge_Target": charge_target_enable,
        },
        "Power": {"Power": {"SOC_kWh": soc_kwh, "SOC": soc_percent, "Battery_Power": 100.0, "PV_Power": 200.0, "Grid_Power": -50.0, "Load_Power": 250.0, "Battery_Voltage": 51.2}},
        "Timeslots": {
            "Charge_start_time_slot_1": charge_start,
            "Charge_end_time_slot_1": charge_end,
            "Discharge_start_time_slot_1": discharge_start,
            "Discharge_end_time_slot_1": discharge_end,
            "Battery_pause_start_time_slot": pause_start,
            "Battery_pause_end_time_slot": pause_end,
        },
    }


def _make_component(rest_urls="http://givtcp:6345", automatic=True, coordinator=False):
    """
    A GivTCPComponent whose REST clients count their retry waits rather than taking them.

    GivTCPRest paces its retry ladders with its own sleep(), an asyncio sleep:
    2s between each of the five write-verification attempts, and 20s then 40s between read
    attempts. Those are the right delays against a real inverter that may still be booting, but
    in a test they are dead wall-clock - a single write that never verifies costs the whole
    5 x 2s ladder, which was most of this module's runtime.

    Recorded into inverter.slept rather than discarded, so a test that does want to assert on the
    pacing still can. This mirrors test_givtcp_rest.py's own _client helper.
    """
    base = MockBase()
    # coordinator: a real discovery Coordinator (CoordinatorHarness), so automatic_config() configures args as it does in Predbat
    harness = CoordinatorHarness(base) if coordinator else None
    component = GivTCPComponent(base, rest_urls=rest_urls, automatic=automatic)
    if harness is not None:
        component.component_name = "givtcp"
        harness.register("givtcp", component)
    for rest in component.rest:
        rest.inverter.slept = []
        rest.sleep = AsyncMock(side_effect=rest.inverter.slept.append)
    return base, component


def _run_legacy(component):
    """Write the previous automatic configuration into args as automatic_config() used to, through set_arg_auto with its overwrite rule.

    automatic_config() now opts in to the discovery coordinator and writes nothing itself; these tests check the old
    plan's decisions, which live on in _legacy_bindings() for check_automatic_config() to compare against.
    """
    for key, value in component._legacy_bindings().items():
        component.set_arg_auto(key, value, overwrite=key not in givtcp_user_wins_keys(getattr(component.base, "args_from_apps_yaml", None)))


def _capture_legacy(component):
    """The previous automatic configuration, {setting: value}, as capture_automatic_config() captured it from automatic_config()."""
    return dict(component._legacy_bindings())


def _set_v3(rest, is_v3=True):
    """Put a GivTCP version into the snapshot, which is where GivTCPRest now decodes rest_v3 from.

    Call this after rest_data is assigned - the version is part of the status blob rather than a
    flag stamped on beside it, so a later assignment of rest_data replaces it.
    """
    if rest.inverter.rest_data is None:
        rest.inverter.rest_data = {}
    rest.inverter.rest_data["Stats"] = {"GivTCP_Version": "3.0.4" if is_v3 else "2.4.0"}


def _mark_discovered(component, indices=None):
    """
    Stand in for run()'s discovery pass.

    automatic_config() is driven by which endpoints actually answered, not by how many URLs are
    configured, so a test calling it directly has to establish that precondition itself.
    """
    component.discovered = list(range(len(component.rest))) if indices is None else list(indices)
    component.discovery_done = True
    return component


def test_initialize_scalar(my_predbat=None):
    """A single URL (not a list) creates exactly one GivTCPRest instance."""
    base, component = _make_component(rest_urls="http://givtcp:6345")
    assert len(component.rest) == 1, f"Expected 1 rest client, got {len(component.rest)}"
    assert component.rest[0].inverter.rest_api == "http://givtcp:6345"
    assert component.rest[0].inverter.id == 0
    print("PASS: scalar rest_urls creates one GivTCPRest instance")
    return 0


def test_initialize_list(my_predbat=None):
    """A list of URLs creates one GivTCPRest per entry, indexed in order."""
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    assert len(component.rest) == 2, f"Expected 2 rest clients, got {len(component.rest)}"
    assert component.rest[0].inverter.rest_api == "http://givtcp0:6345"
    assert component.rest[1].inverter.rest_api == "http://givtcp1:6345"
    assert component.rest[0].inverter.id == 0 and component.rest[1].inverter.id == 1
    print("PASS: list rest_urls creates one GivTCPRest per URL, in order")
    return 0


def test_publish_data_no_status_yet(my_predbat=None):
    """No entities are published for an inverter that hasn't returned a status snapshot yet."""
    base, component = _make_component()
    run_async(component.publish_data())
    assert len(base.entities) == 0, f"Expected no entities published, got {list(base.entities)}"
    print("PASS: publish_data publishes nothing before the first successful read")
    return 0


def test_publish_data_controls(my_predbat=None):
    """publish_data() turns a GivTCP snapshot into the expected control entities/states."""
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob()
    # v3: the discharge target control below is version gated, v2 has no /setDischargeTarget
    _set_v3(component.rest[0], True)
    run_async(component.publish_data())

    checks = {
        "number.predbat_givtcp_0_charge_rate": 1000,
        "number.predbat_givtcp_0_discharge_rate": 2000,
        "number.predbat_givtcp_0_charge_limit": 80.0,
        "number.predbat_givtcp_0_reserve": 10,
        "number.predbat_givtcp_0_discharge_target_soc": 20,
        "switch.predbat_givtcp_0_scheduled_charge_enable": "on",
        "switch.predbat_givtcp_0_scheduled_discharge_enable": "off",
        "select.predbat_givtcp_0_charge_start_time": "00:30:00",
        "select.predbat_givtcp_0_charge_end_time": "04:30:00",
        "select.predbat_givtcp_0_discharge_start_time": "16:00:00",
        "select.predbat_givtcp_0_discharge_end_time": "19:00:00",
    }
    for entity_id, expected in checks.items():
        assert entity_id in base.entities, f"Missing entity {entity_id}"
        got = base.entities[entity_id]["state"]
        assert got == expected, f"{entity_id}: expected {expected}, got {got}"
    print("PASS: publish_data publishes the expected control entities and states")
    return 0


def test_publish_data_sensors(my_predbat=None):
    """publish_data() publishes the read-only status sensors with the normalised values."""
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob(soc_kwh=5.0, soc_percent=50)
    _set_v3(component.rest[0], True)  # battery_voltage only trusts GivTCP's own field on v3+ (normally set by run()'s version detection)
    run_async(component.publish_data())

    checks = {
        "sensor.predbat_givtcp_0_soc_kw": 5.0,
        "sensor.predbat_givtcp_0_soc_percent": 50,
        "sensor.predbat_givtcp_0_battery_power": 100.0,
        "sensor.predbat_givtcp_0_pv_power": 200.0,
        "sensor.predbat_givtcp_0_grid_power": -50.0,
        "sensor.predbat_givtcp_0_load_power": 250.0,
        "sensor.predbat_givtcp_0_battery_voltage": 51.2,
    }
    for entity_id, expected in checks.items():
        assert entity_id in base.entities, f"Missing entity {entity_id}"
        got = base.entities[entity_id]["state"]
        assert got == expected, f"{entity_id}: expected {expected}, got {got}"
    print("PASS: publish_data publishes the expected sensor entities and values")
    return 0


def test_automatic_config_single_inverter(my_predbat=None):
    """automatic_config() points every standard apps.yaml key at this component's own entities."""
    base, component = _make_component(rest_urls="http://givtcp:6345")
    _mark_discovered(component)
    # publish first: the schedule switches are only claimed where GivTCP actually reported them
    component.rest[0].inverter.rest_data = _rest_data_blob()
    run_async(component.publish_data())
    _run_legacy(component)

    assert base.args["num_inverters"] == 1, f"Expected num_inverters 1, got {base.args['num_inverters']}"
    assert base.args["inverter_type"] == ["GE"], f"Expected inverter_type ['GE'], got {base.args['inverter_type']}"
    assert base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate"]
    assert base.args["charge_start_time"] == ["select.predbat_givtcp_0_charge_start_time"]
    assert base.args["scheduled_discharge_enable"] == ["switch.predbat_givtcp_0_scheduled_discharge_enable"]
    assert base.args["battery_power"] == ["sensor.predbat_givtcp_0_battery_power"]
    print("PASS: automatic_config points standard keys at this component's entities")
    return 0


def test_automatic_config_two_inverters(my_predbat=None):
    """automatic_config() produces one indexed entity per inverter, in order, for multi-inverter setups."""
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    _mark_discovered(component)
    _run_legacy(component)

    assert base.args["num_inverters"] == 2, f"Expected num_inverters 2, got {base.args['num_inverters']}"
    assert base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate", "number.predbat_givtcp_1_charge_rate"]
    assert base.args["inverter_type"] == ["GE", "GE"]
    print("PASS: automatic_config indexes entities per inverter for multi-inverter setups")
    return 0


def test_parse_entity(my_predbat=None):
    """_parse_entity extracts the inverter index and control name from a published entity_id."""
    base, component = _make_component()
    n, control = component._parse_entity("number.predbat_givtcp_0_charge_rate")
    assert n == 0 and control == "charge_rate", f"Got n={n} control={control}"
    n, control = component._parse_entity("select.predbat_givtcp_2_discharge_end_time")
    assert n == 2 and control == "discharge_end_time", f"Got n={n} control={control}"
    n, control = component._parse_entity("switch.something_unrelated")
    assert n is None and control is None, f"Expected (None, None) for a non-matching entity, got ({n}, {control})"
    print("PASS: _parse_entity correctly extracts inverter index and control name")
    return 0


def test_number_event_charge_rate(my_predbat=None):
    """A number_event on charge_rate reaches GivTCPRest.set_charge_rate inline, before returning."""
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob()
    component.rest[0].set_charge_rate = AsyncMock(return_value=True)

    run_async(component.number_event("number.predbat_givtcp_0_charge_rate", 1500))

    component.rest[0].set_charge_rate.assert_called_once_with(1500)
    print("PASS: number_event on charge_rate dispatches to GivTCPRest.set_charge_rate")
    return 0


def test_client_calls_run_on_the_event_loop(my_predbat=None):
    """
    The component awaits its REST clients on its own event loop, on one session it owns.

    The clients used to block (an HTTP call plus time.sleep), so every read and write was parked on
    an executor thread, each of which then ran an event loop of its own for the one request. Now
    they are coroutines, and the session they share belongs to the loop run() ticks on. A write
    event is awaited from whatever loop pressed it, so it is handed over to the component's loop
    (ComponentBase.on_component_loop) - which also keeps a write's read-back and a poll from
    replacing rest_data under each other from two threads.
    """
    import asyncio
    import threading
    import time

    base, component = _make_component(rest_urls=["http://givtcp:6345", "http://givtcp2:6345"])

    # One session, made through the component's factory, shared by every client and reused
    made = []

    class _Session:
        """Stands in for an aiohttp session: open until closed."""

        def __init__(self):
            self.closed = False

        async def close(self):
            """Mark the session closed."""
            self.closed = True

    def factory(**kwargs):
        """Stands in for the host's session factory."""
        made.append(_Session())
        return made[-1]

    base.http_session_factory = factory

    async def sessions(on_component_loop=True):
        """Ask each client for its session twice, on one loop that is or is not the component's."""
        component.component_loop = asyncio.get_running_loop() if on_component_loop else None
        return [rest.http_session() for rest in component.rest] + [rest.http_session() for rest in component.rest]

    async def sessions_as_is():
        """Ask each client for its session without changing which loop is the component's."""
        return [rest.http_session() for rest in component.rest]

    # Off the component's loop (not started, or stopped) there is no shared session: an aiohttp
    # session belongs to the loop it was made on, and one made on a caller's passing loop could
    # never be closed. The client then has the helper make a session for the one request.
    assert asyncio.run(sessions(on_component_loop=False)) == [None] * 4 and not made, f"No shared session may be made off the component's loop, made {len(made)}"
    other = asyncio.new_event_loop()
    try:
        component.component_loop = other
        assert asyncio.run(sessions_as_is()) == [None, None] and not made, "A caller on another loop must not get or make the shared session"
    finally:
        other.close()

    got = run_async(sessions())
    assert len(made) == 1 and all(session is made[0] for session in got), f"Every client must share one session from the component's factory, made {len(made)}"

    # A closed session is replaced rather than reused, and final() closes the open one
    made[0].closed = True
    assert run_async(sessions())[0] is made[1], "A closed session must be replaced"
    run_async(component.final())
    assert made[1].closed and component.session is None, "final() must close the component's session"
    assert len(made) == 2, f"Only the component's loop may make sessions, made {len(made)}"
    component.component_loop = None

    threads = []

    async def read_data(api="readData", retry=True):
        """Note which thread the poll ran on."""
        threads.append(threading.get_ident())
        return _rest_data_blob()

    async def set_charge_rate(rate):
        """Note which thread the write ran on."""
        threads.append(threading.get_ident())
        return True

    component.rest[0].read_data = read_data
    component.rest[1].read_data = read_data
    component.rest[0].set_charge_rate = set_charge_rate
    run_async(component.run(seconds=0, first=True))
    run_async(component.number_event("number.predbat_givtcp_0_charge_rate", 1500))

    assert len(threads) == 3, f"Expected two polls and one write, got {len(threads)}"
    assert set(threads) == {threading.get_ident()}, "Client calls must run on the event loop's own thread, not an executor"

    # With the component running on a loop of its own, a write pressed from another loop runs there
    loop = asyncio.new_event_loop()
    worker = threading.Thread(target=loop.run_forever, daemon=True)
    worker.start()
    while not loop.is_running():
        time.sleep(0.01)
    try:
        component.component_loop = loop
        threads.clear()
        published = []
        publish_data = component.publish_data

        async def publish_and_note():
            """Publish as usual, noting the thread."""
            published.append(threading.get_ident())
            await publish_data()

        component.publish_data = publish_and_note
        asyncio.run(component.number_event("number.predbat_givtcp_0_charge_rate", 1600))
        assert threads == [worker.ident], f"A write from another loop must run on the component's loop thread, ran on {threads}"
        assert published == [worker.ident], "The republish after a write must run on the component's loop too"
        assert base.entities["number.predbat_givtcp_0_charge_rate"]["state"] is not None, "The entity must be republished before the event returns"
    finally:
        loop.call_soon_threadsafe(loop.stop)
        worker.join(5)
        loop.close()
    print("PASS: client calls are awaited on the component's event loop with its one session")
    return 0


def test_write_event_is_applied_inline_not_deferred(my_predbat=None):
    """
    Write events must be applied before the handler returns, never deferred to the next run().

    Inverter.write_and_poll_value/option() polls the entity back within seconds to decide whether
    the write landed, and only publish_data() updates that entity - so a write deferred to run()'s
    60s cadence would be judged failed long before it was attempted. Regression guard for that.
    """
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob(charge_rate=1000)
    component.rest[0].set_charge_rate = AsyncMock(return_value=True)

    run_async(component.number_event("number.predbat_givtcp_0_charge_rate", 1500))

    assert component.rest[0].set_charge_rate.called, "Write was not applied inline - it must not wait for run()"
    entity = "number.predbat_givtcp_0_charge_rate"
    assert entity in base.entities, "Expected the entity to be republished inline after the write"
    print("PASS: write events are applied inline and republished immediately")
    return 0


def test_switch_event_scheduled_charge_enable(my_predbat=None):
    """A switch turn_on/turn_off maps to enable_charge_schedule(True/False)."""
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob()
    component.rest[0].enable_charge_schedule = AsyncMock(return_value=True)

    run_async(component.switch_event("switch.predbat_givtcp_0_scheduled_charge_enable", "turn_on"))
    component.rest[0].enable_charge_schedule.assert_called_once_with(True)

    component.rest[0].enable_charge_schedule.reset_mock()
    run_async(component.switch_event("switch.predbat_givtcp_0_scheduled_charge_enable", "turn_off"))
    component.rest[0].enable_charge_schedule.assert_called_once_with(False)
    print("PASS: switch_event maps turn_on/turn_off to enable_charge_schedule(True/False)")
    return 0


def test_switch_event_toggle_ignored(my_predbat=None):
    """A 'toggle' service (no on/off semantics for GivTCP) is dropped rather than written."""
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob()
    component.rest[0].enable_charge_schedule = AsyncMock(return_value=True)
    run_async(component.switch_event("switch.predbat_givtcp_0_scheduled_charge_enable", "toggle"))
    assert not component.rest[0].enable_charge_schedule.called, "Expected toggle to be ignored, not written"
    print("PASS: an unsupported switch service is dropped rather than written")
    return 0


def test_select_event_charge_start_time_preserves_end(my_predbat=None):
    """Changing charge_start_time writes the new start alongside the existing end time, not a default."""
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob(charge_start="00:30:00", charge_end="04:30:00")
    component.rest[0].set_charge_slot1 = AsyncMock(return_value=True)

    run_async(component.select_event("select.predbat_givtcp_0_charge_start_time", "01:00:00"))

    component.rest[0].set_charge_slot1.assert_called_once_with("01:00:00", "04:30:00")
    print("PASS: select_event on charge_start_time preserves the existing end time")
    return 0


def test_select_event_discharge_end_time_preserves_start(my_predbat=None):
    """Changing discharge_end_time writes the existing start alongside the new end time."""
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob(discharge_start="16:00:00", discharge_end="19:00:00")
    component.rest[0].set_discharge_slot1 = AsyncMock(return_value=True)

    run_async(component.select_event("select.predbat_givtcp_0_discharge_end_time", "20:00:00"))

    component.rest[0].set_discharge_slot1.assert_called_once_with("16:00:00", "20:00:00")
    print("PASS: select_event on discharge_end_time preserves the existing start time")
    return 0


def test_publish_data_mode_entities(my_predbat=None):
    """inverter_mode publishes on any version; the pause entities are v3 only."""
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob(mode="Timed Export", pause_mode="PauseCharge", pause_start="01:00:00", pause_end="02:00:00")

    # v2: no /setBatteryPauseMode endpoint, so publishing a pause entity would offer a control that
    # can never be written - Inverter.adjust_pause_mode's REST path was gated on v3 for the same reason
    _set_v3(component.rest[0], False)
    run_async(component.publish_data())
    assert base.entities["select.predbat_givtcp_0_inverter_mode"]["state"] == "Timed Export", f"Expected inverter_mode published, got {base.entities['select.predbat_givtcp_0_inverter_mode']['state']}"
    assert "select.predbat_givtcp_0_pause_mode" not in base.entities, "pause_mode must not be published for GivTCP v2"

    _set_v3(component.rest[0], True)
    run_async(component.publish_data())
    assert base.entities["select.predbat_givtcp_0_pause_mode"]["state"] == "PauseCharge", f"Expected pause_mode published, got {base.entities['select.predbat_givtcp_0_pause_mode']['state']}"
    assert base.entities["select.predbat_givtcp_0_pause_start_time"]["state"] == "01:00:00"
    assert base.entities["select.predbat_givtcp_0_pause_end_time"]["state"] == "02:00:00"

    print("PASS: inverter_mode publishes always, pause entities only on v3")
    return 0


def test_select_event_plain_selects_pass_the_value_through(my_predbat=None):
    """
    A select that is not a time slot passes its chosen option straight to the write method.

    Regression: _handle_write only had branches for the slot selects, switches and numbers, so a
    plain select silently did nothing - the write was dropped and the entity then republished with
    the unchanged value, which reads as a successful no-op.
    """
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob()
    component.rest[0].set_battery_mode = AsyncMock(return_value=True)
    component.rest[0].set_battery_pause_mode = AsyncMock(return_value=True)

    run_async(component.select_event("select.predbat_givtcp_0_inverter_mode", "Timed Export"))
    component.rest[0].set_battery_mode.assert_called_once_with("Timed Export")

    run_async(component.select_event("select.predbat_givtcp_0_pause_mode", "PauseBoth"))
    component.rest[0].set_battery_pause_mode.assert_called_once_with("PauseBoth")

    print("PASS: plain selects pass their option through to the write method")
    return 0


def test_select_event_pause_start_time_preserves_end(my_predbat=None):
    """Changing pause_start_time writes the new start alongside the existing end, like the charge slot."""
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob(pause_start="00:00:00", pause_end="23:59:00")
    component.rest[0].set_pause_slot = AsyncMock(return_value=True)

    run_async(component.select_event("select.predbat_givtcp_0_pause_start_time", "01:00:00"))

    component.rest[0].set_pause_slot.assert_called_once_with("01:00:00", "23:59:00")
    print("PASS: select_event on pause_start_time preserves the existing end time")
    return 0


def test_automatic_config_pause_keys_need_v3_everywhere(my_predbat=None):
    """Pause keys are only claimed when every inverter is v3, mirroring the power_ignore rule."""
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    _mark_discovered(component)
    for rest in component.rest:
        rest.inverter.rest_data = _rest_data_blob()

    # A mixed fleet must leave the pause keys alone rather than pointing the v2 inverter at an
    # entity its GivTCP can never accept a write for
    _set_v3(component.rest[0], True)
    _set_v3(component.rest[1], False)
    _run_legacy(component)
    assert "pause_mode" not in base.args, f"Expected pause_mode left unconfigured on a mixed fleet, got {base.args.get('pause_mode')}"
    # inverter_mode is not version gated, so it is still claimed
    assert "inverter_mode" in base.args, "Expected inverter_mode to be auto-configured regardless of version"

    _set_v3(component.rest[1], True)
    _run_legacy(component)
    assert base.args.get("pause_mode") == ["select.predbat_givtcp_0_pause_mode", "select.predbat_givtcp_1_pause_mode"], f"Expected pause_mode configured for both, got {base.args.get('pause_mode')}"

    print("PASS: pause keys are auto-configured only when every inverter is v3")
    return 0


def test_discharge_target_not_published_for_unsupported_models(my_predbat=None):
    """
    Regression test for issue #4517, moved here with the model check itself.

    Some GivTCP inverter models have no working Discharge_Target_SOC_1 register - GivTCP reports a
    write as successful, but it never persists between cycles, so the caller sees a permanent
    mismatch and rewrites indefinitely. "Ac" (AC Coupled) was confirmed first; "Hybrid_gen1" was
    added after a reporter confirmed live, post-fix, that two of his Gen1 inverters still repeated
    the write every cycle while a third, genuinely AC Coupled, correctly stopped.

    Not publishing the entity is now what stops it: Inverter.adjust_force_export leaves a target it
    cannot read alone, so an absent entity means no write is ever attempted.
    """
    entity_id = "number.predbat_givtcp_0_discharge_target_soc"

    for model in DISCHARGE_TARGET_UNSUPPORTED_MODELS:
        base, component = _make_component()
        component.rest[0].inverter.rest_data = _rest_data_blob()
        component.rest[0].inverter.rest_data["raw"] = {"invertor": {"model": model, "discharge_target_soc_1": "4"}}
        # the model check is a v3-only concern now: v2 publishes no discharge target at all
        _set_v3(component.rest[0], True)
        run_async(component.publish_data())
        assert entity_id not in base.entities, f"model={model!r} must not publish a discharge target entity"

    # A model not on the list (including a later Hybrid generation, or none reported at all) must
    # still get the entity, so the write goes ahead exactly as before
    for model in ["Hybrid", "Hybrid_gen3", ""]:
        base, component = _make_component()
        component.rest[0].inverter.rest_data = _rest_data_blob()
        component.rest[0].inverter.rest_data["raw"] = {"invertor": {"model": model, "discharge_target_soc_1": "4"}}
        # the model check is a v3-only concern now: v2 publishes no discharge target at all
        _set_v3(component.rest[0], True)
        run_async(component.publish_data())
        assert entity_id in base.entities, f"model={model!r} should still publish a discharge target entity"

    print("PASS: discharge target entity is withheld only for the unsupported models")
    return 0


# rest_v3.json was captured from a Gen2 Hybrid, which has no working export target register
# (#5679). Tests that want the fully-featured v3 catalogue relabel it as a model that does.
SUPPORTED_DISCHARGE_TARGET_TYPE = "Gen3 Hybrid"


def _rest_from_fixture(filename, invertor_type=None):
    """A component whose single inverter holds a real captured GivTCP /readData response, optionally relabelled with another Invertor_Type."""
    base, component = _make_component()
    with open(filename, "r") as handle:
        rest_data = json.load(handle)
    if invertor_type is not None:
        for block in rest_data.values():
            if isinstance(block, dict) and "Invertor_Type" in block:
                block["Invertor_Type"] = invertor_type
    component.rest[0].inverter.rest_data = rest_data
    return base, component


def test_discovery_parsing_against_real_captures(my_predbat=None):
    """
    Battery/capacity discovery parsed from real captured GivTCP responses, v2 and v3.

    These assertions moved here with the parsing itself: Inverter.__init__ used to read the REST
    blob directly and this pinned what it produced, but the version normalisation now lives in
    GivTCPRest. v3 is the interesting case - it renames the Invertor_Details block to the inverter's
    own serial number, and reports nominal capacity in kWh where v2 reports raw register units.
    """
    failed = 0

    base, component = _rest_from_fixture("cases/rest_v2.json")
    rest = component.rest[0]
    checks_v2 = {
        "battery_capacity_kwh": (rest.battery_capacity_kwh(), 9.523200000000001),
        "nominal_capacity": (rest.nominal_capacity(), 9.5232),
        "battery_temperature": (rest.battery_temperature(), 15.3),
        "max_battery_rate": (rest.max_battery_rate(), 2600),
        "max_inverter_rate": (rest.max_inverter_rate(), 3600),
        "in_calibration": (rest.in_calibration(), False),
        # from the flat Battery_Details/<serial> block: 184.82 of a 186.0 Ah design
        "battery_soh": (rest.battery_soh(), 0.9937),
    }
    for name, (got, expected) in checks_v2.items():
        if got != expected:
            print(f"ERROR: v2 {name}: expected {expected}, got {got}")
            failed = 1
    if not rest.inverter_time():
        print("ERROR: v2 inverter_time should be reported")
        failed = 1

    base, component = _rest_from_fixture("cases/rest_v3.json")
    rest = component.rest[0]
    # v3 keeps the detail block under the serial number, so an empty Invertor_Details is expected
    checks_v3 = {
        "battery_capacity_kwh": (rest.battery_capacity_kwh(), 9.52),
        # nested under Battery_Stack_1, and 187.61 of a 186.0 Ah design clamps to full health
        "battery_soh": (rest.battery_soh(), 1.0),
        "battery_temperature": (rest.battery_temperature(), 25.0),
        "max_battery_rate": (rest.max_battery_rate(), 3600),
        "max_inverter_rate": (rest.max_inverter_rate(), 3600),
        "in_calibration": (rest.in_calibration(), False),
    }
    for name, (got, expected) in checks_v3.items():
        if got != expected:
            print(f"ERROR: v3 {name}: expected {expected}, got {got}")
            failed = 1
    if not rest.inverter_time():
        print("ERROR: v3 inverter_time should be reported")
        failed = 1

    if not failed:
        print("PASS: discovery parses correctly from both real GivTCP captures")
    return failed


def test_calibration_detected_per_version(my_predbat=None):
    """
    Calibration is reported differently by version and must be detected either way.

    A calibration cycle deliberately drives the battery outside its normal SoC range, so Predbat
    disables itself while one runs - missing it means planning against a battery that is not
    behaving normally. v3 exposes Control.Battery_Calibration directly; older GivTCP only has the
    raw soc_force_adjust register, where 1-6 means in progress.
    """
    failed = 0

    base, component = _make_component()
    rest = component.rest[0]

    for value, expected in [("Off", False), ("On", True), ("Calibrating", True)]:
        rest.inverter.rest_data = {"Control": {"Battery_Calibration": value}}
        _set_v3(rest, True)
        if rest.in_calibration() != expected:
            print(f"ERROR: v3 Battery_Calibration={value!r}: expected {expected}, got {rest.in_calibration()}")
            failed = 1

    for value, expected in [(0, False), (1, True), (6, True), (7, False), (None, False), ("bad", False)]:
        rest.inverter.rest_data = {"raw": {"invertor": {"soc_force_adjust": value}}}
        _set_v3(rest, False)
        if rest.in_calibration() != expected:
            print(f"ERROR: v2 soc_force_adjust={value!r}: expected {expected}, got {rest.in_calibration()}")
            failed = 1

    if not failed:
        print("PASS: calibration is detected on both GivTCP versions")
    return failed


def test_rate_entities_carry_the_real_max(my_predbat=None):
    """
    The rate entities must advertise the inverter's own maximum, not the generic ceiling.

    Inverter.__init__ derives battery_rate_max_raw for a GE inverter from the charge_rate entity's
    "max" attribute. Publishing GIVTCP_CONTROLS' generic 20000 would tell Predbat the battery can
    take 20kW - it only went unnoticed while REST discovery was still overriding it.
    """
    base, component = _rest_from_fixture("cases/rest_v2.json")
    run_async(component.publish_data())

    for entity_id in ("number.predbat_givtcp_0_charge_rate", "number.predbat_givtcp_0_discharge_rate"):
        got = base.entities[entity_id]["attributes"]["max"]
        assert got == 2600, f"{entity_id}: expected max 2600 from Invertor_Max_Bat_Rate, got {got}"

    print("PASS: rate entities advertise the inverter's real maximum rate")
    return 0


def test_arbitrary_minute_time_is_a_valid_option(my_predbat=None):
    """
    The published select options must cover every minute, not a coarser step.

    adjust_charge_window() writes whatever minute the plan lands on (shifted again by
    inverter_clock_skew_*), so a coarse option list would not contain the entity's own value.
    """
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob(charge_start="23:07:00")
    run_async(component.publish_data())

    entity = base.entities["select.predbat_givtcp_0_charge_start_time"]
    options = entity["attributes"]["options"]
    assert "23:07:00" in options, "An arbitrary minute value must be a valid option"
    assert len(options) == 24 * 60, f"Expected all 1440 minutes as options, got {len(options)}"
    print("PASS: every minute of the day is a valid time option")
    return 0


def test_unknown_entity_write_logged_not_crashed(my_predbat=None):
    """A write event for an entity that doesn't match any known control logs a warning, doesn't raise."""
    base, component = _make_component()
    run_async(component.number_event("number.predbat_givtcp_0_not_a_real_control", 5))
    print("PASS: an unrecognised control entity is handled gracefully")
    return 0


def test_unknown_inverter_index_write_logged_not_crashed(my_predbat=None):
    """A write event for an inverter index beyond the configured count is handled gracefully."""
    base, component = _make_component(rest_urls="http://givtcp:6345")
    run_async(component.number_event("number.predbat_givtcp_5_charge_rate", 5))
    print("PASS: a write event for an out-of-range inverter index is handled gracefully")
    return 0


def test_run_first_call_polls_and_configures(my_predbat=None):
    """The first run() call reads status, publishes it, and runs automatic_config() exactly once."""
    base, component = _make_component(coordinator=True)
    component.rest[0].read_data = AsyncMock(return_value=_rest_data_blob())

    run_async(component.run(seconds=0, first=True))

    component.rest[0].read_data.assert_called_once()
    assert "number.predbat_givtcp_0_charge_rate" in base.entities, "Expected first run to publish entities"
    assert base.args.get("num_inverters") == 1, "Expected first run to have called automatic_config"
    assert component.automatic_config_done is True

    # A second call to run() must not repeat automatic_config
    component.rest[0].read_data.reset_mock()
    run_async(component.run(seconds=1, first=False))
    assert base.args.get("num_inverters") == 1
    print("PASS: run() polls, publishes and auto-configures exactly once on first call")
    return 0


def test_run_detects_givtcp_version(my_predbat=None):
    """run() sets rest_v3 from the polled Stats.GivTCP_Version, matching Inverter.__init__'s own detection."""
    base, component = _make_component()
    data = _rest_data_blob()
    data["Stats"] = {"GivTCP_Version": "3.2.1"}
    component.rest[0].read_data = AsyncMock(return_value=data)

    run_async(component.run(seconds=0, first=True))
    assert component.rest[0].rest_v3 is True, "Expected rest_v3 True for a 3.x GivTCP_Version"

    data2 = _rest_data_blob()
    data2["Stats"] = {"GivTCP_Version": "2.9.0"}
    component.rest[0].read_data = AsyncMock(return_value=data2)
    run_async(component.run(seconds=GIVTCP_POLL_SECONDS, first=False))
    assert component.rest[0].rest_v3 is False, "Expected rest_v3 False for a 2.x GivTCP_Version"
    print("PASS: run() detects GivTCP's version from Stats.GivTCP_Version")
    return 0


def test_write_event_exception_does_not_propagate(my_predbat=None):
    """
    A failing REST write is logged, not raised into HA's shared event dispatch.

    These handlers are awaited from components.py's dispatch loop, which has no exception guard of
    its own - letting one escape would stop other components seeing the same event.
    """
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob()
    component.rest[0].set_charge_rate = AsyncMock(side_effect=Exception("boom"))

    run_async(component.number_event("number.predbat_givtcp_0_charge_rate", 1500))
    print("PASS: an exception during a write is contained, not propagated")
    return 0


def test_run_reports_failure_until_data_arrives(my_predbat=None):
    """
    run() must report failure while no REST endpoint has returned anything.

    Reporting success would mark the component healthy, skip ComponentBase's retry backoff, and -
    worst - let automatic_config() run once against entities that were never published, replacing
    the user's working apps.yaml entity config with unavailable ones.
    """
    base, component = _make_component(coordinator=True)
    component.rest[0].read_data = AsyncMock(return_value=None)

    result = run_async(component.run(seconds=0, first=True))
    assert result is False, "run() must report failure when nothing could be read"
    assert component.automatic_config_done is False, "automatic_config must not run without data"
    assert "num_inverters" not in base.args, "apps.yaml keys must be left alone until data is available"

    # Once GivTCP responds, the component recovers and configures itself
    component.rest[0].read_data = AsyncMock(return_value=_rest_data_blob())
    result = run_async(component.run(seconds=0, first=True))
    assert result is True, "run() should report success once data has been read"
    assert base.args.get("num_inverters") == 1, "Expected automatic_config to run once data arrived"
    print("PASS: run() reports failure until data arrives, then configures")
    return 0


def test_automatic_config_respects_power_ignore(my_predbat=None):
    """
    givtcp_rest_power_ignore leaves the power/voltage keys to the user's own apps.yaml config.

    It is the documented opt-out for setups whose GivTCP power readings are wrong (typically
    multi-inverter systems with their own combined sensors) - claiming those keys would override
    exactly the config it exists to protect.
    """
    base, component = _make_component()
    _mark_discovered(component)
    base.args["givtcp_rest_power_ignore"] = True
    _run_legacy(component)

    assert "pv_power" not in base.args, "pv_power must be left to the user when power_ignore is set"
    assert "battery_power" not in base.args, "battery_power must be left to the user when power_ignore is set"
    # Non-power keys are still claimed as usual
    assert base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate"]
    print("PASS: givtcp_rest_power_ignore leaves power entities to the user's config")
    return 0


def test_automatic_config_uses_soc_kw_not_percent(my_predbat=None):
    """
    SoC is bound via soc_kw, not soc_percent.

    Inverter.update_status() prefers soc_percent when both are set, but GivTCP reports SOC only as
    a whole percent (~0.1kWh steps on a 9.5kWh battery) while SOC_kWh carries 3 decimal places.
    """
    base, component = _make_component()
    _mark_discovered(component)
    _run_legacy(component)

    assert base.args["soc_kw"] == ["sensor.predbat_givtcp_0_soc_kw"], f"Expected soc_kw to be bound, got {base.args.get('soc_kw')}"
    assert "soc_percent" not in base.args, "soc_percent must not be bound - it would take precedence and lose precision"
    print("PASS: SoC is bound via the precise soc_kw sensor, not whole-percent soc_percent")
    return 0


def test_automatic_config_counts_discovered_inverters_not_configured_urls(my_predbat=None):
    """
    num_inverters comes from how many endpoints answered, not how many URLs are configured.

    The shipped apps.yaml pairs num_inverters: 1 with a two-entry givtcp_rest list, the same
    over-provisioning every other per-inverter key in that template uses. Counting the list would
    build Inverter(id=1) against a host that does not exist and plan against a phantom battery.
    """
    base, component = _make_component(coordinator=True, rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    component.rest[0].read_data = AsyncMock(return_value=_rest_data_blob())
    component.rest[1].read_data = AsyncMock(return_value=None)

    result = run_async(component.run(seconds=0, first=True))
    assert result is True, "run() should succeed when at least one endpoint answered"
    assert base.args["num_inverters"] == 1, f"Expected num_inverters 1 from one live endpoint, got {base.args.get('num_inverters')}"
    assert base.args["inverter_type"] == ["GE"], f"Expected one inverter_type entry, got {base.args.get('inverter_type')}"
    assert base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate"], f"Expected only the live endpoint's entity, got {base.args.get('charge_rate')}"
    print("PASS: num_inverters counts discovered inverters, not configured URLs")
    return 0


def test_automatic_config_keeps_the_live_endpoint_in_its_own_slot(my_predbat=None):
    """
    When an earlier endpoint is dead, the surviving one still drives its own Predbat inverter.

    A dead endpoint at startup cannot be told apart from a placeholder URL, and moving the live
    endpoint down into slot 0 leaves every per-inverter setting that is not auto-configured
    (inverter_limit_charge and the like) applying to the wrong inverter (#5209). Entity ids stay
    pinned to the REST endpoint index too, because _parse_entity feeds self.rest[n] on every write.
    """
    # The previous automatic configuration's numbering (#5209), which check_automatic_config() still compares against
    base, component = _make_component(rest_urls=["http://dead:6345", "http://givtcp1:6345"])
    component.rest[0].read_data = AsyncMock(return_value=None)
    component.rest[1].read_data = AsyncMock(return_value=_rest_data_blob())

    run_async(component.run(seconds=0, first=True))
    _run_legacy(component)
    assert base.args["num_inverters"] == 2, f"Expected num_inverters 2, got {base.args.get('num_inverters')}"
    assert base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate", "number.predbat_givtcp_1_charge_rate"], f"Expected each slot to carry its own endpoint's index, got {base.args.get('charge_rate')}"

    # and inverter 1's entity must route a write to the live client
    n, control = component._parse_entity(base.args["charge_rate"][1])
    assert component.rest[n] is component.rest[1], "Predbat inverter 1's entity must address the live REST client"
    print("PASS: a dead leading endpoint leaves the live one driving its own Predbat inverter")
    return 0


def test_automatic_config_skipped_when_nothing_was_discovered(my_predbat=None):
    """automatic_config() must claim nothing at all when no endpoint answered."""
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    _run_legacy(component)

    assert "num_inverters" not in base.args, f"Expected no config with nothing discovered, got num_inverters={base.args.get('num_inverters')}"
    assert "charge_rate" not in base.args, "Expected the user's own apps.yaml keys left untouched"
    print("PASS: automatic_config claims nothing when no inverter was discovered")
    return 0


def test_dead_endpoint_is_not_polled_after_discovery(my_predbat=None):
    """
    Once discovery has settled, an endpoint that never answered is left out of the normal poll.

    read_data() retries with 20s then 40s sleeps, so probing the template's placeholder URL on the
    60s poll cadence would spend longer failing than the interval it is running on. It is still
    re-probed on the much slower GIVTCP_REDISCOVER_SECONDS boundary, cheaply - see
    test_rediscovery_uses_a_cheap_single_probe.
    """
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://dead:6345"])
    component.rest[0].read_data = AsyncMock(return_value=_rest_data_blob())
    component.rest[1].read_data = AsyncMock(return_value=None)

    run_async(component.run(seconds=0, first=True))
    assert component.rest[1].read_data.call_count == 1, "the dead endpoint should be probed once during discovery"

    # a normal poll tick, deliberately not a re-probe boundary
    run_async(component.run(seconds=GIVTCP_POLL_SECONDS, first=False))
    assert component.rest[1].read_data.call_count == 1, f"the dead endpoint must not be polled on the normal cadence, got {component.rest[1].read_data.call_count} calls"
    assert component.rest[0].read_data.call_count == 2, f"the live endpoint must keep being polled, got {component.rest[0].read_data.call_count} calls"
    print("PASS: a dead endpoint is left out of the normal poll cadence after discovery")
    return 0


def test_pause_keys_gated_on_discovered_inverters_only(my_predbat=None):
    """
    The all-v3 pause gate considers discovered inverters only.

    An endpoint that never answered has rest_v3 False by default, so counting it would withhold
    pause control from a fleet whose live inverters are all v3.
    """
    # The previous automatic configuration's numbering (#5209), which check_automatic_config() still compares against
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://dead:6345"])
    live = _rest_data_blob()
    live["Stats"] = {"GivTCP_Version": "3.2.1"}
    component.rest[0].read_data = AsyncMock(return_value=live)
    component.rest[1].read_data = AsyncMock(return_value=None)

    run_async(component.run(seconds=0, first=True))
    _run_legacy(component)
    assert base.args.get("pause_mode") == ["select.predbat_givtcp_0_pause_mode"], f"Expected pause claimed for the live v3 inverter, got {base.args.get('pause_mode')}"
    print("PASS: the v3 pause gate ignores endpoints that were never discovered")
    return 0


def test_rediscovery_picks_up_an_inverter_that_was_down_at_startup(my_predbat=None):
    """
    An endpoint that was unreachable at startup is re-probed and adopted when it comes back.

    automatic_config() only ever ran once, so before this a GivTCP restart or a network blip
    during Predbat startup cost the user that inverter until they restarted Predbat.
    """
    # The previous automatic configuration's numbering (#5209), which check_automatic_config() still compares against
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    component.rest[0].read_data = AsyncMock(return_value=_rest_data_blob())
    component.rest[1].read_data = AsyncMock(return_value=None)

    run_async(component.run(seconds=0, first=True))
    _run_legacy(component)
    assert base.args["num_inverters"] == 1, f"Expected 1 inverter at startup, got {base.args.get('num_inverters')}"

    # the second inverter comes back, and the hourly re-probe finds it
    component.rest[1].read_data = AsyncMock(return_value=_rest_data_blob())
    run_async(component.run(seconds=GIVTCP_REDISCOVER_SECONDS, first=False))
    _run_legacy(component)

    assert component.discovered == [0, 1], f"Expected both endpoints discovered, got {component.discovered}"
    assert base.args["num_inverters"] == 2, f"Expected automatic_config re-run for 2 inverters, got {base.args.get('num_inverters')}"
    assert base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate", "number.predbat_givtcp_1_charge_rate"]
    # Discovery keys are gated on every inverter having published them, so the adopted inverter has
    # to be published before the re-run - otherwise the gate fails and the key is handed back
    assert base.args.get("battery_calibration") == ["sensor.predbat_givtcp_0_battery_calibration", "sensor.predbat_givtcp_1_battery_calibration"], f"Expected battery_calibration claimed for both, got {base.args.get('battery_calibration')}"
    print("PASS: an inverter that was down at startup is adopted on re-probe")
    return 0


def test_rediscovery_keeps_inverter_identity_by_endpoint(my_predbat=None):
    """
    Predbat inverter n is REST endpoint n, however late endpoint n answers.

    The order the endpoints answered in used to be Predbat's inverter numbering, so an endpoint
    down at startup shifted endpoint 1 into slot 0, and adopting endpoint 0 later appended it as
    inverter 1 - a permanent rotation. Every per-inverter setting that is not auto-configured
    (inverter_limit_charge and the like) then applied to the wrong physical inverter (#5209).
    """
    # The previous automatic configuration's numbering (#5209), which check_automatic_config() still compares against
    base, component = _make_component(rest_urls=["http://dead:6345", "http://givtcp1:6345"])
    component.rest[0].read_data = AsyncMock(return_value=None)
    component.rest[1].read_data = AsyncMock(return_value=_rest_data_blob())

    run_async(component.run(seconds=0, first=True))
    _run_legacy(component)
    assert component.discovered == [1], f"Expected only endpoint 1 discovered, got {component.discovered}"
    # Endpoint 1 stays in slot 1; slot 0 is endpoint 0's own, waiting for it to answer
    assert base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate", "number.predbat_givtcp_1_charge_rate"], f"Expected slot n to be endpoint n at startup, got {base.args.get('charge_rate')}"
    assert base.args["num_inverters"] == 2

    component.rest[0].read_data = AsyncMock(return_value=_rest_data_blob())
    run_async(component.run(seconds=GIVTCP_REDISCOVER_SECONDS, first=False))
    _run_legacy(component)

    assert sorted(component.discovered) == [0, 1], f"Expected both endpoints discovered, got {component.discovered}"
    assert base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate", "number.predbat_givtcp_1_charge_rate"], f"Expected slot n to stay endpoint n after re-probe, got {base.args.get('charge_rate')}"
    assert base.args["num_inverters"] == 2
    print("PASS: a late inverter takes its own slot, leaving running inverter identities untouched")
    return 0


def test_leading_endpoint_down_does_not_shift_the_fleet(my_predbat=None):
    """
    GH#5209: three GivTCP inverters, endpoint 0 down while Predbat starts.

    Positional slot filling put endpoints 1 and 2 into slots 0 and 1 and kept only slot 2 from
    apps.yaml, so Predbat inverter 1 wrote its 2600W limit to the AC3 on endpoint 2 while inverter
    2 wrote 3000W back to it every cycle. Slot n must be endpoint n: the down endpoint's slot keeps
    what apps.yaml configured for it, and a claimed key the user never configured still comes out
    one entry per inverter rather than short (the reporter's "battery_calibration expected 3").
    """
    # The previous automatic configuration's numbering (#5209), which check_automatic_config() still compares against
    failed = False
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345", "http://givtcp2:6345"])
    apps_yaml = {
        "num_inverters": 3,
        "charge_rate": ["number.inv0_charge_rate", "number.inv1_charge_rate", "number.inv2_charge_rate"],
    }
    base.args_from_apps_yaml = dict(apps_yaml)
    base.apps_yaml_override_warned = set()
    base.args.update(apps_yaml)
    component.rest[0].read_data = AsyncMock(return_value=None)
    component.rest[1].read_data = AsyncMock(return_value=_rest_data_blob())
    component.rest[2].read_data = AsyncMock(return_value=_rest_data_blob())

    run_async(component.run(seconds=0, first=True))
    _run_legacy(component)

    if base.args.get("num_inverters") != 3:
        print("ERROR: expected num_inverters 3, got {}".format(base.args.get("num_inverters")))
        failed = True
    if base.args.get("charge_rate") != ["number.inv0_charge_rate", "number.predbat_givtcp_1_charge_rate", "number.predbat_givtcp_2_charge_rate"]:
        print("ERROR: expected slot n to be endpoint n with slot 0 left as configured, got {}".format(base.args.get("charge_rate")))
        failed = True
    if base.args.get("battery_calibration") != ["sensor.predbat_givtcp_0_battery_calibration", "sensor.predbat_givtcp_1_battery_calibration", "sensor.predbat_givtcp_2_battery_calibration"]:
        print("ERROR: expected an unconfigured claimed key to cover all three slots by endpoint, got {}".format(base.args.get("battery_calibration")))
        failed = True
    if base.args.get("inverter_type") != ["GE", "GE", "GE"]:
        print("ERROR: expected inverter_type ['GE', 'GE', 'GE'], got {}".format(base.args.get("inverter_type")))
        failed = True

    # Endpoint 0 comes back and is adopted on the hourly re-probe - nothing rotates
    component.rest[0].read_data = AsyncMock(return_value=_rest_data_blob())
    run_async(component.run(seconds=GIVTCP_REDISCOVER_SECONDS, first=False))
    _run_legacy(component)

    if base.args.get("charge_rate") != ["number.predbat_givtcp_0_charge_rate", "number.predbat_givtcp_1_charge_rate", "number.predbat_givtcp_2_charge_rate"]:
        print("ERROR: expected slot n to be endpoint n after recovery, got {}".format(base.args.get("charge_rate")))
        failed = True

    if not failed:
        print("PASS: a leading endpoint that is down at startup leaves every other inverter in its own slot")
    return 1 if failed else 0


def test_gated_claim_is_handed_back_when_a_late_endpoint_lacks_the_capability(my_predbat=None):
    """
    A capability-gated key leaves the previous automatic configuration once a late endpoint lacks the capability.

    At startup only v3 endpoint 1 answered, so pause_mode and discharge_target_soc pass their all-v3 gates. When endpoint 0
    is adopted on re-probe and turns out to be v2, _legacy_bindings() no longer claims them; the always-claimed keys stay.
    (The old run handed the key back to apps.yaml itself; the coordinator now rebuilds every pass, so nothing is handed back.)
    """
    _, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    component.rest[0].read_data = AsyncMock(return_value=None)
    component.rest[1].read_data = AsyncMock(return_value=_rest_data_blob(version="3.0.4"))
    run_async(component.run(seconds=0, first=True))
    legacy = _capture_legacy(component)
    assert legacy.get("pause_mode") == ["select.predbat_givtcp_0_pause_mode", "select.predbat_givtcp_1_pause_mode"], legacy.get("pause_mode")

    component.rest[0].read_data = AsyncMock(return_value=_rest_data_blob(version="2.4.0"))
    run_async(component.run(seconds=GIVTCP_REDISCOVER_SECONDS, first=False))
    assert sorted(component.discovered) == [0, 1], component.discovered
    legacy = _capture_legacy(component)
    assert "pause_mode" not in legacy and "discharge_target_soc" not in legacy, sorted(legacy)
    assert legacy.get("charge_rate") == ["number.predbat_givtcp_0_charge_rate", "number.predbat_givtcp_1_charge_rate"], legacy.get("charge_rate")
    print("PASS: a gated key leaves the old plan when a late endpoint lacks the capability")
    return 0

def test_gap_and_tail_slots_are_logged_separately(my_predbat=None):
    """
    An endpoint below the last one that answered is named once as not configured until it answers; nothing is said about slots past it.

    Discovery numbers GivTCP's inverters as it finds them, so an unanswered endpoint no longer keeps a slot of its own (the
    previous automatic configuration bound it to its future entities, #5209).
    """
    base, component = _make_component(rest_urls=["http://dead:6345", "http://givtcp1:6345"])
    base.args["num_inverters"] = 3
    messages = []
    component.log = lambda message, quiet=True: messages.append(str(message))
    component.rest[0].read_data = AsyncMock(return_value=None)
    component.rest[1].read_data = AsyncMock(return_value=_rest_data_blob())

    run_async(component.run(seconds=0, first=True))
    run_async(component.automatic_config())

    gap = [m for m in messages if m.startswith("Warn: GivTCP: no inverter has answered yet")]
    assert gap == ["Warn: GivTCP: no inverter has answered yet at http://dead:6345 - it is not configured until it answers"], gap
    assert not [m for m in messages if "leaving inverter(s)" in m], messages
    print("PASS: an unanswered endpoint is named once")
    return 0

def test_rediscovery_never_drops_an_inverter_that_stops_answering(my_predbat=None):
    """
    Losing a discovered inverter is a health problem, not a reconfiguration.

    Shrinking num_inverters would rebuild Predbat's inverter list for a smaller fleet and leave a
    real battery uncontrolled at whatever settings it last had, then thrash when it returned.
    Leaving it in place makes Inverter.__init__ fail loudly instead.
    """
    # The previous automatic configuration's numbering (#5209), which check_automatic_config() still compares against
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    for rest in component.rest:
        rest.read_data = AsyncMock(return_value=_rest_data_blob())

    run_async(component.run(seconds=0, first=True))
    _run_legacy(component)
    assert component.discovered == [0, 1] and base.args["num_inverters"] == 2

    # inverter 1 goes offline and stays offline across a re-probe boundary
    component.rest[1].read_data = AsyncMock(return_value=None)
    run_async(component.run(seconds=GIVTCP_REDISCOVER_SECONDS, first=False))
    _run_legacy(component)

    assert component.discovered == [0, 1], f"A discovered inverter must never be dropped, got {component.discovered}"
    assert base.args["num_inverters"] == 2, f"num_inverters must not shrink, got {base.args.get('num_inverters')}"
    print("PASS: an inverter that stops answering is kept, not silently dropped")
    return 0


def test_rediscovery_uses_a_cheap_single_probe(my_predbat=None):
    """
    Re-probing must not use read_data()'s retry ladder.

    Startup discovery keeps the 20s/40s retries because GivTCP may still be booting, but an hourly
    re-probe of a placeholder URL that will never answer has to cost one GET, not ~100s of sleeps.
    """
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://dead:6345"])
    component.rest[0].read_data = AsyncMock(return_value=_rest_data_blob())
    component.rest[1].read_data = AsyncMock(return_value=None)

    run_async(component.run(seconds=0, first=True))
    assert component.rest[1].read_data.call_args == (("readData",), {}) or component.rest[1].read_data.call_args == ((), {}), f"Discovery should use the retrying read, got {component.rest[1].read_data.call_args}"

    component.rest[1].read_data.reset_mock()
    run_async(component.run(seconds=GIVTCP_REDISCOVER_SECONDS, first=False))
    assert component.rest[1].read_data.call_count == 1, f"Expected exactly one re-probe, got {component.rest[1].read_data.call_count}"
    assert component.rest[1].read_data.call_args == (("readData", False), {}), f"Re-probe must disable the retry ladder, got {component.rest[1].read_data.call_args}"
    print("PASS: re-probing uses a single cheap GET, not the retry ladder")
    return 0


def test_rediscovery_skipped_once_every_endpoint_is_discovered(my_predbat=None):
    """No re-probe work at all when every configured endpoint is already being managed."""
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    for rest in component.rest:
        rest.read_data = AsyncMock(return_value=_rest_data_blob())

    run_async(component.run(seconds=0, first=True))
    calls = [rest.read_data.call_count for rest in component.rest]

    run_async(component.run(seconds=GIVTCP_REDISCOVER_SECONDS, first=False))
    # exactly one extra poll each - the normal poll, with no additional re-probe on top
    assert [rest.read_data.call_count for rest in component.rest] == [c + 1 for c in calls], "Expected no extra re-probe when the fleet is complete"
    print("PASS: no re-probe once every configured endpoint is discovered")
    return 0


def _capture_logs(component):
    """
    Collect log lines so a test can assert on what the component reported.

    Patches the component's own bound log rather than base.log - ComponentBase copies base.log
    into self.log at construction, so replacing it on the base afterwards has no effect.
    """
    messages = []
    component.log = lambda message, quiet=True: messages.append(str(message))
    return messages


def test_failed_poll_withholds_the_success_timestamp_and_warns(my_predbat=None):
    """
    A failed poll must not refresh the success timestamp.

    read_data() leaves the previous snapshot in place on failure, so publish_data() keeps
    republishing frozen values with a fresh HA last_updated. Nothing about the entities themselves
    reveals that GivTCP died. Withholding the timestamp lets ComponentManager's 60 minute staleness
    check (components.py) put the component into error instead.
    """
    base, component = _make_component()
    component.rest[0].read_data = AsyncMock(return_value=_rest_data_blob())
    run_async(component.run(seconds=0, first=True))
    healthy_at = component.last_success_timestamp
    assert healthy_at is not None, "a successful poll should record a success timestamp"

    component.rest[0].read_data = AsyncMock(return_value=None)
    messages = _capture_logs(component)
    result = run_async(component.run(seconds=GIVTCP_POLL_SECONDS, first=False))

    assert result is True, "a failed poll should not restart the component - the health timeout handles it"
    assert component.last_success_timestamp == healthy_at, "the success timestamp must not advance on a failed poll"
    assert any("did not respond" in m for m in messages), f"Expected a warning naming the unresponsive inverter, got {messages}"
    print("PASS: a failed poll warns and withholds the success timestamp")
    return 0


def test_success_timestamp_resumes_once_the_poll_recovers(my_predbat=None):
    """Once GivTCP answers again the component reports healthy without needing a restart."""
    base, component = _make_component()
    component.rest[0].read_data = AsyncMock(return_value=_rest_data_blob())
    run_async(component.run(seconds=0, first=True))

    component.rest[0].read_data = AsyncMock(return_value=None)
    run_async(component.run(seconds=GIVTCP_POLL_SECONDS, first=False))
    stalled_at = component.last_success_timestamp

    component.rest[0].read_data = AsyncMock(return_value=_rest_data_blob())
    run_async(component.run(seconds=GIVTCP_POLL_SECONDS * 2, first=False))

    assert component.last_success_timestamp > stalled_at, "the success timestamp should advance again after recovery"
    print("PASS: the success timestamp resumes once polling recovers")
    return 0


def test_one_failing_inverter_withholds_success_for_the_whole_component(my_predbat=None):
    """
    A partly-dead fleet is still a degraded component.

    Predbat cannot control the battery behind the endpoint that stopped answering, and its entities
    are frozen, so reporting the component healthy would hide a real loss of control.
    """
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    for rest in component.rest:
        rest.read_data = AsyncMock(return_value=_rest_data_blob())
    run_async(component.run(seconds=0, first=True))
    healthy_at = component.last_success_timestamp

    component.rest[1].read_data = AsyncMock(return_value=None)
    run_async(component.run(seconds=GIVTCP_POLL_SECONDS, first=False))

    assert component.last_success_timestamp == healthy_at, "one failing inverter must withhold the whole component's success"
    print("PASS: one failing inverter withholds success for the whole component")
    return 0


def test_an_endpoint_never_discovered_does_not_withhold_success(my_predbat=None):
    """
    A URL that never had an inverter behind it is not a failure.

    The shipped apps.yaml over-provisions givtcp_rest, so a placeholder entry is the normal case -
    holding the component in error for it would make the default config permanently unhealthy.
    """
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://placeholder:6345"])
    component.rest[0].read_data = AsyncMock(return_value=_rest_data_blob())
    component.rest[1].read_data = AsyncMock(return_value=None)
    run_async(component.run(seconds=0, first=True))
    first_success = component.last_success_timestamp
    assert first_success is not None, "discovery of one live inverter should report success"

    run_async(component.run(seconds=GIVTCP_POLL_SECONDS, first=False))
    assert component.last_success_timestamp > first_success, "the never-discovered placeholder must not withhold success"
    print("PASS: an endpoint that never had an inverter does not hold the component in error")
    return 0


def test_charge_limit_enable_switch_is_published(my_predbat=None):
    """
    The Enable_Charge_Target register (reg 20) is published as a switch.

    GivTCP's setChargeTarget writes CHARGE_TARGET_SOC (reg 116) but never enables reg 20, and with
    reg 20 off - GivTCP's default - the inverter ignores the SOC limit and charges to 100%. That
    was the root cause of Hold Charge not holding on AIO inverters (#4141).
    """
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob(charge_target_enable="enable")
    run_async(component.publish_data())
    assert base.entities["switch.predbat_givtcp_0_charge_limit_enable"]["state"] == "on", f"Expected the enable switch on, got {base.entities.get('switch.predbat_givtcp_0_charge_limit_enable')}"

    component.rest[0].inverter.rest_data = _rest_data_blob(charge_target_enable="disable")
    run_async(component.publish_data())
    assert base.entities["switch.predbat_givtcp_0_charge_limit_enable"]["state"] == "off", "Expected the enable switch to follow the register"
    print("PASS: the charge target enable register is published as a switch")
    return 0


def test_charge_limit_enable_is_auto_configured(my_predbat=None):
    """
    automatic_config claims charge_limit_enable, which is what closes #4141 for REST users.

    Inverter.adjust_battery_target already writes charge_limit_enable straight after charge_limit
    when the key resolves - it was simply never populated for a GivTCP REST user, so the enable
    step main performed via rest_enableChargeTarget() was silently lost.
    """
    base, component = _make_component()
    _mark_discovered(component)
    component.rest[0].inverter.rest_data = _rest_data_blob()
    _run_legacy(component)

    assert base.args["charge_limit_enable"] == ["switch.predbat_givtcp_0_charge_limit_enable"], f"Expected charge_limit_enable claimed, got {base.args.get('charge_limit_enable')}"
    print("PASS: charge_limit_enable is auto-configured so Inverter enables the target")
    return 0


def test_charge_limit_enable_write_hits_the_enable_register(my_predbat=None):
    """A write to the enable switch calls enable_charge_target, not set_charge_target."""
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob()
    component.rest[0].enable_charge_target = AsyncMock(return_value=True)

    run_async(component.switch_event("switch.predbat_givtcp_0_charge_limit_enable", "turn_on"))
    component.rest[0].enable_charge_target.assert_called_once_with(True)

    component.rest[0].enable_charge_target.reset_mock()
    run_async(component.switch_event("switch.predbat_givtcp_0_charge_limit_enable", "turn_off"))
    component.rest[0].enable_charge_target.assert_called_once_with(False)
    print("PASS: the enable switch writes the charge target enable register")
    return 0


def test_charge_limit_enable_withheld_when_the_register_is_absent(my_predbat=None):
    """
    A GivTCP that does not report Enable_Charge_Target gets no switch and no claimed key.

    enable_charge_target() verifies the write by reading that field back, so publishing a control
    for a register GivTCP never reports would burn the full retry ladder and record_status on every
    charge limit change. Claiming only what is actually published also leaves the user's own
    apps.yaml charge_limit_enable in place as the fallback.
    """
    base, component = _make_component()
    _mark_discovered(component)
    blob = _rest_data_blob()
    del blob["Control"]["Enable_Charge_Target"]
    component.rest[0].inverter.rest_data = blob

    run_async(component.publish_data())
    assert "switch.predbat_givtcp_0_charge_limit_enable" not in base.entities, "No enable switch should be published when the register is not reported"

    _run_legacy(component)
    assert "charge_limit_enable" not in base.args, f"charge_limit_enable must be left to the user, got {base.args.get('charge_limit_enable')}"
    # the rest of the config is unaffected
    assert base.args["charge_limit"] == ["number.predbat_givtcp_0_charge_limit"]
    print("PASS: the enable switch is withheld when GivTCP does not report the register")
    return 0


def _capacity_blob(design_kwh=9.5232, full_ah=184.82, design_ah=186.0, v3=False):
    """
    A status blob shaped like the real captures in coverage/cases/rest_v{2,3}.json.

    Battery_Capacity_kWh is the DESIGN capacity (186Ah x 51.2V / 1000); state of health comes from
    the per-module Battery_Capacity vs Battery_Design_Capacity under Battery_Details, which is flat
    on v2 and nested under Battery_Stack_N on v3.
    """
    blob = _rest_data_blob(version="3.0.4" if v3 else "2.4.0")
    blob["Invertor_Details"] = {"Battery_Capacity_kWh": design_kwh}
    module = {"Battery_Capacity": full_ah, "Battery_Design_Capacity": design_ah}
    if v3:
        blob["Battery_Details"] = {"Battery_Stack_1": {"BMS_Temperature": 25.0, "BMS_Voltage": 53.65, "DF2234G370": module}}
    else:
        blob["Battery_Details"] = {"DF2228G115": module}
    return blob


def test_soc_max_carries_the_design_capacity(my_predbat=None):
    """
    soc_max is the design (nameplate) capacity, and health is expressed through battery_scaling.

    Inverter computes soc_max = nominal_capacity * battery_scaling and derives degradation from
    nominal_capacity, so nominal has to be the design figure. Publishing the already-degraded
    reported capacity as soc_max makes trimmed_mean/nominal collapse to ~1.0 and hides the
    degradation battery_scaling_auto exists to measure.
    """
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _capacity_blob()
    run_async(component.publish_data())

    assert base.entities["sensor.predbat_givtcp_0_soc_max"]["state"] == 9.5232, f"soc_max should be the design capacity, got {base.entities['sensor.predbat_givtcp_0_soc_max']['state']}"
    print("PASS: soc_max carries the design capacity, not the degraded reported one")
    return 0


def test_battery_soh_dod_and_combined_scaling_are_published(my_predbat=None):
    """
    SoH, DoD and their product are published, mirroring GE Cloud's battery_dod_soh.

    Inverter applies exactly one scaling factor, so the combined sensor is what battery_scaling
    must point at - publishing only the parts would make the caller choose, and the true usable
    size is design x soh x dod.
    """
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _capacity_blob(full_ah=184.82, design_ah=186.0)
    run_async(component.publish_data())

    # the same battery, and the same ratio, GE Cloud's own test uses
    assert base.entities["sensor.predbat_givtcp_0_battery_soh"]["state"] == 0.9937, f"Expected soh 184.82/186, got {base.entities['sensor.predbat_givtcp_0_battery_soh']['state']}"
    assert base.entities["sensor.predbat_givtcp_0_battery_dod"]["state"] == 1.0, "DoD defaults to 1.0 - a full readData dump reports none"
    assert base.entities["sensor.predbat_givtcp_0_battery_dod_soh"]["state"] == 0.9937, f"Expected combined 0.9937, got {base.entities['sensor.predbat_givtcp_0_battery_dod_soh']['state']}"
    print("PASS: soh, dod and the combined scaling factor are published")
    return 0


def test_battery_dod_override_is_folded_into_the_scaling(my_predbat=None):
    """givtcp_battery_dod lets a user supply a depth of discharge GivTCP does not report."""
    base, component = _make_component()
    base.args["givtcp_battery_dod"] = 0.8
    component.rest[0].inverter.rest_data = _capacity_blob(full_ah=180.0, design_ah=200.0)
    run_async(component.publish_data())

    assert base.entities["sensor.predbat_givtcp_0_battery_dod"]["state"] == 0.8
    assert base.entities["sensor.predbat_givtcp_0_battery_dod_soh"]["state"] == 0.72, f"Expected 0.9 * 0.8 = 0.72, got {base.entities['sensor.predbat_givtcp_0_battery_dod_soh']['state']}"
    print("PASS: a DoD override is folded into the combined scaling factor")
    return 0


def test_battery_scaling_is_auto_configured_from_the_combined_sensor(my_predbat=None):
    """
    battery_scaling points at the combined sensor, via set_arg_auto.

    set_arg_auto rather than set_arg so a user who set battery_scaling by hand gets the one-time
    note that auto-discovery has displaced it, instead of it changing silently.
    """
    base, component = _make_component()
    _mark_discovered(component)
    component.rest[0].inverter.rest_data = _capacity_blob()
    run_async(component.publish_data())
    _run_legacy(component)

    assert base.args["battery_scaling"] == ["sensor.predbat_givtcp_0_battery_dod_soh"], f"Expected battery_scaling bound to the combined sensor, got {base.args.get('battery_scaling')}"
    assert base.args["soc_max"] == ["sensor.predbat_givtcp_0_soc_max"]
    print("PASS: battery_scaling is auto-configured from the combined dod/soh sensor")
    return 0


def test_battery_scaling_apps_yaml_value_wins(my_predbat=None):
    """
    A battery_scaling written in apps.yaml is kept, through the discovery coordinator (#6520).

    GivTCP reports the gross capacity for some batteries - an All-in-One gives about 16.8 kWh for
    13.5 kWh usable - and reports no depth of discharge, so the documented fix has long been a
    hand-set battery_scaling. Discovery pointing the key at its own SoH x DoD sensor threw that away
    and planned with the gross size. The user's value wins, scalar or per inverter; soc_max is still
    discovered, and with apps.yaml silent the key is still bound to the combined sensor.
    """
    for user_value in (0.85, [0.85]):
        base, component = _make_component(coordinator=True)
        _mark_discovered(component)
        component.rest[0].inverter.rest_data = _capacity_blob(design_kwh=16.8)
        base.args_from_apps_yaml = {"battery_scaling": copy.deepcopy(user_value)}
        base.args["battery_scaling"] = copy.deepcopy(user_value)
        run_async(component.publish_data())
        run_async(component.automatic_config())

        assert base.args.get("battery_scaling") == user_value, f"the apps.yaml battery_scaling {user_value} must be kept, got {base.args.get('battery_scaling')}"
        assert base.args.get("soc_max") == ["sensor.predbat_givtcp_0_soc_max"], f"soc_max is still discovered, got {base.args.get('soc_max')}"
        assert "sensor.predbat_givtcp_0_battery_dod_soh" in base.entities, "the combined sensor is still published when apps.yaml wins"

    base, component = _make_component(coordinator=True)
    _mark_discovered(component)
    component.rest[0].inverter.rest_data = _capacity_blob(design_kwh=16.8)
    base.args_from_apps_yaml = {}
    run_async(component.publish_data())
    run_async(component.automatic_config())
    assert base.args.get("battery_scaling") == ["sensor.predbat_givtcp_0_battery_dod_soh"], f"with apps.yaml silent battery_scaling is discovered, got {base.args.get('battery_scaling')}"
    print("PASS: the apps.yaml battery_scaling wins over discovery")
    return 0


def test_battery_scaling_kept_when_no_health_is_reported(my_predbat=None):
    """
    With no per-module capacities the record binds no battery_scaling, and the apps.yaml value must survive (#6520).

    GivTCP reports an All-in-One's battery as HV BCU stacks, without the per-module Battery_Capacity /
    Battery_Design_Capacity battery_soh() reads, so the record carries no battery_scaling. The coordinator resolves an
    unbound binding setting at a discovered slot to None, which deleted the user's hand-set value and planned with the
    gross capacity GivTCP reports.
    """
    base, component = _make_component(coordinator=True)
    _mark_discovered(component)
    blob = _capacity_blob(design_kwh=16.8)
    del blob["Battery_Details"]
    component.rest[0].inverter.rest_data = blob
    base.args_from_apps_yaml = {"battery_scaling": 0.8}
    base.args["battery_scaling"] = 0.8
    run_async(component.publish_data())
    run_async(component.automatic_config())

    assert base.args.get("battery_scaling") == 0.8, f"the apps.yaml battery_scaling must survive an unbound record, got {base.args.get('battery_scaling')}"
    assert base.args.get("soc_max") == ["sensor.predbat_givtcp_0_soc_max"], f"soc_max is still discovered, got {base.args.get('soc_max')}"
    print("PASS: the apps.yaml battery_scaling survives when no health is reported")
    return 0


def test_shipped_neutral_battery_scaling_does_not_block_discovery(my_predbat=None):
    """
    The battery_scaling: [1.0] older apps.yaml and GivTCP templates ship is no correction, so discovery still binds the combined sensor (PR #6526 review).

    Treating it as the user's value would keep 1.0 on every install made from those files: an inverter reporting its
    health would lose the SoH derate main binds, and a directly connected All-in-One would never get its usable-capacity
    default. Checked for both, and for the scalar and string spellings of 1.0.
    """
    for user_value in ([1.0], 1.0, "1.0", [1.0, 1.0]):
        for blob, expected_scaling in ((_capacity_blob(full_ah=180.0, design_ah=200.0), 0.9), (_aio_blob(), 0.8036)):
            base, component = _make_component(coordinator=True)
            _mark_discovered(component)
            component.rest[0].inverter.rest_data = blob
            base.args_from_apps_yaml = {"battery_scaling": copy.deepcopy(user_value)}
            base.args["battery_scaling"] = copy.deepcopy(user_value)
            run_async(component.publish_data())
            run_async(component.automatic_config())

            assert base.args.get("battery_scaling") == ["sensor.predbat_givtcp_0_battery_dod_soh"], f"apps.yaml {user_value!r}: the neutral value must not block discovery, got {base.args.get('battery_scaling')}"
            assert base.entities["sensor.predbat_givtcp_0_battery_dod_soh"]["state"] == expected_scaling, base.entities["sensor.predbat_givtcp_0_battery_dod_soh"]
    print("PASS: the shipped battery_scaling 1.0 does not block discovery")
    return 0


def test_user_wins_keys_treat_only_a_real_correction_as_the_users(my_predbat=None):
    """givtcp_user_wins_keys() adds battery_scaling only for a value other than 1.0: a number, a list with one such entry, or an entity."""
    for value in (None, 1.0, "1.0", [1.0], [1.0, 1.0], [], [None]):
        assert "battery_scaling" not in givtcp_user_wins_keys({"battery_scaling": value}), f"{value!r} is neutral"
    for value in (0.85, "0.8", [0.85], [1.0, 0.9], "sensor.my_scaling", ["sensor.my_scaling"], True):
        assert "battery_scaling" in givtcp_user_wins_keys({"battery_scaling": value}), f"{value!r} is the user's"
    assert givtcp_user_wins_keys(None) == tuple(GIVTCP_AUTO_CONFIG_USER_WINS_KEYS)
    assert set(GIVTCP_AUTO_CONFIG_USER_WINS_KEYS) <= set(givtcp_user_wins_keys({"battery_scaling": 0.85})), "the fixed keys are always kept"
    print("PASS: only a real battery_scaling correction is the user's")
    return 0


def _aio_blob(capacity=16.8, device_type_code="8001"):
    """A directly connected All-in-One as GivTCP 3.6+ reports it: gross capacity, HV stacks (no per-module capacities) and its device type code."""
    blob = _capacity_blob(design_kwh=capacity)
    del blob["Battery_Details"]
    blob["raw"] = {"invertor": {"device_type_code": device_type_code}}
    return blob


def test_all_in_one_is_identified_from_the_device_type_code(my_predbat=None):
    """
    Only the 80xx family is a directly connected All-in-One, and only it implies a depth of discharge.

    81xx (HV Gen 3), 82xx (All-in-One hybrid), 83xx (Gen 4), a Gateway (70xx) and a hybrid (20xx) are not; nor is an
    endpoint with no device type code. The implied DoD is 13.5 kWh usable over the reported capacity, and none when the
    capacity is missing or already usable.
    """
    _, component = _make_component()
    rest = component.rest[0]
    for code, expected in (("8001", True), ("8002", True), ("8101", False), ("8201", False), ("8301", False), ("7001", False), ("2003", False), ("", False)):
        rest.inverter.rest_data = _aio_blob(device_type_code=code)
        assert rest.is_all_in_one() is expected, f"device type code {code!r}: expected is_all_in_one {expected}"
    rest.inverter.rest_data = _capacity_blob(design_kwh=16.8)
    assert rest.is_all_in_one() is False, "no raw block means not identified"

    for capacity, expected in ((16.8, 0.8036), (15.9, 0.8491), (13.5, None), (12.0, None)):
        rest.inverter.rest_data = _aio_blob(capacity=capacity)
        assert rest.model_depth_of_discharge() == expected, f"capacity {capacity}: expected {expected}, got {rest.model_depth_of_discharge()}"
    rest.inverter.rest_data = _aio_blob(device_type_code="8101")
    assert rest.model_depth_of_discharge() is None, "a non-AIO model implies no depth of discharge"
    print("PASS: the All-in-One is identified from its device type code")
    return 0


def test_all_in_one_scaling_defaults_to_the_usable_capacity(my_predbat=None):
    """
    A directly connected All-in-One plans with 13.5 kWh usable, not the gross figure GivTCP reports (#6520).

    With no state of health reported, the model's depth of discharge alone drives battery_dod_soh, which battery_scaling is
    bound to when apps.yaml is silent: 16.8 kWh x 0.8036 = 13.5 kWh. givtcp_battery_dod still overrides the model figure,
    and no battery_soh sensor is published for a health that was never reported.
    """
    base, component = _make_component(coordinator=True)
    _mark_discovered(component)
    component.rest[0].inverter.rest_data = _aio_blob()
    base.args_from_apps_yaml = {}
    run_async(component.publish_data())
    run_async(component.automatic_config())

    assert base.entities["sensor.predbat_givtcp_0_battery_dod"]["state"] == 0.8036, base.entities["sensor.predbat_givtcp_0_battery_dod"]
    assert base.entities["sensor.predbat_givtcp_0_battery_dod_soh"]["state"] == 0.8036, base.entities["sensor.predbat_givtcp_0_battery_dod_soh"]
    assert "sensor.predbat_givtcp_0_battery_soh" not in base.entities, "no SoH sensor without a reported health"
    assert base.args.get("battery_scaling") == ["sensor.predbat_givtcp_0_battery_dod_soh"], f"battery_scaling bound to the combined sensor, got {base.args.get('battery_scaling')}"
    assert base.args.get("soc_max") == ["sensor.predbat_givtcp_0_soc_max"], base.args.get("soc_max")

    base.args["givtcp_battery_dod"] = 0.9
    run_async(component.publish_data())
    assert base.entities["sensor.predbat_givtcp_0_battery_dod"]["state"] == 0.9, "givtcp_battery_dod overrides the model figure"
    assert base.entities["sensor.predbat_givtcp_0_battery_dod_soh"]["state"] == 0.9
    print("PASS: an All-in-One's scaling defaults to its usable capacity")
    return 0


def test_no_design_capacity_falls_back_to_the_reported_one(my_predbat=None):
    """
    Without per-module Battery_Details there is no health figure, so soc_max is still published but
    no scaling is claimed - rather than displacing the user's own battery_scaling with a fabricated
    1.0, which is exactly what deriving SoH from Battery_Capacity_kWh would have produced.
    """
    base, component = _make_component()
    _mark_discovered(component)
    blob = _capacity_blob()
    del blob["Battery_Details"]
    component.rest[0].inverter.rest_data = blob

    run_async(component.publish_data())
    assert base.entities["sensor.predbat_givtcp_0_soc_max"]["state"] == 9.5232, "soc_max is still the design capacity"
    assert "sensor.predbat_givtcp_0_battery_soh" not in base.entities, "No SoH without per-module capacities"

    _run_legacy(component)
    assert "battery_scaling" not in base.args, f"battery_scaling must be left to the user, got {base.args.get('battery_scaling')}"
    print("PASS: a missing per-module capacity claims no scaling")
    return 0


def test_rate_write_tolerance_uses_the_real_max_rate(my_predbat=None):
    """
    The write-verification tolerance is sized from the discovered max battery rate.

    It used to come from an InverterRestState placeholder of 1.0, giving
    1.0 * MINUTE_WATT / 12 = 5000W instead of 2600/12 = 217W - so a rate the inverter never applied
    verified as successful, logged as such, and counted as a register write.
    """
    base, component = _make_component()
    blob = _rest_data_blob(charge_rate=3000)
    blob["Invertor_Details"] = {"Invertor_Max_Bat_Rate": 2600}
    component.rest[0].inverter.rest_data = blob
    component.rest[0].post_command = AsyncMock(return_value=None)
    component.rest[0].run_all = AsyncMock(return_value=blob)

    # asking for 200W while the inverter stays at 3000W is a 2800W miss: inside the old 5000W
    # tolerance, well outside the correct 217W one
    assert run_async(component.rest[0].set_charge_rate(200)) is False, "A 2800W miss must not verify as a successful write"
    print("PASS: rate write tolerance is sized from the real max battery rate")
    return 0


def test_battery_soh_reads_the_v3_stacked_layout(my_predbat=None):
    """v3 nests the battery modules one level deeper, under Battery_Stack_N."""
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _capacity_blob(full_ah=180.0, design_ah=200.0, v3=True)
    run_async(component.publish_data())

    assert base.entities["sensor.predbat_givtcp_0_battery_soh"]["state"] == 0.9, f"Expected the stacked layout to be walked, got {base.entities.get('sensor.predbat_givtcp_0_battery_soh')}"
    print("PASS: state of health is read from the v3 stacked battery layout")
    return 0


def test_battery_soh_is_clamped_at_full_health(my_predbat=None):
    """
    A pack reporting above its nameplate is clamped to 1.0.

    The real v3 capture does exactly this - 187.61 against a 186.0 design - and treating it as
    106% would have Predbat plan to use capacity the battery does not have.
    """
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _capacity_blob(full_ah=187.61, design_ah=186.0, v3=True)
    run_async(component.publish_data())

    assert base.entities["sensor.predbat_givtcp_0_battery_soh"]["state"] == 1.0, f"Expected clamp to 1.0, got {base.entities['sensor.predbat_givtcp_0_battery_soh']['state']}"
    print("PASS: state of health above nameplate is clamped to 1.0")
    return 0


def test_soh_is_not_derived_from_the_two_design_figures(my_predbat=None):
    """
    Regression guard: Battery_Capacity_kWh and battery_nominal_capacity are the SAME design figure
    in different units (Ah / 19.53125 == kWh at 51.2V), so their ratio is always 1.0. Deriving SoH
    from them yields a constant 1.0 that would silently displace a user's own battery_scaling.
    """
    base, component = _make_component()
    blob = _capacity_blob()
    blob["raw"] = {"invertor": {"battery_nominal_capacity": 186.0}}
    del blob["Battery_Details"]
    component.rest[0].inverter.rest_data = blob

    assert component.rest[0].battery_soh() is None, "SoH must not be derived from two spellings of the design capacity"
    print("PASS: SoH is not derived from the two equivalent design figures")
    return 0


def test_rate_entities_omit_max_when_the_rate_is_unknown(my_predbat=None):
    """
    With no reported maximum rate, no "max" attribute is published at all.

    Inverter derives battery_rate_max_raw for a GE inverter from this attribute
    (get_arg("charge_rate", attribute="max", default=2600.0)), and an absent attribute returns that
    2600 default - which is exactly what main fell back to when REST reported no rate. Publishing
    GIVTCP_CONTROLS' generic 20000 ceiling instead tells Predbat the battery can take 20kW, and
    battery_rate_max_charge/discharge/export are all sized from it.

    This fixture has no identifiable details block, so inverter_details() returns {} and this is
    the same path that loses capacity, inverter limit and time together.
    """
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob()
    assert component.rest[0].max_battery_rate() is None, "fixture should report no max battery rate"
    run_async(component.publish_data())

    for entity_id in ("number.predbat_givtcp_0_charge_rate", "number.predbat_givtcp_0_discharge_rate"):
        attributes = base.entities[entity_id]["attributes"]
        assert "max" not in attributes, f"{entity_id}: expected no max when the rate is unknown, got {attributes.get('max')}"

    print("PASS: no max is advertised when GivTCP reports no maximum rate")
    return 0


def test_discovery_keys_are_only_claimed_when_actually_published(my_predbat=None):
    """
    A discovery key is claimed only if its sensor was published.

    publish_data emits soc_max/battery_temperature/inverter_time/inverter_limit/battery_calibration
    only when GivTCP reports them, and its comment says a missing one "falls back to the user's own
    apps.yaml value". It could not: automatic_config claimed every key unconditionally, so the arg
    pointed at an entity that was never created. get_arg then returns its default, and for soc_max
    that is 0.0 - which walks Inverter through battery_scaling_auto to the "Unable to determine
    battery size ... using 8 kWh default" fallback, whose advice is to set soc_max in apps.yaml.
    The user may well have done exactly that, and auto-config overwrote it.
    """
    base, component = _make_component()
    _mark_discovered(component)
    base.args["soc_max"] = [12.0]
    # a status blob with no Invertor_Details and no raw nominal: nothing to discover
    component.rest[0].inverter.rest_data = _rest_data_blob()

    run_async(component.publish_data())
    assert "sensor.predbat_givtcp_0_soc_max" not in base.entities, "fixture should publish no soc_max"

    _run_legacy(component)
    assert base.args["soc_max"] == [12.0], f"soc_max must be left as the user configured it, got {base.args.get('soc_max')}"
    assert "inverter_time" not in base.args, f"inverter_time must not be claimed unpublished, got {base.args.get('inverter_time')}"
    # battery_calibration is the exception: in_calibration() returns a definite False when GivTCP
    # reports nothing, so the sensor is always published and "not calibrating" is the correct
    # default - unlike soc_max, where a default is actively wrong.
    assert base.args["battery_calibration"] == ["sensor.predbat_givtcp_0_battery_calibration"], f"battery_calibration is always published, so it should still be claimed, got {base.args.get('battery_calibration')}"
    # controls are unaffected - those are always published
    assert base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate"]
    print("PASS: discovery keys are claimed only when their sensor was published")
    return 0


def test_discovery_keys_still_claimed_when_reported(my_predbat=None):
    """The normal case is unchanged: a reported discovery value is still auto-configured."""
    base, component = _rest_from_fixture("cases/rest_v2.json")
    _mark_discovered(component)
    run_async(component.publish_data())
    _run_legacy(component)

    assert base.args["soc_max"] == ["sensor.predbat_givtcp_0_soc_max"], f"Expected soc_max claimed, got {base.args.get('soc_max')}"
    assert base.args["inverter_limit"] == ["sensor.predbat_givtcp_0_inverter_limit"]
    assert base.args["battery_temperature"] == ["sensor.predbat_givtcp_0_battery_temperature"]
    print("PASS: reported discovery values are still auto-configured")
    return 0


def test_slot_write_before_any_status_is_refused_not_fabricated(my_predbat=None):
    """
    A window write with no status snapshot must be refused, not completed with a made-up end.

    /setChargeSlot1 takes both ends, so the component fills in the one it was not given from
    rest_data. With no snapshot it defaulted that to "00:00:00" - programming a zero-length or
    midnight-terminated window on real hardware. There is no safe default for the half of a window
    you do not know.

    Reachable after a user restarts the component from the web UI (web.py): restart() re-runs
    initialize(), so rest_data is None again, while Predbat's args still point at these entities
    from the previous automatic_config.
    """
    base, component = _make_component()
    component.rest[0].inverter.rest_data = None
    component.rest[0].set_charge_slot1 = AsyncMock(return_value=True)
    component.rest[0].set_discharge_slot1 = AsyncMock(return_value=True)
    messages = _capture_logs(component)

    run_async(component.select_event("select.predbat_givtcp_0_charge_start_time", "09:00:00"))
    component.rest[0].set_charge_slot1.assert_not_called()

    run_async(component.select_event("select.predbat_givtcp_0_discharge_end_time", "19:00:00"))
    component.rest[0].set_discharge_slot1.assert_not_called()

    assert any("no status" in m for m in messages), f"Expected the refusal to be logged, got {messages}"
    print("PASS: a slot write with no status snapshot is refused rather than fabricated")
    return 0


def test_slot_write_still_works_once_status_is_known(my_predbat=None):
    """The normal path is unchanged: the other end comes from the last status snapshot."""
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob(charge_start="00:30:00", charge_end="04:30:00")
    component.rest[0].set_charge_slot1 = AsyncMock(return_value=True)

    run_async(component.select_event("select.predbat_givtcp_0_charge_start_time", "01:00:00"))
    component.rest[0].set_charge_slot1.assert_called_once_with("01:00:00", "04:30:00")
    print("PASS: a slot write preserves the other end from the last status")
    return 0


def test_discharge_target_not_published_on_v2(my_predbat=None):
    """
    GivTCP v2 has no /setDischargeTarget endpoint, so no entity is published for it.

    main gated the whole export-target block on "self.rest_data and self.rest_v3". Dropping the
    version half means a v2 install publishes the control - raw.invertor.discharge_target_soc_1 is
    present in real v2 captures, and read_discharge_target() returns 0 rather than None - so every
    force-export cycle POSTs to an endpoint that does not exist, burning the retry ladder and
    recording an error each time. That is the every-cycle rewrite loop #4517 was meant to end.
    """
    base, component = _rest_from_fixture("cases/rest_v2.json")
    _set_v3(component.rest[0], False)
    run_async(component.publish_data())

    assert "number.predbat_givtcp_0_discharge_target_soc" not in base.entities, "v2 must not publish a discharge target control"

    _mark_discovered(component)
    _run_legacy(component)
    assert "discharge_target_soc" not in base.args, f"v2 must not claim discharge_target_soc, got {base.args.get('discharge_target_soc')}"
    print("PASS: no discharge target control on GivTCP v2")
    return 0


def test_discharge_target_still_published_on_v3(my_predbat=None):
    """v3 does have the endpoint, so the control is published and claimed as before on a model with the register."""
    base, component = _rest_from_fixture("cases/rest_v3.json", invertor_type=SUPPORTED_DISCHARGE_TARGET_TYPE)
    _set_v3(component.rest[0], True)
    run_async(component.publish_data())

    assert "number.predbat_givtcp_0_discharge_target_soc" in base.entities, "v3 should publish the discharge target control"

    _mark_discovered(component)
    _run_legacy(component)
    assert base.args["discharge_target_soc"] == ["number.predbat_givtcp_0_discharge_target_soc"]
    print("PASS: the discharge target control is still published on GivTCP v3")
    return 0


def test_discharge_target_needs_v3_on_every_inverter(my_predbat=None):
    """A mixed fleet leaves discharge_target_soc to the user, mirroring the pause-key rule."""
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    _mark_discovered(component)
    for rest in component.rest:
        rest.inverter.rest_data = _rest_data_blob()
    _set_v3(component.rest[0], True)
    _set_v3(component.rest[1], False)

    _run_legacy(component)
    assert "discharge_target_soc" not in base.args, f"a mixed fleet must not claim discharge_target_soc, got {base.args.get('discharge_target_soc')}"
    print("PASS: discharge target needs v3 on every inverter")
    return 0


def _typed_blob(invertor_type=None, raw_model=None):
    """A v3-shaped status blob carrying a readable Invertor_Type and/or a raw model code."""
    blob = _rest_data_blob()
    blob["Invertor_Details"] = {"Battery_Capacity_kWh": 9.5232}
    if invertor_type is not None:
        blob["Invertor_Details"]["Invertor_Type"] = invertor_type
    blob["raw"] = {"invertor": {"discharge_target_soc_1": "4"}}
    if raw_model is not None:
        blob["raw"]["invertor"]["model"] = raw_model
    return blob


def _publishes_discharge_target(invertor_type=None, raw_model=None):
    """Whether publish_data emits the export target control for this model identification."""
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _typed_blob(invertor_type, raw_model)
    _set_v3(component.rest[0], True)
    run_async(component.publish_data())
    return "number.predbat_givtcp_0_discharge_target_soc" in base.entities


def test_unsupported_model_detected_from_invertor_type(my_predbat=None):
    """
    The #4517 guard also reads Invertor_Type, which is what v3 actually reports.

    v3's raw.invertor.model is a numeric code ('2' in the captured system), so matching it against
    ("Ac", "Hybrid_gen1", ...) never fired there at all - the guard was inert for the version most
    users are on. Invertor_Type carries the readable name on both versions via inverter_details().

    Word order and spacing differ between the two vocabularies ('Gen 1 Hybrid' vs 'Hybrid_gen1'),
    so matching is on the set of alphanumeric tokens rather than the literal string.
    """
    assert not _publishes_discharge_target(invertor_type="Gen 1 Hybrid"), "a Gen 1 Hybrid must not get an export target control"
    assert not _publishes_discharge_target(invertor_type="Ac"), "an AC coupled inverter must not get an export target control"
    print("PASS: unsupported models are detected from Invertor_Type")
    return 0


def test_gen2_hybrid_suppresses_its_export_target(my_predbat=None):
    """
    Gen2 Hybrid is matched on Invertor_Type (#5679).

    GivTCP 3.6 refuses the per-slot discharge target write on a Gen2 Hybrid, so publishing the
    control left Predbat rewriting it and warning every export cycle. The explicit Hybrid_gen2 raw
    model is still honoured as before.
    """
    assert not _publishes_discharge_target(invertor_type="Gen2 Hybrid"), "a Gen2 Hybrid must not publish the export target control"
    assert not _publishes_discharge_target(invertor_type="Gen2 Hybrid", raw_model="Hybrid_gen2"), "an explicit Hybrid_gen2 raw model must still suppress it"
    print("PASS: Gen2 Hybrid suppresses its export target")
    return 0


def test_discharge_target_not_claimed_for_unsupported_models(my_predbat=None):
    """
    automatic_config() leaves discharge_target_soc alone for a model with no working register (#5679).

    The entity is never published for such a model, so claiming it would bind the setting to an entity
    that does not exist, and Inverter would log "No current discharge target to read" on every export
    cycle. Left unclaimed, the discovery record agrees with what automatic_config() bound. Uses the real
    Gen2 Hybrid capture as recorded.
    """
    component, record = _v3_capture_record(invertor_type=None)
    assert "discharge_target_soc" not in record["entities"], "the Gen2 capture must not list a discharge target entity"
    captured = _capture_legacy(component)
    assert "discharge_target_soc" not in captured, "an unsupported model must not have discharge_target_soc claimed, got {}".format(captured.get("discharge_target_soc"))
    assert_record_agrees(record, captured, index=0)

    # a model that does have the register is still claimed, as the relabelled capture shows
    component, record = _v3_capture_record()
    assert "discharge_target_soc" in record["entities"], "a supported model must list the discharge target entity"
    assert "discharge_target_soc" in _capture_legacy(component), "a supported model must have discharge_target_soc claimed"
    print("PASS: discharge_target_soc is claimed only for models that have the register")
    return 0


def test_raw_model_matching_is_unchanged(my_predbat=None):
    """The original raw.invertor.model signal still works for builds that report names there."""
    assert not _publishes_discharge_target(raw_model="Hybrid_gen1"), "raw model Hybrid_gen1 must still suppress the control"
    assert not _publishes_discharge_target(raw_model="Ac"), "raw model Ac must still suppress the control"
    assert _publishes_discharge_target(raw_model="2"), "a numeric model code identifies nothing and must not suppress"
    print("PASS: raw.invertor.model matching is unchanged")
    return 0


def test_reserve_entity_min_defaults_to_the_ge_floor(my_predbat=None):
    """
    The reserve entity advertises 4%, GE's practical minimum.

    Inverter clamps its reserve target to this attribute (GH#4826) so it never asks for a value the
    device will silently clamp-and-confirm, which would leave write_and_poll_value retrying forever.
    GivTCP reports no reserve bound to discover: battery_discharge_min_power_reserve mirrors the
    current setting rather than a limit on it, so using that would pin reserve to wherever it
    already is and stop it ever coming down.
    """
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob(reserve=10)
    run_async(component.publish_data())

    assert base.entities["number.predbat_givtcp_0_reserve"]["attributes"]["min"] == 4, "expected the 4% GE floor by default"
    print("PASS: the reserve entity advertises the 4% GE floor by default")
    return 0


def test_reserve_entity_min_respects_a_lower_battery_min_soc(my_predbat=None):
    """
    A user who has explicitly configured a lower floor is not silently overridden.

    battery_min_soc is how a user tells Predbat their battery can go below 4%, and set_reserve_min
    allows 0 (config.py). Publishing an unconditional 4 would floor them there with no way back -
    the clamp would raise every target to 4 while claiming to respect "the inverter's own register
    bounds".
    """
    base, component = _make_component()
    # scalar rather than the per-inverter list apps.yaml uses: MockBase.get_arg ignores index= and
    # returns the raw value, so a list would not be indexed here the way real get_arg indexes it
    base.args["battery_min_soc"] = 0
    component.rest[0].inverter.rest_data = _rest_data_blob(reserve=10)
    run_async(component.publish_data())

    assert base.entities["number.predbat_givtcp_0_reserve"]["attributes"]["min"] == 0, f"expected the configured floor of 0, got {base.entities['number.predbat_givtcp_0_reserve']['attributes']['min']}"
    print("PASS: an explicitly configured lower floor is respected")
    return 0


def test_reserve_entity_min_is_never_raised_above_the_floor(my_predbat=None):
    """
    A higher battery_min_soc does not raise the entity's min.

    The attribute states what the hardware will accept; keeping a target above a policy floor is
    Inverter's own reserve_percent/reserve_min job. Raising it here would put the same policy in two
    places that can disagree.
    """
    base, component = _make_component()
    base.args["battery_min_soc"] = 20
    component.rest[0].inverter.rest_data = _rest_data_blob(reserve=10)
    run_async(component.publish_data())

    assert base.entities["number.predbat_givtcp_0_reserve"]["attributes"]["min"] == 4, "a higher policy floor must not raise the hardware minimum"
    print("PASS: a higher battery_min_soc does not raise the entity minimum")
    return 0


def test_battery_voltage_not_published_or_claimed_on_v2(my_predbat=None):
    """
    GivTCP v2 reports no Battery_Voltage, so the component publishes none and claims nothing.

    v2's Power block genuinely has no Battery_Voltage (confirmed absent in cases/rest_v2.json), and
    power_readings() fell back to get_arg("battery_voltage"). On main that read the user's own
    sensor. Here automatic_config points that same key at the component's sensor, which
    power_readings feeds - so from the second poll onwards it reads back its own last publication
    and freezes, at 52.0 if the user had configured nothing.
    """
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob()
    _set_v3(component.rest[0], False)
    del component.rest[0].inverter.rest_data["Power"]["Power"]["Battery_Voltage"]
    _mark_discovered(component)

    run_async(component.publish_data())
    assert "sensor.predbat_givtcp_0_battery_voltage" not in base.entities, "v2 must not publish a battery voltage it cannot read"
    # the other power sensors are unaffected
    assert "sensor.predbat_givtcp_0_battery_power" in base.entities

    _run_legacy(component)
    assert "battery_voltage" not in base.args, f"v2 must leave battery_voltage to the user, got {base.args.get('battery_voltage')}"
    assert base.args["battery_power"] == ["sensor.predbat_givtcp_0_battery_power"], "other power keys are still claimed"
    print("PASS: no battery voltage published or claimed on GivTCP v2")
    return 0


def test_battery_voltage_published_and_claimed_on_v3(my_predbat=None):
    """v3 reports Battery_Voltage directly, so it is published and claimed as before."""
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob()
    _set_v3(component.rest[0], True)
    _mark_discovered(component)

    run_async(component.publish_data())
    assert base.entities["sensor.predbat_givtcp_0_battery_voltage"]["state"] == 51.2

    _run_legacy(component)
    assert base.args["battery_voltage"] == ["sensor.predbat_givtcp_0_battery_voltage"]
    print("PASS: battery voltage is published and claimed on GivTCP v3")
    return 0


def test_battery_voltage_never_reads_back_its_own_entity(my_predbat=None):
    """
    Regression guard for the self-referential loop.

    Repeated polls with the key already auto-configured must not converge on the component's own
    published value - which is what made the reading freeze rather than track the battery.
    """
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob()
    _set_v3(component.rest[0], False)
    del component.rest[0].inverter.rest_data["Power"]["Power"]["Battery_Voltage"]
    base.args["battery_voltage"] = "sensor.predbat_givtcp_0_battery_voltage"

    for _ in range(3):
        run_async(component.publish_data())
    assert "sensor.predbat_givtcp_0_battery_voltage" not in base.entities, "the component must never feed its own voltage entity"
    print("PASS: battery voltage is never read back from the component's own entity")
    return 0


def test_missing_control_field_does_not_abort_the_publish(my_predbat=None):
    """
    A Control field GivTCP does not report is skipped, not raised.

    read_data() only checks that a top-level "Control" key exists, not its contents, so a version or
    partial response missing Target_SOC used to raise a KeyError straight out of publish_data. Every
    entity after that point went unpublished - the reserve, the window selects, soc_kw, the power
    block - and so did every later inverter in the fleet.
    """
    base, component = _make_component()
    _mark_discovered(component)
    blob = _rest_data_blob()
    del blob["Control"]["Target_SOC"]
    component.rest[0].inverter.rest_data = blob

    run_async(component.publish_data())

    assert "number.predbat_givtcp_0_charge_limit" not in base.entities, "the unreadable control is skipped"
    # everything published after it still lands
    assert "number.predbat_givtcp_0_reserve" in base.entities, "the reserve must still be published"
    assert "select.predbat_givtcp_0_charge_start_time" in base.entities, "the window selects must still be published"
    assert "sensor.predbat_givtcp_0_soc_kw" in base.entities, "soc_kw must still be published"
    assert "sensor.predbat_givtcp_0_battery_power" in base.entities, "the power block must still be published"
    print("PASS: a missing Control field skips one entity rather than aborting the publish")
    return 0


def test_missing_schedule_flag_is_not_published_as_off(my_predbat=None):
    """
    An unreported schedule flag publishes nothing rather than a fabricated "off".

    "on" if rest.charge_enable_time else "off" turns an unknown into a confident "off", which tells
    Predbat the scheduled charge is disabled and has it write to enable it. Leaving the entity
    unpublished keeps the user's own apps.yaml switch in play instead.
    """
    base, component = _make_component()
    _mark_discovered(component)
    blob = _rest_data_blob()
    del blob["Control"]["Enable_Charge_Schedule"]
    component.rest[0].inverter.rest_data = blob

    run_async(component.publish_data())
    assert "switch.predbat_givtcp_0_scheduled_charge_enable" not in base.entities, "an unknown schedule flag must not publish as off"
    assert base.entities["switch.predbat_givtcp_0_scheduled_discharge_enable"]["state"] == "off", "the reported one is still published"

    _run_legacy(component)
    assert "scheduled_charge_enable" not in base.args, f"an unpublished switch must not be claimed, got {base.args.get('scheduled_charge_enable')}"
    assert base.args["scheduled_discharge_enable"] == ["switch.predbat_givtcp_0_scheduled_discharge_enable"]
    print("PASS: an unreported schedule flag is not published as a fabricated off")
    return 0


def test_one_bad_snapshot_does_not_starve_the_rest_of_the_fleet(my_predbat=None):
    """
    An unexpected error publishing one inverter must not stop the others.

    publish_data walks the fleet in order with no isolation, so anything raising part-way through
    inverter 0 left inverters 1..N with nothing published at all that cycle - and the failure
    surfaced as a bare component error rather than naming the inverter.
    """
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    _mark_discovered(component)
    for rest in component.rest:
        rest.inverter.rest_data = _rest_data_blob()
    component.rest[0].power_readings = MagicMock(side_effect=RuntimeError("boom"))
    messages = _capture_logs(component)

    run_async(component.publish_data())

    assert "sensor.predbat_givtcp_1_battery_power" in base.entities, "the healthy inverter must still be published"
    assert any("inverter 0" in m for m in messages), f"the failure should name the inverter, got {messages}"
    print("PASS: one failing inverter does not starve the rest of the fleet")
    return 0


def test_inverter_does_no_rest_read(my_predbat=None):
    """
    Inverter must not talk REST at all - GivTCPComponent owns the client and publishes what it reads.

    Nothing in Inverter consumes a snapshot any more: the controls, windows, battery and capacity
    discovery, calibration, pause, inverter mode, the reserve and the inverter's own identity all
    arrive as entities. A read here cost a blocking HTTP GET per inverter on every 5-minute cycle
    on top of the component's own 60s poll, and when GivTCP is slow read_data()'s retry ladder
    burns 20s + 40s + 40s of Inverter.sleep() inside the main planning loop.

    Asserted over the whole module rather than one method, so the read cannot come back somewhere
    else: this is a guard against reintroduction, not a behavioural test.
    """
    import inspect
    import inverter as inverter_module

    source = inspect.getsource(inverter_module)
    # Matched on the call pattern rather than the bare word, so an explanatory comment naming
    # read_data or rest_data does not trip it.
    assert ".read_data()" not in source, "Inverter must not perform a REST read - the component owns the client"
    assert "self.rest_data" not in source, "Inverter must not hold a REST snapshot"
    assert "GivTCPRest(" not in source, "Inverter must not construct a REST client"
    print("PASS: Inverter performs no REST read and holds no snapshot")
    return 0


def _rest_data_without_pause(include_mode=False, include_slots=False):
    """A GivTCP blob from an inverter with no battery-pause support.

    GivTCP simply omits the fields the inverter has no register for, so an unsupported
    model reports neither Control.Battery_pause_mode nor the Battery_pause_*_time_slot
    pair. Both are droppable independently - a model can report the mode and not the
    window - so each is switchable here.
    """
    data = _rest_data_blob()
    if not include_mode:
        del data["Control"]["Battery_pause_mode"]
    if not include_slots:
        del data["Timeslots"]["Battery_pause_start_time_slot"]
        del data["Timeslots"]["Battery_pause_end_time_slot"]
    return data


def test_pause_entities_withheld_when_the_inverter_has_no_pause(my_predbat=None):
    """
    An inverter with no battery-pause registers gets no pause entities published.

    rest_v3 says GivTCP is new enough to accept /setBatteryPauseMode - it says nothing about
    the inverter behind it. Gating the publish on the version alone fabricated a pause window
    from the "00:00:00" fallback, which made a control that does not exist look real: Predbat
    read it back as a live entity and wrote to it, and every write was then refused by
    _window_for_write for want of the other end of the window.
    """
    failed = False
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_without_pause()
    _set_v3(component.rest[0], True)

    run_async(component.publish_data())

    for control in ("pause_mode", "pause_start_time", "pause_end_time"):
        entity = "select.predbat_givtcp_0_" + control
        if entity in base.entities:
            print("ERROR: published {} for an inverter that reports no pause support".format(entity))
            failed = True

    # The rest of the publish is untouched - a missing pause block is not a broken snapshot
    if base.entities.get("select.predbat_givtcp_0_charge_start_time", {}).get("state") != "00:30:00":
        print("ERROR: dropping the pause entities damaged the rest of the publish")
        failed = True

    if not failed:
        print("PASS: no pause entities published when the inverter reports no pause support")
    return 1 if failed else 0


def test_pause_keys_not_auto_configured_without_pause_support(my_predbat=None):
    """
    Predbat's pause_mode/pause_start_time/pause_end_time keys are left alone without the registers.

    Claiming them pointed Inverter.adjust_pause_mode at entities that read back a made-up
    00:00:00, so inv_has_timed_pause stayed on and every cycle wrote a pause window the
    inverter has no register for.
    """
    failed = False
    base, component = _make_component()
    _mark_discovered(component)
    component.rest[0].inverter.rest_data = _rest_data_without_pause()
    _set_v3(component.rest[0], True)

    _run_legacy(component)

    for key in ("pause_mode", "pause_start_time", "pause_end_time"):
        if key in base.args:
            print("ERROR: auto-configured {} = {} for an inverter with no pause support".format(key, base.args.get(key)))
            failed = True

    if not failed:
        print("PASS: pause keys left to apps.yaml when the inverter reports no pause support")
    return 1 if failed else 0


def test_pause_mode_kept_when_only_the_time_window_is_missing(my_predbat=None):
    """
    Reporting Battery_pause_mode but no time slots keeps the mode and drops only the window.

    adjust_pause_mode already copes with entity_start/entity_end being absent - it writes the
    mode alone - so an inverter that can pause but cannot schedule it must keep its pause_mode
    control rather than losing pause support altogether.
    """
    failed = False
    base, component = _make_component()
    _mark_discovered(component)
    component.rest[0].inverter.rest_data = _rest_data_without_pause(include_mode=True)
    _set_v3(component.rest[0], True)

    run_async(component.publish_data())
    _run_legacy(component)

    if base.entities.get("select.predbat_givtcp_0_pause_mode", {}).get("state") != "Disabled":
        print("ERROR: pause_mode was dropped even though the inverter reports it")
        failed = True
    if base.args.get("pause_mode") != ["select.predbat_givtcp_0_pause_mode"]:
        print("ERROR: pause_mode was not auto-configured, got {}".format(base.args.get("pause_mode")))
        failed = True

    for control in ("pause_start_time", "pause_end_time"):
        if "select.predbat_givtcp_0_" + control in base.entities:
            print("ERROR: published {} with no time-slot registers reported".format(control))
            failed = True
        if control in base.args:
            print("ERROR: auto-configured {} with no time-slot registers reported".format(control))
            failed = True

    if not failed:
        print("PASS: pause_mode kept, pause window dropped, when only the slots are missing")
    return 1 if failed else 0


def test_pause_gate_needs_pause_support_on_every_inverter(my_predbat=None):
    """One inverter without the pause registers leaves the whole fleet's pause keys unconfigured.

    Same rule the version gate already applies: a per-inverter capability cannot be expressed
    through one shared apps.yaml key, so a mixed fleet has to leave it to the user.
    """
    failed = False
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    _mark_discovered(component)
    component.rest[0].inverter.rest_data = _rest_data_blob()
    component.rest[1].inverter.rest_data = _rest_data_without_pause()
    for rest in component.rest:
        _set_v3(rest, True)

    _run_legacy(component)
    if "pause_mode" in base.args:
        print("ERROR: claimed pause_mode when inverter 1 reports no pause support")
        failed = True

    # Once both report it, the keys are claimed as before
    component.rest[1].inverter.rest_data = _rest_data_blob()
    _set_v3(component.rest[1], True)
    _run_legacy(component)
    if base.args.get("pause_start_time") != ["select.predbat_givtcp_0_pause_start_time", "select.predbat_givtcp_1_pause_start_time"]:
        print("ERROR: pause_start_time not configured for a fully-capable fleet, got {}".format(base.args.get("pause_start_time")))
        failed = True

    if not failed:
        print("PASS: pause keys need pause support on every discovered inverter")
    return 1 if failed else 0


def test_every_published_entity_has_a_friendly_name(my_predbat=None):
    """
    Every entity this component publishes carries a per-inverter friendly_name.

    Without one Home Assistant falls back to showing the raw entity id, so the whole GivTCP
    fleet appeared in the UI as "predbat_givtcp_0_charge_rate" and friends. Every other
    inverter component (gecloud, fox, solax, solis, alphaess) names its entities; this one
    published none at all.

    The index has to be in the name as well as the entity id - a two-inverter fleet otherwise
    shows two identically-named copies of every control.

    Asserted over whatever publish_data() actually emits rather than against a fixed list, so a
    newly published entity cannot be added without a name.
    """
    failed = False
    base, component = _make_component()
    component.rest[0].inverter.rest_data = _rest_data_blob()
    _set_v3(component.rest[0], True)
    run_async(component.publish_data())

    published = [entity_id for entity_id in base.entities if "givtcp" in entity_id]
    if len(published) < 20:
        print("ERROR: only {} entities published - the fixture is not exercising the publish".format(len(published)))
        failed = True

    for entity_id in published:
        attributes = base.entities[entity_id].get("attributes") or {}
        friendly_name = attributes.get("friendly_name")
        if not friendly_name:
            print("ERROR: {} published with no friendly_name".format(entity_id))
            failed = True
            continue
        if not friendly_name.startswith("GivTCP 0 "):
            print("ERROR: {} friendly_name '{}' is not prefixed with its inverter index".format(entity_id, friendly_name))
            failed = True

    if not failed:
        print("PASS: all {} published entities carry an inverter-prefixed friendly_name".format(len(published)))
    return 1 if failed else 0


def test_friendly_names_are_not_written_back_into_the_shared_tables(my_predbat=None):
    """
    A second inverter gets its own name, not the first one's.

    GIVTCP_CONTROLS/GIVTCP_SENSORS are module constants shared by the whole fleet, so the name
    has to go onto a per-publish copy. Mutating the table in place would give every inverter
    whichever index published last - and would quietly do the same to the per-inverter min/max
    the rate and reserve entities already set.
    """
    failed = False
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    for rest in component.rest:
        rest.inverter.rest_data = _rest_data_blob()
        _set_v3(rest, True)
    run_async(component.publish_data())

    for n in (0, 1):
        entity_id = "number.predbat_givtcp_{}_charge_rate".format(n)
        expected = "GivTCP {} Charge Rate".format(n)
        got = (base.entities.get(entity_id, {}).get("attributes") or {}).get("friendly_name")
        if got != expected:
            print("ERROR: {} named '{}', expected '{}'".format(entity_id, got, expected))
            failed = True

    # The shared table itself must be untouched
    if "friendly_name" in GIVTCP_CONTROLS["charge_rate"][2]:
        print("ERROR: the friendly name was written back into the shared GIVTCP_CONTROLS table")
        failed = True

    if not failed:
        print("PASS: each inverter gets its own friendly name and the shared tables are untouched")
    return 1 if failed else 0


def test_every_control_and_sensor_has_a_friendly_name_defined(my_predbat=None):
    """
    GIVTCP_FRIENDLY_NAMES covers every key in GIVTCP_CONTROLS and GIVTCP_SENSORS.

    _attributes() looks the name up unconditionally, so a control or sensor added to either table
    without one raises KeyError mid-publish and takes that inverter's whole cycle down. Catching
    the omission here rather than at runtime is the point of this test.
    """
    failed = False
    missing = [key for key in list(GIVTCP_CONTROLS) + list(GIVTCP_SENSORS) if key not in GIVTCP_FRIENDLY_NAMES]
    if missing:
        print("ERROR: no friendly name defined for: {}".format(", ".join(sorted(missing))))
        failed = True

    stale = [key for key in GIVTCP_FRIENDLY_NAMES if key not in GIVTCP_CONTROLS and key not in GIVTCP_SENSORS]
    if stale:
        print("ERROR: friendly names defined for entities that are not published: {}".format(", ".join(sorted(stale))))
        failed = True

    if not failed:
        print("PASS: all {} controls and sensors have a friendly name".format(len(GIVTCP_FRIENDLY_NAMES)))
    return 1 if failed else 0


def test_energy_today_sensors_are_published_and_claimed(my_predbat=None):
    """
    The day's load/import/export/PV totals are published and auto-configured.

    Predbat's whole load model comes from load_today's history, so a GivTCP-only install that
    auto-configured everything else and left these four unset had no load data at all - the user
    still had to name the GivTCP HA integration's own sensors in apps.yaml by serial number.

    Read from the real captures rather than a hand-built blob, so the field names are pinned
    against what GivTCP actually reports on both versions.
    """
    failed = False
    for fixture in ("cases/rest_v2.json", "cases/rest_v3.json"):
        base, component = _rest_from_fixture(fixture)
        _mark_discovered(component)
        run_async(component.publish_data())
        _run_legacy(component)

        for key in ("load_today", "import_today", "export_today", "pv_today"):
            entity_id = "sensor.predbat_givtcp_0_" + key
            if entity_id not in base.entities:
                print("ERROR: {}: {} was not published".format(fixture, entity_id))
                failed = True
                continue
            state = base.entities[entity_id]["state"]
            if not isinstance(state, float) or state < 0:
                print("ERROR: {}: {} published {}, expected a kWh total".format(fixture, entity_id, state))
                failed = True
            attributes = base.entities[entity_id]["attributes"]
            # Without these Home Assistant records the entity as a plain number, and the history
            # Predbat reads back to build its load model is unusable
            if attributes.get("device_class") != "energy" or attributes.get("state_class") != "total_increasing" or attributes.get("unit_of_measurement") != "kWh":
                print("ERROR: {}: {} attributes {} are not a recordable energy total".format(fixture, entity_id, attributes))
                failed = True
            if base.args.get(key) != [entity_id]:
                print("ERROR: {}: {} auto-configured as {}".format(fixture, key, base.args.get(key)))
                failed = True

    if not failed:
        print("PASS: the day's energy totals are published and auto-configured on both versions")
    return 1 if failed else 0


def test_energy_today_keys_not_claimed_when_unreported(my_predbat=None):
    """
    A GivTCP with no Energy block leaves these four to the user's apps.yaml.

    Same rule as every other discovery key: claiming one that was never published points the arg at
    an entity that does not exist, and get_arg then returns its own default instead of the value the
    user configured - here, that would mean planning against no load history at all.
    """
    failed = False
    base, component = _make_component()
    _mark_discovered(component)
    blob = _rest_data_blob()
    blob.pop("Energy", None)
    component.rest[0].inverter.rest_data = blob

    run_async(component.publish_data())
    _run_legacy(component)

    for key in ("load_today", "import_today", "export_today", "pv_today"):
        if "sensor.predbat_givtcp_0_" + key in base.entities:
            print("ERROR: published {} for a GivTCP reporting no Energy block".format(key))
            failed = True
        if key in base.args:
            print("ERROR: claimed {} = {} for a GivTCP reporting no Energy block".format(key, base.args.get(key)))
            failed = True

    if not failed:
        print("PASS: the energy totals are left to apps.yaml when GivTCP does not report them")
    return 1 if failed else 0


def test_automatic_config_keeps_a_manually_configured_inverter(my_predbat=None):
    """
    Auto-config never shrinks the fleet below what apps.yaml asked for (#5029).

    A mixed fleet - a GivEnergy inverter on GivTCP REST plus a second inverter of another make
    driven some other way - is configured as num_inverters: 2 by hand. Only the GivTCP endpoint can
    ever answer discovery here, so writing the discovered count over num_inverters dropped the
    second inverter out of the fleet entirely, and overwriting every per-inverter list with just
    this component's own entities took its entity configuration with it. Predbat then planned and
    executed against half the battery, which is exactly what the reporter saw on v9.0.1 and not on
    v8.55.0, where no component touched num_inverters.

    The discovered inverters take the leading slots; everything past them is left as apps.yaml
    wrote it.
    """
    failed = False
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    # Endpoint 1 is the shipped template's placeholder URL - nothing answers there. Inverter 1 is
    # the user's second-make inverter, configured by hand.
    _mark_discovered(component, indices=[0])
    component.rest[0].inverter.rest_data = _rest_data_blob()
    apps_yaml = {
        "num_inverters": 2,
        "inverter_type": ["GE", "GS"],
        "soc_kw": ["sensor.givtcp_soc_kwh", "sensor.solis_battery_soc_kwh"],
        "charge_rate": ["number.givtcp_charge_rate", "number.solis_charge_rate"],
        "battery_scaling": 1.0,
    }
    base.args_from_apps_yaml = dict(apps_yaml)
    base.apps_yaml_override_warned = set()
    base.args.update(apps_yaml)

    run_async(component.publish_data())
    _run_legacy(component)

    if base.args.get("num_inverters") != 2:
        print("ERROR: num_inverters was shrunk to {} - the manually configured inverter is dropped from the fleet".format(base.args.get("num_inverters")))
        failed = True
    if base.args.get("inverter_type") != ["GE", "GS"]:
        print("ERROR: expected inverter_type ['GE', 'GS'], got {}".format(base.args.get("inverter_type")))
        failed = True
    # Slot 0 is this component's entity, slot 1 is left as the user wrote it
    if base.args.get("soc_kw") != ["sensor.predbat_givtcp_0_soc_kw", "sensor.solis_battery_soc_kwh"]:
        print("ERROR: expected soc_kw to keep the user's second entry, got {}".format(base.args.get("soc_kw")))
        failed = True
    if base.args.get("charge_rate") != ["number.predbat_givtcp_0_charge_rate", "number.solis_charge_rate"]:
        print("ERROR: expected charge_rate to keep the user's second entry, got {}".format(base.args.get("charge_rate")))
        failed = True
    # A scalar apps.yaml value applies to every inverter, so it fills the tail rather than vanishing
    # (battery_scaling is only claimed when every inverter reports a design capacity, so the tail
    # handling is checked directly rather than through a key this fixture may not claim)
    scaled = component._per_endpoint_values("battery_scaling", lambda n: "sensor.predbat_givtcp_{}_battery_dod_soh".format(n), 2)
    if scaled != ["sensor.predbat_givtcp_0_battery_dod_soh", 1.0]:
        print("ERROR: expected the user's scalar battery_scaling to fill the tail, got {}".format(scaled))
        failed = True

    if not failed:
        print("PASS: automatic_config leaves a manually configured inverter in the fleet")
    return 1 if failed else 0


def test_automatic_config_leaves_the_undiscovered_slot_untouched(my_predbat=None):
    """
    The slots past the discovered inverters keep whatever is already configured for them, whether
    that came from apps.yaml or from another component that ran first.

    "Leave it alone" has to mean the args a later get_arg() will actually read, not just the
    apps.yaml snapshot: with two vendor components in one fleet, the second one to run would
    otherwise wipe out what the first configured. Nothing is invented for a slot nobody has
    configured either - a made-up entity or type for an inverter this component knows nothing about
    is how the wrong inverter gets driven, and Inverter creates its own dummy entities for the keys
    that need one.
    """
    failed = False
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    _mark_discovered(component, indices=[0])
    component.rest[0].inverter.rest_data = _rest_data_blob()
    # num_inverters and inverter_type came from apps.yaml; charge_rate's second slot was written by
    # something else after apps.yaml was read, and soc_kw was never configured at all
    base.args_from_apps_yaml = {"num_inverters": 2, "inverter_type": ["GE", "GS"]}
    base.apps_yaml_override_warned = set()
    base.args.update({"num_inverters": 2, "inverter_type": ["GE", "GS"], "charge_rate": ["number.givtcp_charge_rate", "number.solis_charge_rate"]})

    run_async(component.publish_data())
    _run_legacy(component)

    if base.args.get("charge_rate") != ["number.predbat_givtcp_0_charge_rate", "number.solis_charge_rate"]:
        print("ERROR: expected the live args entry for inverter 1 to be kept, got {}".format(base.args.get("charge_rate")))
        failed = True
    # Nothing was configured for soc_kw past the discovered inverter, so nothing is invented for it
    if base.args.get("soc_kw") != ["sensor.predbat_givtcp_0_soc_kw"]:
        print("ERROR: expected soc_kw to stop at the discovered inverter, got {}".format(base.args.get("soc_kw")))
        failed = True

    if not failed:
        print("PASS: automatic_config leaves the undiscovered slots as they were configured")
    return 1 if failed else 0


def test_automatic_config_still_grows_the_fleet(my_predbat=None):
    """
    The floor only ever raises the fleet size - discovering more inverters than apps.yaml declares
    still configures them all.

    The shipped apps.yaml pairs num_inverters: 1 with a two-entry givtcp_rest list, so a genuine
    two-inverter GivTCP setup relies on auto-config raising the count; a floor that clamped the
    other way would leave the second inverter unconfigured.
    """
    failed = False
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    _mark_discovered(component)
    base.args_from_apps_yaml = {"num_inverters": 1}
    base.apps_yaml_override_warned = set()
    base.args["num_inverters"] = 1

    _run_legacy(component)

    if base.args.get("num_inverters") != 2:
        print("ERROR: expected num_inverters to grow to 2, got {}".format(base.args.get("num_inverters")))
        failed = True
    if base.args.get("inverter_type") != ["GE", "GE"]:
        print("ERROR: expected inverter_type ['GE', 'GE'], got {}".format(base.args.get("inverter_type")))
        failed = True
    if base.args.get("charge_rate") != ["number.predbat_givtcp_0_charge_rate", "number.predbat_givtcp_1_charge_rate"]:
        print("ERROR: expected both inverters to be configured, got {}".format(base.args.get("charge_rate")))
        failed = True

    if not failed:
        print("PASS: automatic_config still grows the fleet past the apps.yaml count")
    return 1 if failed else 0


def test_automatic_config_can_be_turned_off(my_predbat=None):
    """
    givtcp_automatic: False publishes the entities but leaves apps.yaml alone.

    Auto-discovery always wins over apps.yaml, so without an off switch a user who wants to name
    the entities themselves - or point one key somewhere else entirely - has no way to. The
    entities are still published, so their own apps.yaml can name them by hand.
    """
    failed = False
    base, component = _make_component()
    component.automatic = False
    _mark_discovered(component)
    component.rest[0].inverter.rest_data = _rest_data_blob()

    run_async(component.publish_data())
    run_async(component.automatic_config())

    if base.args:
        print("ERROR: automatic_config wrote {} with givtcp_automatic off".format(sorted(base.args)))
        failed = True
    # The entities are still there to be named by hand
    if "number.predbat_givtcp_0_charge_rate" not in base.entities:
        print("ERROR: entities were not published with givtcp_automatic off")
        failed = True

    # And with it on, the same fixture does configure, through the discovery coordinator
    base, component = _make_component(coordinator=True)
    _mark_discovered(component)
    component.rest[0].inverter.rest_data = _rest_data_blob()
    run_async(component.publish_data())
    run_async(component.automatic_config())
    if base.args.get("charge_rate") != ["number.predbat_givtcp_0_charge_rate"]:
        print("ERROR: default (on) did not auto-configure, got {}".format(base.args.get("charge_rate")))
        failed = True

    if not failed:
        print("PASS: givtcp_automatic gates auto-configuration without gating the entities")
    return 1 if failed else 0


def test_energy_today_keys_keep_the_users_own_sensors(my_predbat=None):
    """
    An apps.yaml entry for one of the day's energy totals wins over auto-configuration.

    These four are the only keys automatic_config() claims whose recorder HISTORY Predbat reads -
    minute_data_load()/minute_data_import_export() go back max_days_previous days. A user who was
    already naming the GivTCP HA integration's own sensors has months of that history; repointing
    them at a sensor this component only just created discards it, and Predbat plans against no
    load model until the days build back up. Everything else auto-config claims is read as a
    current value, so it keeps overwriting as before.

    Claimed per key, so naming one of the four by hand does not opt the other three out.
    """
    failed = False
    base, component = _rest_from_fixture("cases/rest_v3.json")
    _mark_discovered(component)
    # The user named their own load sensor in apps.yaml; the rest were left to Predbat
    base.args_from_apps_yaml = {"load_today": ["sensor.givtcp_load_energy_today_kwh"]}
    base.apps_yaml_override_warned = set()
    base.args["load_today"] = ["sensor.givtcp_load_energy_today_kwh"]

    run_async(component.publish_data())
    _run_legacy(component)

    if base.args.get("load_today") != ["sensor.givtcp_load_energy_today_kwh"]:
        print("ERROR: the user's own load_today sensor was replaced by {}".format(base.args.get("load_today")))
        failed = True

    # The entity is still published either way - only the apps.yaml pointing changes
    if "sensor.predbat_givtcp_0_load_today" not in base.entities:
        print("ERROR: load_today entity was not published when the user's own sensor was kept")
        failed = True

    # Per key: the three the user did not name are still auto-configured
    for key in ("import_today", "export_today", "pv_today"):
        if base.args.get(key) != ["sensor.predbat_givtcp_0_" + key]:
            print("ERROR: {} should still be auto-configured, got {}".format(key, base.args.get(key)))
            failed = True

    # Keys read as a current value rather than as history still overwrite as before
    if base.args.get("charge_rate") != ["number.predbat_givtcp_0_charge_rate"]:
        print("ERROR: charge_rate should still be auto-configured, got {}".format(base.args.get("charge_rate")))
        failed = True
    if base.args.get("soc_kw") != ["sensor.predbat_givtcp_0_soc_kw"]:
        print("ERROR: soc_kw should still be auto-configured, got {}".format(base.args.get("soc_kw")))
        failed = True

    if not failed:
        print("PASS: an explicit apps.yaml energy sensor is kept, per key, while everything else auto-configures")
    return 1 if failed else 0


def test_extra_energy_figures_are_published_but_not_claimed(my_predbat=None):
    """
    The battery flows and the lifetime counters are published, and deliberately not auto-configured.

    They come out of the same snapshot as the daily totals at no extra cost, and on a REST-only
    setup - GivTCP's own HA integration not installed - they are the only GivEnergy energy entities
    in Home Assistant, which is what its Energy Dashboard wants. Predbat itself has no apps.yaml key
    that consumes a lifetime total, so nothing points at them: claiming one would mean inventing a
    setting to hold it.
    """
    failed = False
    totals = ("battery_charge_today", "battery_discharge_today", "load_total", "import_total", "export_total", "pv_total", "battery_charge_total", "battery_discharge_total")

    for fixture in ("cases/rest_v2.json", "cases/rest_v3.json"):
        base, component = _rest_from_fixture(fixture)
        _mark_discovered(component)
        run_async(component.publish_data())
        _run_legacy(component)

        for key in totals:
            entity_id = "sensor.predbat_givtcp_0_" + key
            if entity_id not in base.entities:
                print("ERROR: {}: {} was not published".format(fixture, entity_id))
                failed = True
                continue
            state = base.entities[entity_id]["state"]
            if not isinstance(state, float) or state < 0:
                print("ERROR: {}: {} published {}, expected a kWh figure".format(fixture, entity_id, state))
                failed = True
            attributes = base.entities[entity_id]["attributes"]
            if attributes.get("device_class") != "energy" or attributes.get("state_class") != "total_increasing":
                print("ERROR: {}: {} attributes {} are not a recordable energy total".format(fixture, entity_id, attributes))
                failed = True
            if key in base.args:
                print("ERROR: {}: {} was auto-configured as {} - no apps.yaml key consumes a lifetime total".format(fixture, key, base.args.get(key)))
                failed = True

        # The daily and lifetime figures are different readings, not the same one published twice
        if base.entities["sensor.predbat_givtcp_0_load_total"]["state"] == base.entities["sensor.predbat_givtcp_0_load_today"]["state"]:
            print("ERROR: {}: load_total and load_today published the same value".format(fixture))
            failed = True

    if not failed:
        print("PASS: lifetime energy totals are published and left unclaimed")
    return 1 if failed else 0


def test_build_discovery_shape(my_predbat=None):
    """One record per discovered endpoint, with descriptors carrying the real per-device rate maximum."""
    base, component = _make_component(rest_urls=["http://a:6345"])
    component.rest[0].inverter.rest_data = _rest_data_blob()
    _mark_discovered(component)
    run_async(component.publish_data())
    report = component.build_discovery()
    assert report["automatic"] is True
    record = report["inverters"][0]
    assert record["device_id"].startswith("givtcp:")
    assert record["inverter_type"] == "GE"
    assert "battery" in record["functions"] and "solar" in record["functions"]
    charge_rate = record["entities"]["charge_rate"]
    assert charge_rate["domain"] == "number" and charge_rate["access"] == "rw"
    assert charge_rate["entity_id"] == "number.predbat_givtcp_0_charge_rate"
    assert charge_rate["step"] == 100
    soc_kw = record["entities"]["soc_kw"]
    assert soc_kw["access"] == "r" and soc_kw["unit"] == "kWh"
    print("PASS: GivTCP discovery record shape")
    return 0


def test_build_discovery_reports_hybrid_from_the_inverter_type(my_predbat=None):
    """
    The record's hybrid comes from GivTCP's readable Invertor_Type, by the same model rule as GE Cloud (utils.givenergy_model_is_hybrid).

    raw.invertor.model is a numeric code on GivTCP v3 ('2' on the captured system), so it is never read: an inverter
    reporting only that code has no known model and its record leaves hybrid out. GivTCP never writes the
    inverter_hybrid switch itself - discovery does, from these records.
    """
    cases = [
        ("Gen 1 Hybrid", None, True),
        ("Gen2 Hybrid", "2", True),
        ("Ac", None, False),
        ("AC", "2", False),
        ("All-in-One", None, False),
        # A gateway endpoint in front of AIOs: its own type says nothing about them
        ("Gateway", "2", "absent"),
        (None, "2", "absent"),
        ("", "2", "absent"),
    ]
    failed = False
    for invertor_type, raw_model, expected in cases:
        base, component = _make_component(rest_urls=["http://a:6345"])
        component.rest[0].inverter.rest_data = _typed_blob(invertor_type, raw_model)
        _mark_discovered(component)
        run_async(component.publish_data())
        record = validated_inverters(component.build_discovery())[0]
        got = record.get("hybrid", "absent")
        if got != expected:
            print("ERROR: Invertor_Type {!r} with raw model {!r} should report hybrid {}, got {}".format(invertor_type, raw_model, expected, got))
            failed = True
        if any("inverter_hybrid" in str(entity_id) for entity_id in base.entities):
            print("ERROR: GivTCP published an inverter_hybrid entity itself: {}".format(sorted(base.entities)))
            failed = True
    if not failed:
        print("PASS: GivTCP records report hybrid from Invertor_Type")
    return 1 if failed else 0


def test_build_discovery_uses_device_rate_max(my_predbat=None):
    """The descriptor carries the inverter's own maximum rate, not the generic 20kW ceiling."""
    base, component = _make_component(rest_urls=["http://a:6345"])
    component.rest[0].inverter.rest_data = _rest_data_blob()
    _mark_discovered(component)
    run_async(component.publish_data())
    component.rest[0].max_battery_rate = lambda: 3600
    assert component.build_discovery()["inverters"][0]["entities"]["charge_rate"]["max"] == 3600
    print("PASS: per-device rate maximum used")
    return 0


def test_build_discovery_only_discovered_endpoints(my_predbat=None):
    """A configured but unanswered endpoint produces no record - the shipped apps.yaml over-provisions givtcp_rest."""
    base, component = _make_component(rest_urls=["http://a:6345", "http://b:6345"])
    component.rest[0].inverter.rest_data = _rest_data_blob()
    _mark_discovered(component, indices=[0])
    run_async(component.publish_data())
    assert len(component.build_discovery()["inverters"]) == 1
    print("PASS: only discovered endpoints reported")
    return 0


def test_build_discovery_reports_regardless_of_automatic(my_predbat=None):
    """The catalogue describes hardware whether or not this component wired apps.yaml to it."""
    base, component = _make_component(rest_urls=["http://a:6345"], automatic=False)
    component.rest[0].inverter.rest_data = _rest_data_blob()
    _mark_discovered(component)
    run_async(component.publish_data())
    report = component.build_discovery()
    assert report["automatic"] is False
    assert len(report["inverters"]) == 1
    print("PASS: build_discovery reports with givtcp_automatic off")
    return 0


def test_build_discovery_falls_back_to_rest_api_without_a_serial(my_predbat=None):
    """No serial reported (the blob carries no raw.invertor block) falls back to the REST URL for device_id."""
    base, component = _make_component(rest_urls=["http://a:6345"])
    component.rest[0].inverter.rest_data = _rest_data_blob()
    _mark_discovered(component)
    run_async(component.publish_data())
    record = component.build_discovery()["inverters"][0]
    assert record["device_id"] == "givtcp:http://a:6345"
    assert record["hardware_ids"] == {"rest_url": "http://a:6345"}, record["hardware_ids"]
    print("PASS: device_id falls back to the REST URL without a serial")
    return 0


def test_build_discovery_flags_follow_the_same_probes_as_automatic_config(my_predbat=None):
    """rest_v3 and reports_soh are flags now, set per device from the same probes automatic_config() gates on; capabilities is the constant either way."""
    base, component = _make_component(rest_urls=["http://a:6345"])
    component.rest[0].inverter.rest_data = _rest_data_blob(version="2.4.0")
    _mark_discovered(component)
    run_async(component.publish_data())
    v2_record = component.build_discovery()["inverters"][0]
    assert "rest_v3" not in v2_record.get("flags", [])
    assert v2_record["capabilities"] == GIVTCP_CAPABILITIES
    for name in ("pause_mode", "pause_start_time", "pause_end_time", "discharge_target_soc"):
        assert name not in v2_record["entities"], "{} is v3 only".format(name)

    component.rest[0].inverter.rest_data = _rest_data_blob(version="3.0.4")
    run_async(component.publish_data())
    v3_record = component.build_discovery()["inverters"][0]
    assert "rest_v3" in v3_record["flags"]
    assert v3_record["capabilities"] == GIVTCP_CAPABILITIES
    for name in ("pause_mode", "pause_start_time", "pause_end_time", "discharge_target_soc"):
        assert v3_record["entities"][name]["access"] == "rw", "{} should be an rw control on v3".format(name)
    print("PASS: rest_v3 is a flag, and the v3-only controls are entities")
    return 0


def test_build_discovery_capabilities_are_the_constant_even_without_probes(my_predbat=None):
    """
    A device none of the probes applies to still states all seven capabilities; only its empty flags container is omitted.

    capabilities describes the GE inverter's behaviour (its INVERTER_DEF row), not what GivTCP
    reported this poll, so it no longer shrinks to nothing on a v2 GivTCP with no battery module
    details and no Enable_Charge_Target register. The flags container is still omitted when empty,
    raw and in the catalogue.
    """
    from coordinator import validate_report

    base, component = _make_component(rest_urls=["http://a:6345"])
    component.rest[0].inverter.rest_data = _rest_data_blob(version="2.4.0", charge_target_enable=None)
    _mark_discovered(component)
    run_async(component.publish_data())
    rest = component.rest[0]
    assert not rest.rest_v3 and rest.battery_soh() is None and rest.charge_target_enabled is None, "the fixture must leave every probe false"

    report = component.build_discovery()
    record = report["inverters"][0]
    assert record["capabilities"] == GIVTCP_CAPABILITIES, record.get("capabilities")
    assert "flags" not in record, "an empty flags list is omitted from the raw record, got {}".format(record.get("flags"))
    assert "charge_limit_enable" not in record["entities"], "no Enable_Charge_Target register, no charge_limit_enable entity"

    cleaned = validate_report(report, "givtcp", print)["inverters"][0]
    assert cleaned["capabilities"] == GIVTCP_CAPABILITIES
    assert "flags" not in cleaned
    print("PASS: capabilities always carries the seven keys; empty flags omitted, raw and in the catalogue")
    return 0


def test_build_discovery_entities_omit_what_v2_never_publishes(my_predbat=None):
    """
    The catalogue never lists an entity as present when publish_data() did not actually create it.

    v2 GivTCP has no /setBatteryPauseMode or /setDischargeTarget endpoint, so publish_data()
    withholds pause_mode/pause_start_time/pause_end_time and discharge_target_soc entirely on a v2
    capture - listing them in the catalogue as live rw controls would tell a maintainer reading a
    v2 user's debug dump that an entity exists which Home Assistant has never seen.
    """
    base, component = _rest_from_fixture("cases/rest_v2.json")
    _mark_discovered(component)
    run_async(component.publish_data())
    entities = component.build_discovery()["inverters"][0]["entities"]
    for name in ("pause_mode", "pause_start_time", "pause_end_time", "discharge_target_soc"):
        assert name not in entities, "{} should be absent on v2, got a descriptor".format(name)
    # Entities v2 does publish are still there - this isn't just an empty entities dict
    assert "charge_rate" in entities
    assert "soc_kw" in entities
    print("PASS: v2 catalogue omits entities publish_data() never created")
    return 0


def test_build_discovery_entities_include_what_v3_actually_publishes(my_predbat=None):
    """The v3 counterpart of the omission test above: a fleet with full register support does report these."""
    base, component = _rest_from_fixture("cases/rest_v3.json", invertor_type=SUPPORTED_DISCHARGE_TARGET_TYPE)
    _mark_discovered(component)
    run_async(component.publish_data())
    entities = component.build_discovery()["inverters"][0]["entities"]
    for name in ("pause_mode", "pause_start_time", "pause_end_time", "discharge_target_soc"):
        assert name in entities, "{} should be present on this fully-featured v3 capture".format(name)
    print("PASS: v3 catalogue includes entities publish_data() actually published")
    return 0


def test_build_discovery_round_trips_through_the_coordinator(my_predbat=None):
    """
    Feeding build_discovery() through the real Coordinator keeps every field it was meant to carry.

    Uses the real rest_v3.json capture (not the synthetic _rest_data_blob(), which carries no
    "raw" block) specifically so hardware_ids/info/ratings are populated with real values here -
    a reporter whose values are quietly discarded looks fine against a blob too thin to exercise
    those containers at all, and would only show an empty catalogue in production.
    """
    from coordinator import Coordinator

    base, component = _rest_from_fixture("cases/rest_v3.json")
    _mark_discovered(component)
    run_async(component.publish_data())
    report = component.build_discovery()
    original = report["inverters"][0]

    coordinator = Coordinator(MockBase())
    coordinator.report("givtcp", report)
    record = coordinator.reports["givtcp"]["inverters"][0]

    # Nothing intended for a typed container was silently dropped by validation.
    assert record["device_id"] == original["device_id"] == "givtcp:EA2303G082"
    assert record["inverter_type"] == "GE"
    assert record["composition"] == "direct"
    assert set(record["functions"]) == {"solar", "battery"}
    assert record["capabilities"] == original["capabilities"] == GIVTCP_CAPABILITIES
    assert set(record["flags"]) == set(original["flags"]) == {"rest_v3", "reports_soh"}
    assert record["hardware_ids"]["serial"] == "EA2303G082" and set(record["hardware_ids"]) == {"serial", "rest_url"}, record["hardware_ids"]
    assert record["info"]["model"] == "Gen2 Hybrid"
    assert record["info"]["firmware"] == "D0.913-A0.913"
    assert record["ratings"] == {"soc_max": 9.52, "battery_rate_max": 3600, "inverter_limit": 3600, "export_limit": 6000}
    assert "battery_kwh" not in record["ratings"] and "max_charge_w" not in record["ratings"]
    assert len(record["entities"]) == len(original["entities"])
    for name, descriptor in original["entities"].items():
        assert record["entities"][name]["entity_id"] == descriptor["entity_id"]
    # The 1440-entry time-of-day option list is recorded as a format, never truncated by the
    # catalogue's MAX_OPTIONS cap.
    assert record["entities"]["charge_start_time"]["format"] == "HH:MM:SS"
    assert "options" not in record["entities"]["charge_start_time"]
    print("PASS: build_discovery() round-trips through the real Coordinator with nothing dropped")
    return 0


def _v3_capture_record(invertor_type=SUPPORTED_DISCHARGE_TARGET_TYPE):
    """The real rest_v3.json capture (relabelled as invertor_type, or as recorded with None) published by a component, and the one validated inverter record build_discovery() makes of it."""
    base, component = _rest_from_fixture("cases/rest_v3.json", invertor_type=invertor_type)
    _mark_discovered(component)
    run_async(component.publish_data())
    records = validated_inverters(component.build_discovery())
    assert len(records) == 1, records
    return component, records[0]


def test_build_discovery_record_rebuilds_the_ge_row(my_predbat=None):
    """
    Completeness: the record alone rebuilds INVERTER_DEF["GE"], with clock_time_format the one named exception.

    Spec D13: GivTCP publishes Invertor_Time as ISO 8601 with an offset ("2024-12-30T13:07:22+00:00"
    in both captures), so the inverter_time descriptor states that format. The GE row keeps
    "%H:%M:%S" because it also serves installs that do not use this component, where it is the
    last-resort parse.
    """
    component, record = _v3_capture_record()
    assert record["entities"]["inverter_time"]["format"] == GIVTCP_INVERTER_TIME_FORMAT == "%Y-%m-%dT%H:%M:%S%z"
    assert_definition_complete(record, GivTCPComponent.WRITE_AND_POLL_SLEEP, except_fields=("clock_time_format",))
    print("PASS: GivTCP record rebuilds the GE row")
    return 0


def test_build_discovery_record_agrees_with_automatic_config(my_predbat=None):
    """Agreement: every setting automatic_config() binds for the device is in the record, bound to the same entity."""
    component, record = _v3_capture_record()
    captured = _capture_legacy(component)
    # automatic_config() still claims it, but the GE row dummies it (has_discharge_enable_time False)
    assert "scheduled_discharge_enable" in captured and "scheduled_discharge_enable" not in record["entities"]
    assert_record_agrees(record, captured, index=0)
    assert_record_binds_nothing_extra(record, captured, index=0)
    print("PASS: GivTCP record agrees with automatic_config()")
    return 0


def test_build_discovery_two_inverters_get_their_own_entities(my_predbat=None):
    """Two discovered endpoints give two records whose entity ids differ, each agreeing with automatic_config() at its own index."""
    base, component = _make_component(rest_urls=["http://a:6345", "http://b:6345"])
    for rest in component.rest:
        rest.inverter.rest_data = _rest_data_blob(version="3.0.4")
    _mark_discovered(component)
    run_async(component.publish_data())
    records = validated_inverters(component.build_discovery())
    assert len(records) == 2, records
    first, second = records[0]["entities"], records[1]["entities"]
    assert first and set(first) == set(second), (sorted(first), sorted(second))
    for name in first:
        assert first[name]["entity_id"] != second[name]["entity_id"], name
    captured = _capture_legacy(component)
    for index, record in enumerate(records):
        assert_record_agrees(record, captured, index=index)
        assert_record_binds_nothing_extra(record, captured, index=index)
    print("PASS: two inverters, two records, distinct entity ids")
    return 0


def test_build_discovery_entities_are_only_what_automatic_config_binds(my_predbat=None):
    """
    Published sensors automatic_config() does not bind stay out of entities, keyed as they are by Predbat setting name.

    soc_percent matters most: Inverter prefers soc_percent over soc_kw when both are set, and GivTCP
    binds soc_kw deliberately for its precision (see GIVTCP_AUTO_CONFIG_KEYS), so a coordinator
    that bound every entity in the record would lose it. battery_scaling is bound to the combined
    depth-of-discharge x health sensor, as automatic_config() binds it.
    """
    component, record = _v3_capture_record()
    entities = record["entities"]
    for name in ("soc_percent", "battery_rate_max", "battery_soh", "battery_dod", "battery_dod_soh", "load_total", "battery_charge_today", "givtcp_version", "serial_number", "scheduled_discharge_enable"):
        assert name not in entities, "{} is published but not bound by automatic_config()".format(name)
    assert entities["battery_scaling"] == {"entity_id": "sensor.predbat_givtcp_0_battery_dod_soh", "domain": "sensor", "access": "r"}, entities["battery_scaling"]
    assert entities["soc_kw"]["access"] == "r" and entities["charge_limit_enable"]["access"] == "rw"
    assert entities["inverter_mode"]["domain"] == "select" and entities["charge_start_time"]["domain"] == "select"
    print("PASS: entities hold only what automatic_config() binds")
    return 0


def test_build_discovery_power_ignore_keeps_the_power_entities(my_predbat=None):
    """
    Spec D11: givtcp_rest_power_ignore is the user's opt-out, not a fact about the device.

    automatic_config() leaves the power and voltage keys to the user's apps.yaml, but the record
    still describes the device's power sensors; piece 3's coordinator applies the opt-out.
    """
    power_keys = ("battery_power", "pv_power", "grid_power", "load_power", "battery_voltage")
    base, component = _rest_from_fixture("cases/rest_v3.json", invertor_type=SUPPORTED_DISCHARGE_TARGET_TYPE)
    base.args["givtcp_rest_power_ignore"] = True
    _mark_discovered(component)
    run_async(component.publish_data())
    record = validated_inverters(component.build_discovery())[0]
    for name in power_keys:
        assert record["entities"][name]["entity_id"] == "sensor.predbat_givtcp_0_{}".format(name), name
    captured = _capture_legacy(component)
    assert not any(name in captured for name in power_keys), sorted(captured)
    assert_record_agrees(record, captured, index=0)
    assert_record_binds_nothing_extra(record, captured, index=0, allowed_extra=power_keys)
    print("PASS: power_ignore leaves the power entities in the record")
    return 0


def test_build_discovery_mixed_fleet_is_described_per_device(my_predbat=None):
    """
    Spec D10: a v3 inverter's record carries its pause and export-target controls even when a v2 neighbour withholds them fleet-wide.

    automatic_config() claims those keys only when every discovered inverter is v3, so on a v3 + v2
    fleet it binds none of them. The v3 record still lists them (allowed as extra), and the v2
    record - which has none - binds nothing automatic_config() did not.
    """
    v3_only = ("pause_mode", "pause_start_time", "pause_end_time", "discharge_target_soc")
    base, component = _make_component(rest_urls=["http://a:6345", "http://b:6345"])
    component.rest[0].inverter.rest_data = _rest_data_blob(version="3.0.4")
    component.rest[1].inverter.rest_data = _rest_data_blob(version="2.4.0")
    _mark_discovered(component)
    run_async(component.publish_data())
    v3_record, v2_record = validated_inverters(component.build_discovery())
    captured = _capture_legacy(component)
    assert not any(name in captured for name in v3_only), sorted(captured)
    for name in v3_only:
        assert v3_record["entities"][name]["entity_id"] == "{}.predbat_givtcp_0_{}".format(GIVTCP_CONTROLS[name][0], name), name
        assert name not in v2_record["entities"], name
    assert "rest_v3" in v3_record["flags"] and "rest_v3" not in v2_record.get("flags", [])
    assert_record_agrees(v3_record, captured, index=0)
    assert_record_agrees(v2_record, captured, index=1)
    assert_record_binds_nothing_extra(v3_record, captured, index=0, allowed_extra=v3_only)
    assert_record_binds_nothing_extra(v2_record, captured, index=1)
    print("PASS: mixed v3/v2 fleet described per device")
    return 0


def test_build_discovery_soc_max_rating_only_when_givtcp_reports_it(my_predbat=None):
    """
    Spec D14: soc_max is a rating only when GivTCP reports Battery_Capacity_kWh itself.

    Without it, publish_data() falls back to the nominal Ah scaled by an assumed 51.2V pack voltage
    (GivTCPRest.nominal_capacity()). That figure is Predbat's derivation, not the device's, so the
    record keeps the soc_max entity binding but gives no soc_max rating.
    """
    base, component = _make_component()
    blob = _rest_data_blob()
    blob["raw"] = {"invertor": {"battery_nominal_capacity": 186}}
    component.rest[0].inverter.rest_data = blob
    _mark_discovered(component)
    run_async(component.publish_data())
    assert component.rest[0].battery_capacity_kwh() is None
    assert base.entities["sensor.predbat_givtcp_0_soc_max"]["state"] == 186 / 19.53125, "the derived capacity is still published"
    record = validated_inverters(component.build_discovery())[0]
    assert record["entities"]["soc_max"]["entity_id"] == "sensor.predbat_givtcp_0_soc_max"
    assert "soc_max" not in record.get("ratings", {}), record.get("ratings")
    assert_record_agrees(record, _capture_legacy(component), index=0)

    blob["Invertor_Details"] = {"Battery_Capacity_kWh": 9.52}
    run_async(component.publish_data())
    assert validated_inverters(component.build_discovery())[0]["ratings"]["soc_max"] == 9.52
    print("PASS: soc_max rating only from GivTCP's own Battery_Capacity_kWh")
    return 0


def test_givtcp_write_and_poll_sleep_matches_the_ge_row(my_predbat=None):
    """The component owns its write/poll timing: 10s, the GE row's figure, not ComponentBase's 2."""
    assert GivTCPComponent.WRITE_AND_POLL_SLEEP == 10
    print("PASS: GivTCP write_and_poll_sleep is 10")
    return 0


def test_report_discovery_failure_does_not_degrade_component_health(my_predbat=None):
    """
    A bug in build_discovery() must not propagate out of run() or withhold the success timestamp.

    An observer must never be able to degrade the health of the thing it observes: without the
    guard in run(), an exception here would skip update_success_timestamp() below it and retry -
    failing identically - every single cycle, eventually pushing an otherwise-healthy component
    towards unhealthy over a bug in a side-channel report. self._discovery_report is deliberately left
    unset on failure so the next cycle still retries, exactly as it would without the guard. This
    also proves the failure never reaches base.had_errors: that flag makes update_pred() skip
    record_status() and suppress the run notification, so a bug in this purely observational side
    channel must be visible only in the log, never by changing Predbat's own reported status.
    """
    base, component = _make_component()
    component.rest[0].read_data = AsyncMock(return_value=_rest_data_blob())
    component.build_discovery = MagicMock(side_effect=Exception("boom"))

    result = run_async(component.run(seconds=0, first=True))

    assert result is True, "a discovery-reporting bug must not fail the whole run() call"
    assert component._discovery_report is None, "a failed report must not be marked as reported"
    assert component.last_updated_time() is not None, "the success timestamp must still be recorded"
    assert getattr(base, "had_errors", False) is False, "a discovery-reporting bug must not degrade Predbat's own status - see update_pred()'s had_errors branch"

    # Once the bug is fixed, the very next cycle retries and succeeds - nothing was permanently lost
    del component.build_discovery
    run_async(component.run(seconds=1, first=False))
    assert component._discovery_report is not None, "the retried report should now succeed"
    assert [record["device_id"] for record in component._discovery_report["inverters"]] == ["givtcp:http://givtcp:6345"], component._discovery_report["inverters"]
    print("PASS: a build_discovery() failure is contained and retried, not left to degrade the component")
    return 0


def test_rediscovered_inverter_is_reported_only_once_its_entities_exist(my_predbat=None):
    """
    A rediscovered inverter's report is deferred a cycle, until publish_data() has actually
    published its entities - not emitted empty, and marked reported, on the very cycle
    rediscover() adds it to self.discovered.

    rediscover() appends the newly-found index to self.discovered without publishing anything for
    it - publish_data() already ran that same cycle, over self.discovered as it stood at the TOP of
    the cycle, before the new index existed in it. The report block in run() is positioned BEFORE
    "if rediscover:" for exactly this reason: on the rediscovery cycle the report it builds still
    equals self._discovery_report (self.discovered hasn't grown yet) and is a no-op, and the NEXT
    cycle's poll republishes the now-grown fleet - including the rediscovered inverter's real
    entities - before the report block runs again. Drives an actual run() cycle through rediscovery
    rather than calling build_discovery() directly, since that ordering is exactly what a direct
    call sidesteps.
    """
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    component.rest[0].read_data = AsyncMock(return_value=_rest_data_blob())
    component.rest[1].read_data = AsyncMock(return_value=None)

    reports = []
    component.report_discovery = lambda report: reports.append(report)

    run_async(component.run(seconds=0, first=True))
    assert len(reports) == 1, f"Expected the startup report, got {len(reports)}"
    assert len(component._discovery_report["inverters"]) == 1

    # inverter 1 comes back, and the hourly re-probe finds it
    component.rest[1].read_data = AsyncMock(return_value=_rest_data_blob())
    run_async(component.run(seconds=GIVTCP_REDISCOVER_SECONDS, first=False))

    assert component.discovered == [0, 1], f"Expected both endpoints discovered, got {component.discovered}"
    # The rediscovery cycle itself must not have reported anything new: reporting here, before
    # publish_data() has published inverter 1's entities, would emit an empty entity map for it.
    assert len(reports) == 1, "The rediscovery cycle itself must not report yet - inverter 1 has no published entities until next cycle's poll"
    assert len(component._discovery_report["inverters"]) == 1, f"Expected the report to stay deferred this cycle, got {component._discovery_report['inverters']}"

    # The following cycle republishes the grown fleet before the report block runs again
    run_async(component.run(seconds=GIVTCP_REDISCOVER_SECONDS + GIVTCP_POLL_SECONDS, first=False))
    assert len(reports) == 2, "Expected the deferred report to fire once inverter 1's entities exist"
    assert len(component._discovery_report["inverters"]) == 2
    rediscovered_entities = reports[-1]["inverters"][1]["entities"]
    assert rediscovered_entities, "The rediscovered inverter's report must have a populated entity map, not an empty one"
    assert "charge_rate" in rediscovered_entities
    print("PASS: a rediscovered inverter's report is deferred until its entities actually exist, never emitted empty")
    return 0


def test_a_partial_first_report_is_replaced_once_the_inverter_fills_it_in(my_predbat=None):
    """
    A report filed before the inverter had reported its serial must be replaced once it arrives.

    The report marker used to be the discovered INDEX list, which does not move when an endpoint's
    later polls fill in facts its first answer lacked - a serial, a firmware or GivTCP version, or
    any conditional capability. An endpoint that answered before GivTCP had decoded its inverter
    registers therefore had its URL-derived device_id and missing hardware_ids frozen into the
    catalogue for the life of the process, which is exactly the identity a dump is read for.
    Comparing the built report itself is what lets the complete one replace it.

    Also pins the other half: a cycle where nothing moved must NOT re-file, or every GivTCP
    installation would churn the catalogue once a minute forever.
    """
    base, component = _make_component(rest_urls=["http://givtcp0:6345"])
    blob = _rest_data_blob()
    component.rest[0].read_data = AsyncMock(return_value=blob)

    reports = []
    component.report_discovery = lambda report: reports.append(report)

    run_async(component.run(seconds=0, first=True))
    assert len(reports) == 1, f"Expected the startup report, got {len(reports)}"
    assert reports[0]["inverters"][0]["device_id"] == "givtcp:http://givtcp0:6345", "a first answer with no serial falls back to the URL"
    assert reports[0]["inverters"][0]["hardware_ids"] == {"rest_url": "http://givtcp0:6345"}, reports[0]["inverters"][0]

    # Nothing has changed - the next poll must not re-file the same report
    run_async(component.run(seconds=GIVTCP_POLL_SECONDS, first=False))
    assert len(reports) == 1, f"An unchanged report must not be re-filed, got {len(reports)}"

    # GivTCP now reports the inverter's identity registers
    identified = _rest_data_blob()
    identified["raw"] = {"invertor": {"serial_number": "CE1234G567"}}
    component.rest[0].read_data = AsyncMock(return_value=identified)
    run_async(component.run(seconds=GIVTCP_POLL_SECONDS * 2, first=False))

    assert len(reports) == 2, "the completed report must replace the partial one, not be suppressed by an unchanged index list"
    assert reports[-1]["inverters"][0]["device_id"] == "givtcp:CE1234G567"
    assert reports[-1]["inverters"][0]["hardware_ids"] == {"serial": "CE1234G567", "rest_url": "http://givtcp0:6345"}, reports[-1]["inverters"][0]
    print("PASS: a partial first report is replaced once the inverter reports its serial")
    return 0


def _details_warnings(messages):
    """Log lines from one publish pass that report an unidentifiable inverter details block."""
    return [message for message in messages if "identifiable inverter details" in message]


def _watch_logs(base, component):
    """Collect component and REST-client log lines into one list."""
    messages = _capture_logs(component)
    # GivTCPRest logs through base.log, which was copied onto the component at init, so
    # replacing only component.log would miss a warning that had been left in the reader.
    base.log = component.log
    return messages


def test_recovered_details_publish_without_a_missing_details_warning(my_predbat=None):
    """
    A v3 capture whose raw serial is null, missing or unmatched still publishes the details block.

    The block keeps its Invertor_Serial_Number, so clock and capacity recover without a
    missing-details warning. Reader calls around the publish must not add further warnings.
    """
    for label in ("null", "missing", "unmatched"):
        base, component = _rest_from_fixture("cases/rest_v3.json")
        invertor = component.rest[0].inverter.rest_data["raw"]["invertor"]
        if label == "null":
            invertor["serial_number"] = None
        elif label == "missing":
            del invertor["serial_number"]
        else:
            invertor["serial_number"] = "ZZ9999"
        rest = component.rest[0]
        assert rest.inverter_time() == "2024-12-30T13:07:22+00:00", label
        assert rest.battery_capacity_kwh() == 9.52, label

        messages = _watch_logs(base, component)
        rest.battery_capacity_kwh()
        rest.inverter_time()
        rest.max_battery_rate()
        rest.inverter_type()
        rest.max_inverter_rate()
        run_async(component.publish_data())

        assert _details_warnings(messages) == [], f"{label} publish warned {_details_warnings(messages)}"
        assert base.entities["sensor.predbat_givtcp_0_inverter_time"]["state"] == "2024-12-30T13:07:22+00:00", label
        assert base.entities["sensor.predbat_givtcp_0_soc_max"]["state"] == 9.52, label
        assert "inverter_time" in component.published_discovery[0], label
    print("PASS: a recovered details block publishes clock and capacity with no warning")
    return 0


def test_unresolved_details_clear_a_stale_clock(my_predbat=None):
    """
    A non-empty snapshot with no identifiable details must not keep the previous inverter clock.

    The warning is once per endpoint per publish pass, however many readers run. The other
    endpoint keeps publishing its own clock. A later good snapshot restores the cleared clock.
    An absent snapshot publishes nothing, so it leaves the current clock where it is.
    """
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    good0 = _rest_data_blob(version="3.0.4")
    good0["Invertor_Details"] = {"Invertor_Serial_Number": "EA1", "Invertor_Time": "2024-12-30T13:07:22+00:00", "Battery_Capacity_kWh": 9.52}
    good1 = _rest_data_blob(version="3.0.4")
    good1["Invertor_Details"] = {"Invertor_Serial_Number": "EA2", "Invertor_Time": "2024-12-30T14:08:23+00:00", "Battery_Capacity_kWh": 8.0}
    component.rest[0].inverter.rest_data = good0
    component.rest[1].inverter.rest_data = good1
    run_async(component.publish_data())
    assert base.entities["sensor.predbat_givtcp_0_inverter_time"]["state"] == "2024-12-30T13:07:22+00:00"
    assert base.entities["sensor.predbat_givtcp_1_inverter_time"]["state"] == "2024-12-30T14:08:23+00:00"

    component.rest[0].inverter.rest_data = _rest_data_blob(version="3.0.4")
    messages = _watch_logs(base, component)
    rest = component.rest[0]
    rest.battery_capacity_kwh()
    rest.inverter_time()
    rest.max_battery_rate()
    rest.inverter_type()
    rest.max_inverter_rate()
    rest.inverter_details()
    run_async(component.publish_data())

    warnings = _details_warnings(messages)
    assert len(warnings) == 1, f"expected one missing-details warning, got {warnings}"
    assert "inverter 0" in warnings[0] and "http://givtcp0:6345" in warnings[0], warnings[0]
    assert base.entities["sensor.predbat_givtcp_0_inverter_time"]["state"] == "unavailable"
    assert "inverter_time" in component.published_discovery[0]
    assert base.entities["sensor.predbat_givtcp_1_inverter_time"]["state"] == "2024-12-30T14:08:23+00:00"

    component.rest[0].inverter.rest_data = good0
    messages = _watch_logs(base, component)
    run_async(component.publish_data())
    assert base.entities["sensor.predbat_givtcp_0_inverter_time"]["state"] == "2024-12-30T13:07:22+00:00"
    assert _details_warnings(messages) == [], f"a recovered clock warned {_details_warnings(messages)}"

    component.rest[0].inverter.rest_data = None
    messages = _watch_logs(base, component)
    run_async(component.publish_data())
    assert base.entities["sensor.predbat_givtcp_0_inverter_time"]["state"] == "2024-12-30T13:07:22+00:00"
    assert _details_warnings(messages) == [], f"an absent snapshot warned {_details_warnings(messages)}"
    assert base.entities["sensor.predbat_givtcp_1_inverter_time"]["state"] == "2024-12-30T14:08:23+00:00"
    print("PASS: unresolved details clear a stale clock once, and a later snapshot restores it")
    return 0


def test_unresolved_details_do_not_discover_inverter_time(my_predbat=None):
    """
    An endpoint that has never reported a clock must not gain one from an unavailable placeholder.

    published_discovery is what automatic_config claims from. Publishing nothing, or publishing
    unavailable without recording the key, leaves the user's own inverter_time config in place.
    """
    base, component = _make_component()
    _mark_discovered(component)
    component.rest[0].inverter.rest_data = _rest_data_blob()
    messages = _watch_logs(base, component)
    rest = component.rest[0]
    rest.inverter_details()
    rest.inverter_time()
    rest.battery_capacity_kwh()
    run_async(component.publish_data())

    assert "sensor.predbat_givtcp_0_inverter_time" not in base.entities
    assert "inverter_time" not in component.published_discovery.get(0, set())
    warnings = _details_warnings(messages)
    assert len(warnings) == 1, f"expected one missing-details warning, got {warnings}"
    assert "inverter 0" in warnings[0] and "http://givtcp:6345" in warnings[0], warnings[0]

    run_async(component.automatic_config())
    assert "inverter_time" not in base.args, f"inverter_time must not be claimed, got {base.args.get('inverter_time')}"
    print("PASS: unresolved details do not discover an inverter clock")
    return 0


def _clock_warnings(messages):
    """Log lines from one publish pass that report a details block with no usable clock."""
    return [message for message in messages if "no usable Invertor_Time" in message]


def test_resolved_details_without_a_clock_clear_a_stale_clock(my_predbat=None):
    """
    A details block that resolves but has no usable Invertor_Time must not keep the previous clock.

    Covers an absent and a null Invertor_Time on the named block. The warning names the missing
    clock rather than missing details, once per pass. An endpoint that never reported a clock
    publishes nothing and gains no inverter_time discovery from the placeholder.
    """
    for label in ("absent", "null"):
        base, component = _make_component()
        good = _rest_data_blob(version="3.0.4")
        good["Invertor_Details"] = {"Invertor_Serial_Number": "EA1", "Invertor_Time": "2024-12-30T13:07:22+00:00", "Battery_Capacity_kWh": 9.52}
        component.rest[0].inverter.rest_data = good
        run_async(component.publish_data())
        assert base.entities["sensor.predbat_givtcp_0_inverter_time"]["state"] == "2024-12-30T13:07:22+00:00", label

        no_clock = _rest_data_blob(version="3.0.4")
        no_clock["Invertor_Details"] = {"Invertor_Serial_Number": "EA1", "Battery_Capacity_kWh": 9.52}
        if label == "null":
            no_clock["Invertor_Details"]["Invertor_Time"] = None
        component.rest[0].inverter.rest_data = no_clock
        messages = _watch_logs(base, component)
        run_async(component.publish_data())

        assert base.entities["sensor.predbat_givtcp_0_inverter_time"]["state"] == "unavailable", label
        assert base.entities["sensor.predbat_givtcp_0_soc_max"]["state"] == 9.52, label
        assert _details_warnings(messages) == [], f"{label} reported missing details {_details_warnings(messages)}"
        warnings = _clock_warnings(messages)
        assert len(warnings) == 1, f"{label}: expected one missing-clock warning, got {warnings}"
        assert "inverter 0" in warnings[0] and "http://givtcp:6345" in warnings[0], warnings[0]

        component.rest[0].inverter.rest_data = good
        run_async(component.publish_data())
        assert base.entities["sensor.predbat_givtcp_0_inverter_time"]["state"] == "2024-12-30T13:07:22+00:00", label

    base, component = _make_component()
    _mark_discovered(component)
    no_clock = _rest_data_blob(version="3.0.4")
    no_clock["Invertor_Details"] = {"Invertor_Serial_Number": "EA1", "Battery_Capacity_kWh": 9.52}
    component.rest[0].inverter.rest_data = no_clock
    run_async(component.publish_data())
    assert "sensor.predbat_givtcp_0_inverter_time" not in base.entities
    assert "inverter_time" not in component.published_discovery.get(0, set())
    print("PASS: a resolved details block with no clock clears a stale clock")
    return 0


def _export_limit_fixture(export_limit=6000):
    """A component holding the real v3 capture, with its inverter block's Export_Limit set (or removed when None)."""
    base, component = _rest_from_fixture("cases/rest_v3.json")
    block = component.rest[0].inverter.rest_data["EA2303G082"]
    if export_limit is None:
        block.pop("Export_Limit", None)
    else:
        block["Export_Limit"] = export_limit
    _mark_discovered(component)
    return base, component


def test_export_limit_sensor_is_published(my_predbat=None):
    """GivTCP's Export_Limit (holding register 26) is published as a power sensor in W."""
    base, component = _export_limit_fixture(3680)
    run_async(component.publish_data())

    entity_id = "sensor.predbat_givtcp_0_export_limit"
    assert entity_id in base.entities, "export_limit sensor was not published"
    assert base.entities[entity_id]["state"] == 3680, f"expected 3680, got {base.entities[entity_id]['state']}"
    attrs = base.entities[entity_id]["attributes"]
    assert attrs.get("unit_of_measurement") == "W", attrs
    assert attrs.get("device_class") == "power", attrs
    print("PASS: export_limit sensor is published from GivTCP's Export_Limit")
    return 0


def test_export_limit_zero_is_not_a_limit(my_predbat=None):
    """
    An Export_Limit of 0 is published as no limit (EXPORT_LIMIT_DEFAULT_W), not as a zero-export site (#6819).

    An inverter reading 0 in register 26 was seen exporting 2 kW. Predbat reads an export_limit of 0
    as "no export", so claiming the 0 planned every day as if the site could never export. The
    sensor stays published and claimed, as the gateway does for the hub's 0, so an entity left
    reading 0 by an older release is overwritten and a mixed fleet keeps its claim. The log says
    once how to declare a real zero-export site, and the discovery ratings leave the limit out.
    """
    base, component = _export_limit_fixture(0)
    base.args_from_apps_yaml = {}
    base.apps_yaml_override_warned = set()
    messages = _capture_logs(component)
    run_async(component.publish_data())
    run_async(component.publish_data())
    entity_id = "sensor.predbat_givtcp_0_export_limit"
    assert base.entities[entity_id]["state"] == EXPORT_LIMIT_DEFAULT_W, f"a 0 export limit must be published as no limit, got {base.entities[entity_id]['state']}"
    notes = [m for m in messages if "export limit of 0" in m]
    assert len(notes) == 1 and "export_limit: [0] in apps.yaml" in notes[0], f"expected one note on declaring a zero-export site, got {messages}"

    # export_limit is one entry per inverter, so on a two-inverter fleet the note gives two zeros, not a bare 0
    base2, component2 = _export_limit_fixture(0)
    base2.args_from_apps_yaml = {"num_inverters": 2}
    base2.apps_yaml_override_warned = set()
    messages2 = _capture_logs(component2)
    run_async(component2.publish_data())
    notes2 = [m for m in messages2 if "export limit of 0" in m]
    assert len(notes2) == 1 and "export_limit: [0, 0] in apps.yaml" in notes2[0], f"a two-inverter fleet should be told one 0 per inverter, got {messages2}"

    _run_legacy(component)
    assert base.args.get("export_limit") == [entity_id], f"the sensor should still be auto-configured, got {base.args.get('export_limit')}"
    ratings = component.build_discovery()["inverters"][0]["ratings"]
    assert "export_limit" not in ratings, f"no limit must be left out of the ratings, got {ratings}"
    print("PASS: a 0 export limit is published and claimed as no limit")
    return 0


def test_export_limit_zero_with_apps_yaml_value(my_predbat=None):
    """
    With export_limit in apps.yaml and the register reading 0, the apps.yaml value is kept quietly (#6819).

    Neither the zero-export hint (the user has already set a limit) nor the mismatch note (a 0 is no
    figure to suggest instead) is logged.
    """
    for configured in (0, 3600):
        base, component = _export_limit_fixture(0)
        base.args_from_apps_yaml = {"export_limit": [configured]}
        base.apps_yaml_override_warned = set()
        base.args["export_limit"] = [configured]
        messages = _capture_logs(component)
        run_async(component.publish_data())
        _run_legacy(component)
        run_async(component.automatic_config())
        assert base.args.get("export_limit") == [configured], f"the apps.yaml export_limit must be kept, got {base.args.get('export_limit')}"
        noise = [m for m in messages if "export limit of 0" in m or "sets export_limit" in m]
        assert not noise, f"apps.yaml export_limit {configured}: expected no export limit note, got {noise}"
    print("PASS: an apps.yaml export_limit with a 0 register is kept without notes")
    return 0


def test_export_limit_bad_reading_is_not_a_limit(my_predbat=None):
    """A negative or non-finite Export_Limit is a bad read, not a limit: nothing is published for it."""
    for bad in (-5, "nan", "inf", "junk"):
        base, component = _export_limit_fixture(bad)
        assert component.rest[0].export_limit() is None, f"Export_Limit {bad!r} must not read as a limit"
        run_async(component.publish_data())
        assert "sensor.predbat_givtcp_0_export_limit" not in base.entities, f"Export_Limit {bad!r} must not be published"
    print("PASS: a bad export limit reading is not published")
    return 0


def test_export_limit_not_published_or_claimed_when_unreported(my_predbat=None):
    """No Export_Limit in the snapshot (GivTCP v2, three-phase) publishes nothing and leaves export_limit to apps.yaml."""
    base, component = _export_limit_fixture(None)
    base.args["export_limit"] = [5000]
    run_async(component.publish_data())
    assert "sensor.predbat_givtcp_0_export_limit" not in base.entities, "export_limit must not be published when GivTCP does not report it"

    _run_legacy(component)
    assert base.args.get("export_limit") == [5000], f"export_limit must be left as configured, got {base.args.get('export_limit')}"
    print("PASS: an unreported export limit is neither published nor claimed")
    return 0


def test_export_limit_auto_configured_when_apps_yaml_is_silent(my_predbat=None):
    """With no export_limit in apps.yaml, auto-config points it at the inverter's own sensor."""
    base, component = _export_limit_fixture(3680)
    base.args_from_apps_yaml = {}
    base.apps_yaml_override_warned = set()
    run_async(component.publish_data())
    _run_legacy(component)
    assert base.args.get("export_limit") == ["sensor.predbat_givtcp_0_export_limit"], f"got {base.args.get('export_limit')}"
    print("PASS: export_limit is auto-configured when apps.yaml does not set it")
    return 0


def test_export_limit_apps_yaml_value_wins(my_predbat=None):
    """
    An export_limit written in apps.yaml is kept, unlike inverter_limit which auto-discovery overwrites.

    Existing installs carry a hand-typed export_limit from the template; the inverter's reading
    replaces it only once the user deletes that line. When the two disagree a note says so, naming
    both figures, so a stale apps.yaml value can be spotted.
    """
    base, component = _export_limit_fixture(6000)
    base.args_from_apps_yaml = {"export_limit": [3600]}
    base.apps_yaml_override_warned = set()
    base.args["export_limit"] = [3600]
    messages = _capture_logs(component)
    run_async(component.publish_data())
    _run_legacy(component)
    # The mismatch note is automatic_config()'s own, not part of the previous configuration's plan
    run_async(component.automatic_config())

    assert base.args.get("export_limit") == [3600], f"the apps.yaml export_limit must be kept, got {base.args.get('export_limit')}"
    assert "sensor.predbat_givtcp_0_export_limit" in base.entities, "the sensor is still published when apps.yaml wins"
    notes = [m for m in messages if "export_limit" in m and "3600W" in m and "6000W" in m]
    assert len(notes) == 1, f"expected one note naming both export limits, got {messages}"
    assert "remove export_limit" in notes[0], f"with the key claimed, removing the line hands it to the inverter's own sensor: {notes[0]}"
    print("PASS: the apps.yaml export_limit wins and a mismatch is noted")
    return 0


def test_export_limit_no_mismatch_note_when_values_agree(my_predbat=None):
    """An apps.yaml export_limit equal to the inverter's own reading is kept without a mismatch note."""
    base, component = _export_limit_fixture(3600)
    base.args_from_apps_yaml = {"export_limit": [3600]}
    base.apps_yaml_override_warned = set()
    base.args["export_limit"] = [3600]
    messages = _capture_logs(component)
    run_async(component.publish_data())
    _run_legacy(component)

    assert base.args.get("export_limit") == [3600]
    notes = [m for m in messages if "export_limit" in m and "reports" in m]
    assert not notes, f"no mismatch note expected when the values agree, got {notes}"
    print("PASS: no mismatch note when apps.yaml agrees with the inverter")
    return 0


def test_export_limit_mismatch_noted_in_a_mixed_fleet(my_predbat=None):
    """
    A stale apps.yaml export_limit is still noted when only some inverters report their own limit.

    export_limit is claimed only when every inverter publishes it, so with one inverter that reports
    6000W and one that reports nothing (GivTCP v2, three-phase) the key stays with apps.yaml. The
    reporting inverter's figure still shows the hand-typed 3600W is stale, so the note fires for it -
    but deleting the line would leave both inverters unlimited, not on their own limits, so the
    advice is to correct the figure rather than to remove it.
    """
    base, component = _make_component(rest_urls=["http://a:6345", "http://b:6345"])
    for n in (0, 1):
        with open("cases/rest_v3.json", "r") as handle:
            component.rest[n].inverter.rest_data = json.load(handle)
    component.rest[0].inverter.rest_data["EA2303G082"]["Export_Limit"] = 6000
    component.rest[1].inverter.rest_data["EA2303G082"].pop("Export_Limit", None)
    _mark_discovered(component)
    base.args_from_apps_yaml = {"export_limit": [3600, 5000]}
    base.apps_yaml_override_warned = set()
    base.args["export_limit"] = [3600, 5000]
    messages = _capture_logs(component)
    run_async(component.publish_data())
    _run_legacy(component)
    run_async(component.automatic_config())

    assert base.args.get("export_limit") == [3600, 5000], f"an unclaimed export_limit must be left as configured, got {base.args.get('export_limit')}"
    notes = [m for m in messages if "export_limit" in m and "reports" in m]
    assert len(notes) == 1, f"expected one note, for the inverter that reports a limit, got {notes}"
    assert "3600W" in notes[0] and "6000W" in notes[0] and "inverter 0" in notes[0], notes[0]
    assert "remove export_limit" not in notes[0], f"removing the line would leave every inverter unlimited, so the note must not advise it: {notes[0]}"
    assert "6000" in notes[0].split("-", 1)[1], f"the advice should name the figure to set: {notes[0]}"

    _run_legacy(component)
    run_async(component.automatic_config())
    notes = [m for m in messages if "export_limit" in m and "reports" in m]
    assert len(notes) == 1, f"the note must not repeat on the next pass, got {notes}"
    print("PASS: a stale export_limit is noted in a mixed fleet, with advice that holds there")
    return 0


TEMPLATE_TEMPERATURE_HISTORY = "sensor.givtcp_battery_stack_1_bms_temperature"


def _with_template_temperature_history(base):
    """Give base the GivTCP template's battery_temperature_history, as apps.yaml would."""
    base.args_from_apps_yaml = {"battery_temperature_history": TEMPLATE_TEMPERATURE_HISTORY}
    base.apps_yaml_override_warned = set()
    base.args["battery_temperature_history"] = TEMPLATE_TEMPERATURE_HISTORY


def _with_temperature_capture(component, n):
    """Load the real rest_v2.json capture, which reports a battery temperature, into endpoint n."""
    with open("cases/rest_v2.json", "r") as handle:
        component.rest[n].inverter.rest_data = json.load(handle)


def test_battery_temperature_history_follows_battery_temperature(my_predbat=None):
    """
    battery_temperature_history is pointed at the sensor battery_temperature reads, over apps.yaml (#6193).

    The template's battery stack BMS sensor read a flat 0 on a reporter's system while the live
    battery_temperature, claimed here, read 17-24 C. The prediction is built from the history, so
    every planned charge ran at the charge curve's 0 C rate. History is site-wide, so it is one entity.
    """
    base, component = _rest_from_fixture("cases/rest_v2.json")
    _with_template_temperature_history(base)
    _mark_discovered(component)
    run_async(component.publish_data())
    _run_legacy(component)

    assert base.args["battery_temperature"] == ["sensor.predbat_givtcp_0_battery_temperature"], base.args.get("battery_temperature")
    assert base.args["battery_temperature_history"] == "sensor.predbat_givtcp_0_battery_temperature", base.args.get("battery_temperature_history")
    print("PASS: battery_temperature_history follows battery_temperature")
    return 0


def test_battery_temperature_history_left_alone_when_unreported(my_predbat=None):
    """With no battery temperature published, battery_temperature is not claimed and neither is its history."""
    base, component = _make_component()
    _with_template_temperature_history(base)
    _mark_discovered(component)
    component.rest[0].inverter.rest_data = _rest_data_blob()
    run_async(component.publish_data())
    assert "sensor.predbat_givtcp_0_battery_temperature" not in base.entities, "fixture should publish no battery temperature"
    _run_legacy(component)

    assert base.args["battery_temperature_history"] == TEMPLATE_TEMPERATURE_HISTORY, base.args.get("battery_temperature_history")
    print("PASS: battery_temperature_history left to apps.yaml when no temperature is reported")
    return 0


def test_battery_temperature_history_from_the_first_answering_endpoint(my_predbat=None):
    """
    With endpoint 0 down, history comes from endpoint 1, the lowest that answered - not slot 0's unpublished sensor.

    When endpoint 0 is then adopted without a temperature, battery_temperature loses its fleet-wide
    claim and the previous configuration no longer claims the history either.
    """
    base, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    _with_template_temperature_history(base)
    _with_temperature_capture(component, 1)
    _mark_discovered(component, [1])
    run_async(component.publish_data())
    _run_legacy(component)
    assert base.args["battery_temperature_history"] == "sensor.predbat_givtcp_1_battery_temperature", base.args.get("battery_temperature_history")

    component.rest[0].inverter.rest_data = _rest_data_blob()
    _mark_discovered(component, [0, 1])
    run_async(component.publish_data())
    _run_legacy(component)
    # The previous configuration handed it back to apps.yaml itself; its plan now simply no longer claims it
    assert "battery_temperature_history" not in _capture_legacy(component), _capture_legacy(component).get("battery_temperature_history")
    print("PASS: history from the first answering endpoint, handed back when the claim lapses")
    return 0


def test_build_discovery_temperature_history_on_the_first_record_only(my_predbat=None):
    """Spec D15: the site-wide history is on the first device's record only, agreeing with automatic_config() both ways."""
    base, component = _make_component(rest_urls=["http://a:6345", "http://b:6345"])
    _with_temperature_capture(component, 0)
    _with_temperature_capture(component, 1)
    _mark_discovered(component)
    run_async(component.publish_data())
    first, second = validated_inverters(component.build_discovery())
    assert first["entities"]["battery_temperature_history"]["entity_id"] == "sensor.predbat_givtcp_0_battery_temperature", first["entities"].get("battery_temperature_history")
    assert "battery_temperature_history" not in second["entities"], sorted(second["entities"])
    captured = _capture_legacy(component)
    assert captured["battery_temperature_history"] == "sensor.predbat_givtcp_0_battery_temperature", captured.get("battery_temperature_history")
    # The grid-CT totals are the site's too (#6562): the previous configuration summed every inverter's, the records bind the first one's
    from givtcp import GIVTCP_SITE_TOTAL_KEYS

    for key in GIVTCP_SITE_TOTAL_KEYS:
        assert key in first["entities"] and key not in second["entities"], (key, sorted(first["entities"]), sorted(second["entities"]))
    site_free = {setting: value for setting, value in captured.items() if setting not in GIVTCP_SITE_TOTAL_KEYS}
    for index, record in enumerate((first, second)):
        assert_record_agrees(record, captured if index == 0 else site_free, index=index)
        assert_record_binds_nothing_extra(record, captured, index=index)
    print("PASS: temperature history on the first record only")
    return 0


def test_site_total_source_follows_the_state_store(my_predbat=None):
    """#6562: the grid-CT totals' source is the lowest driven endpoint whose entity is in the state store, not one that once published it."""
    base, component = _make_component(rest_urls=["http://a:6345", "http://b:6345"])
    _mark_discovered(component, [0, 1])
    assert component._site_total_source("load_today") is None
    component.published_discovery = {0: {"load_today"}, 1: {"load_today"}}
    component.dashboard_item("sensor.predbat_givtcp_1_load_today", state=5.0, attributes={}, app="givtcp")
    assert component._site_total_source("load_today") == 1, component._site_total_source("load_today")
    component.dashboard_item("sensor.predbat_givtcp_0_load_today", state=4.0, attributes={}, app="givtcp")
    assert component._site_total_source("load_today") == 0, component._site_total_source("load_today")
    print("PASS: site total source follows the state store")
    return 0


def test_build_discovery_temperature_history_mixed_fleet(my_predbat=None):
    """
    Spec D10: in a fleet where only endpoint 0 reports a temperature, record 0 still carries battery_temperature and its history.

    automatic_config() claims battery_temperature only when every discovered inverter publishes it,
    and the history only with it, so here it binds neither. The record describes the device alone and
    the coordinator applies the fleet gate, so the history follows battery_temperature onto record 0
    as an allowed extra - the same per-device rule test_build_discovery_mixed_fleet_is_described_per_device
    pins for the v3-only controls.
    """
    temperature_keys = ("battery_temperature", "battery_temperature_history")
    base, component = _make_component(rest_urls=["http://a:6345", "http://b:6345"])
    component.rest[0].inverter.rest_data = _rest_data_blob()
    component.rest[0].inverter.rest_data["Battery_Details"] = {"Battery_Stack_1": {"BMS_Temperature": 15.3}}
    component.rest[1].inverter.rest_data = _rest_data_blob()
    _mark_discovered(component)
    run_async(component.publish_data())
    with_temperature, without_temperature = validated_inverters(component.build_discovery())
    captured = _capture_legacy(component)
    assert not any(name in captured for name in temperature_keys), sorted(captured)
    assert with_temperature["entities"]["battery_temperature_history"]["entity_id"] == "sensor.predbat_givtcp_0_battery_temperature", with_temperature["entities"].get("battery_temperature_history")
    assert not any(name in without_temperature["entities"] for name in temperature_keys), sorted(without_temperature["entities"])
    assert_record_agrees(with_temperature, captured, index=0)
    assert_record_agrees(without_temperature, captured, index=1)
    assert_record_binds_nothing_extra(with_temperature, captured, index=0, allowed_extra=temperature_keys)
    assert_record_binds_nothing_extra(without_temperature, captured, index=1)
    print("PASS: temperature history follows battery_temperature per device in a mixed fleet")
    return 0


def _aged_blob(minutes_old, serial="AB123456", invertor_type=None, aios=None, aio_count="aios", listed=None):
    """
    A v3 readData blob whose data GivTCP read minutes_old minutes ago, for serial; invertor_type and aios (AIO serials) describe a Gateway.

    aio_count is the Gateway's Parallel_Total_AIO_Number (len(aios) by default, None to leave it out); listed is how many
    of the AIOs have an Inverters section (all by default) - GivTCP writes one only once that AIO has charged today.
    """
    blob = _rest_data_blob(version="3.0.4")
    blob["Stats"]["Last_Updated_Time"] = (datetime.now(timezone.utc) - timedelta(minutes=minutes_old)).isoformat()
    blob["raw"] = {"invertor": {"serial_number": serial}}
    blob[serial] = {"Invertor_Type": invertor_type or "All_in_one"}
    if aios is not None:
        count = len(aios) if aio_count == "aios" else aio_count
        if count is not None:
            blob[serial]["Parallel_Total_AIO_Number"] = count
        shown = aios if listed is None else aios[:listed]
        if shown:
            blob["Inverters"] = {"AIO_{}".format(n + 1): {"AIO_{}_Serial_Number".format(n + 1): aio} for n, aio in enumerate(shown)}
    return blob


def _test_record_connection_online_url(my_predbat=None):
    """A discovered endpoint that answered with data 2 minutes old: local, online, and its givtcp_rest URL in hardware_ids."""
    _, component = _make_component(rest_urls=["http://givtcp:6345"])
    component.rest[0].inverter.rest_data = _aged_blob(2)
    _mark_discovered(component)
    component.last_answered = {0}
    record = component.build_discovery()["inverters"][0]
    assert record["connection"] == "local" and record["online"] is True, record
    assert record["hardware_ids"]["rest_url"] == "http://givtcp:6345", record["hardware_ids"]
    print("PASS: GivTCP record is local, online and carries its URL")
    return 0


def _test_record_offline_when_stale(my_predbat=None):
    """Data 11 minutes old, or an endpoint that did not answer the last poll: online is False."""
    _, component = _make_component(rest_urls=["http://givtcp:6345"])
    component.rest[0].inverter.rest_data = _aged_blob(11)
    _mark_discovered(component)
    component.last_answered = {0}
    assert component.build_discovery()["inverters"][0]["online"] is False
    component.rest[0].inverter.rest_data = _aged_blob(2)
    component.last_answered = set()
    assert component.build_discovery()["inverters"][0]["online"] is False
    print("PASS: GivTCP record offline when stale or unanswered")
    return 0


def _test_record_gateway_two_aios(my_predbat=None):
    """A Gateway endpoint fronting two AIOs is reported as a gateway, with the AIO serials."""
    _, component = _make_component(rest_urls=["http://gw:6345"])
    component.rest[0].inverter.rest_data = _aged_blob(1, serial="GW000001", invertor_type="Gateway", aios=["AA111111", "BB222222"])
    _mark_discovered(component)
    component.last_answered = {0}
    record = component.build_discovery()["inverters"][0]
    assert record["composition"] == "gateway" and record["serials"] == ["AA111111", "BB222222"] and record["inverter_type"] == "GE", record
    print("PASS: GivTCP Gateway with two AIOs reported as a gateway")
    return 0


def _test_record_gateway_one_aio_not_driven(my_predbat=None):
    """A Gateway with one AIO cannot control it: never driven, one Warn when no endpoint reads the AIO, none when one does."""
    _, component = _make_component(rest_urls=["http://gw:6345"])
    component.rest[0].inverter.rest_data = _aged_blob(1, serial="GW000001", invertor_type="Gateway", aios=["AA111111"])
    _mark_discovered(component)
    component.last_answered = {0}
    logs = []
    component.log = logs.append
    record = component.build_discovery()["inverters"][0]
    component.build_discovery()
    assert "inverter_type" not in record and record["control"] is False and record["serials"] == ["AA111111"], record
    line = "Warn: GivTCP: the Gateway at http://gw:6345 has one AIO (AA111111) behind it and cannot control it - add the AIO's own GivTCP endpoint to givtcp_rest"
    assert logs.count(line) == 1, logs

    _, component = _make_component(rest_urls=["http://gw:6345", "http://aio:6345"])
    component.rest[0].inverter.rest_data = _aged_blob(1, serial="GW000001", invertor_type="Gateway", aios=["AA111111"])
    component.rest[1].inverter.rest_data = _aged_blob(1, serial="aa111111")
    _mark_discovered(component)
    component.last_answered = {0, 1}
    logs = []
    component.log = logs.append
    records = component.build_discovery()["inverters"]
    assert [r.get("inverter_type") for r in records] == [None, "GE"], records
    assert not [line for line in logs if "cannot control it" in line], logs
    print("PASS: GivTCP Gateway with one AIO is never driven")
    return 0


class _RecordingCoordinator:
    """A coordinator stand-in that records allow_automatic() and report() calls."""

    def __init__(self):
        """No calls yet."""
        self.allowed = []
        self.reports = []
        self.calls = []
        self.slot_map = {}

    def allow_automatic(self, name, skip_settings=(), keep_user_settings=(), include_pv_only=False, reset_settings=(), match_account_ids=False, match_own_entities=False):
        """Record the opt-in and accept it."""
        self.allowed.append((name, tuple(skip_settings), tuple(keep_user_settings), include_pv_only))
        self.resets = tuple(reset_settings)
        self.calls.append("allow")
        return True

    def report(self, name, report):
        """Record a filed report."""
        self.reports.append((name, report))
        self.calls.append("report")

    def standby_records(self, source):
        """Nothing on standby."""
        return []


def _with_recording_coordinator(base):
    """Give base a components registry whose coordinator records calls; return the coordinator."""
    coordinator = _RecordingCoordinator()
    base.components = MagicMock()
    base.components.coordinator = coordinator
    return coordinator


def _ready_component(**kwargs):
    """A single-endpoint component with v3 data published and discovery settled."""
    base, component = _make_component(**kwargs)
    component.component_name = "givtcp"
    component.rest[0].inverter.rest_data = _rest_data_blob(version="3.0.4")
    _mark_discovered(component)
    component.last_answered = {0}
    run_async(component.publish_data())
    return base, component


def _test_legacy_bindings_is_pure(my_predbat=None):
    """_legacy_bindings() writes and logs nothing, and gives the same plan twice; apply_givtcp_legacy_bindings() writes what _run_legacy() writes."""
    base, component = _ready_component()
    logs = []
    component.log = logs.append
    before = copy.deepcopy(base.args)
    first = component._legacy_bindings()
    assert component._legacy_bindings() == first and base.args == before and logs == [], (base.args, logs)
    assert first["charge_rate"] == ["number.predbat_givtcp_0_charge_rate"] and first["num_inverters"] == 1, first
    applied = apply_givtcp_legacy_bindings(first, base.args, base.args_from_apps_yaml)
    _run_legacy(component)
    assert applied == base.args, (applied, base.args)
    print("PASS: _legacy_bindings is pure")
    return 0


def _test_automatic_opts_in(my_predbat=None):
    """automatic_config() opts in with the user-wins keys kept and files a report; power_ignore skips the power and voltage keys."""
    base, component = _ready_component()
    coordinator = _with_recording_coordinator(base)
    run_async(component.automatic_config())
    assert coordinator.allowed == [("givtcp", (), tuple(GIVTCP_AUTO_CONFIG_USER_WINS_KEYS), False)], coordinator.allowed
    # GivTCP resets nothing: the previous configuration cleared nothing, so a setting an inverter cannot bind keeps the user's value
    assert coordinator.resets == (), coordinator.resets
    assert [name for name, _ in coordinator.reports] == ["givtcp"], coordinator.reports
    assert "charge_rate" not in base.args, "GivTCP must not write a binding itself"

    base, component = _ready_component()
    coordinator = _with_recording_coordinator(base)
    base.args["givtcp_rest_power_ignore"] = True
    run_async(component.automatic_config())
    assert set(coordinator.allowed[0][1]) == {"battery_power", "pv_power", "grid_power", "load_power", "battery_voltage"}, coordinator.allowed
    print("PASS: automatic_config opts in to the coordinator")
    return 0


def _test_automatic_off_does_not_opt_in(my_predbat=None):
    """givtcp_automatic off: no opt-in, the existing Info line."""
    base, component = _ready_component(automatic=False)
    coordinator = _with_recording_coordinator(base)
    logs = []
    component.log = logs.append
    run_async(component.automatic_config())
    assert coordinator.allowed == [] and "Info: GivTCP: givtcp_automatic is off - publishing entities but leaving apps.yaml to you" in logs, (coordinator.allowed, logs)
    print("PASS: givtcp_automatic off does not opt in")
    return 0


def _test_no_coordinator_warns_once(my_predbat=None):
    """With no coordinator, one warning over two runs and no args written."""
    base, component = _ready_component()
    logs = []
    component.log = logs.append
    before = copy.deepcopy(base.args)
    run_async(component.automatic_config())
    run_async(component.automatic_config())
    line = "Warn: GivTCP: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured"
    assert logs.count(line) == 1 and base.args == before, (logs, base.args)
    print("PASS: no coordinator warns once and configures nothing")
    return 0


def _checker_component():
    """A ready component whose args hold the previous plan, its one endpoint at slot 0, and its log captured."""
    base, component = _ready_component()
    base.args = apply_givtcp_legacy_bindings(component._legacy_bindings(), base.args, base.args_from_apps_yaml)
    component.discovery_slot_map = lambda: {component._device_id(0): 0}
    component.discovery_standby = lambda: []
    logs = []
    component.log = logs.append
    return base, component, logs


def _test_checker_matches(my_predbat=None):
    """Args exactly as the previous plan: no Warn, one matches line."""
    _, component, logs = _checker_component()
    assert component.check_automatic_config([0]) == []
    assert logs == ["GivTCP: discovery configuration matches the previous automatic configuration"], logs
    print("PASS: GivTCP checker matches")
    return 0


def _test_checker_known_difference_is_info(my_predbat=None):
    """A known difference (fleet gated in the old plan) is Info with its reason, not a Warn."""
    base, component, logs = _checker_component()
    assert "charge_limit_enable" in component._legacy_bindings(), sorted(component._legacy_bindings())
    base.args["charge_limit_enable"] = [None]
    assert component.check_automatic_config([0]) == []
    assert [line for line in logs if line.startswith("Info: GivTCP: discovery differs on charge_limit_enable (the previous automatic configuration binds it only when every inverter supports it")], logs
    print("PASS: GivTCP checker known difference is Info")
    return 0


def _test_checker_unexpected_is_warn(my_predbat=None):
    """Any other difference is one Warn line, returned and logged once."""
    base, component, logs = _checker_component()
    base.args["charge_rate"] = ["number.other"]
    line = "Warn: GivTCP: discovery set charge_rate[0] to number.other, the previous automatic configuration would set number.predbat_givtcp_0_charge_rate"
    assert component.check_automatic_config([0]) == [line]
    component.check_automatic_config([0])
    assert logs.count(line) == 1, logs
    print("PASS: GivTCP checker unexpected difference is Warn")
    return 0


def _test_checker_dummied_is_info(my_predbat=None):
    """A setting the record leaves out because inverter.py dummies it for GE (scheduled_discharge_enable) is Info, not a Warn."""
    base, component, logs = _checker_component()
    assert "scheduled_discharge_enable" in component._legacy_bindings(), sorted(component._legacy_bindings())
    base.args["scheduled_discharge_enable"] = [None]
    assert component.check_automatic_config([0]) == [], logs
    assert [line for line in logs if line.startswith("Info: GivTCP: discovery differs on scheduled_discharge_enable (inverter.py replaces it with a dummy for GE")], logs
    print("PASS: GivTCP checker dummied setting is Info")
    return 0


def _test_checker_standby_skips_site(my_predbat=None):
    """With GivTCP's inverter on standby (GE Cloud drives it behind an EMS), the site totals and site settings the old plan bound are not compared."""
    base, component, logs = _checker_component()
    legacy = dict(component._legacy_bindings())
    legacy["battery_temperature_history"] = "sensor.predbat_givtcp_0_battery_temperature"
    legacy["load_today"] = ["sensor.predbat_givtcp_0_load_today"]
    component._legacy_bindings = lambda: legacy
    component.discovery_slot_map = lambda: {}
    component.discovery_standby = lambda: [{"source": "givtcp", "device_id": component._device_id(0), "active_source": "gecloud"}]
    base.args["battery_temperature_history"] = "sensor.predbat_gecloud_x_battery_temperature"
    base.args["load_today"] = ["sensor.predbat_gecloud_x_consumption_derived_today"]
    assert component.check_automatic_config([None]) == [], logs
    assert not [line for line in logs if line.startswith("Warn:")], logs
    print("PASS: GivTCP checker skips site totals while on standby")
    return 0


def _test_run_opts_in_before_reporting(my_predbat=None):
    """The first cycle opts in before it files a report, so no pass in between sees GivTCP as a component configuring itself."""
    base, component = _make_component()
    component.component_name = "givtcp"
    coordinator = _with_recording_coordinator(base)
    component.rest[0].read_data = AsyncMock(return_value=_rest_data_blob(version="3.0.4"))
    run_async(component.run(seconds=0, first=True))
    assert coordinator.calls and coordinator.calls[0] == "allow", coordinator.calls
    print("PASS: GivTCP opts in before its first report")
    return 0


def _test_rediscovered_endpoint_online(my_predbat=None):
    """An endpoint adopted on re-probe answered that cycle, so its record is online at once."""
    _, component = _make_component(rest_urls=["http://givtcp0:6345", "http://givtcp1:6345"])
    component.rest[0].read_data = AsyncMock(return_value=_aged_blob(1, serial="AA111111"))
    component.rest[1].read_data = AsyncMock(return_value=None)
    run_async(component.run(seconds=0, first=True))
    component.rest[1].read_data = AsyncMock(return_value=_aged_blob(1, serial="BB222222"))
    run_async(component.run(seconds=GIVTCP_REDISCOVER_SECONDS, first=False))
    records = {record["device_id"]: record for record in component.build_discovery()["inverters"]}
    assert records["givtcp:BB222222"]["online"] is True, records["givtcp:BB222222"]
    print("PASS: a rediscovered endpoint is online at once")
    return 0


def _test_checker_user_kept_value_is_info(my_predbat=None):
    """A user-wins key (export_limit) that the user's apps.yaml sets for the slot differs from the old plan at Info, with that reason, not as a Warn."""
    base, component, logs = _checker_component()
    legacy = dict(component._legacy_bindings())
    legacy["export_limit"] = ["sensor.predbat_givtcp_0_export_limit"]
    component._legacy_bindings = lambda: legacy
    base.args_from_apps_yaml["export_limit"] = [3600]
    base.args["export_limit"] = [3600]
    assert component.check_automatic_config([0]) == [], logs
    assert [line for line in logs if line.startswith("Info: GivTCP: discovery differs on export_limit (the user's apps.yaml value for the slot is kept)")], logs
    # Without the apps.yaml value it is a real finding
    base, component, logs = _checker_component()
    component._legacy_bindings = lambda: legacy
    base.args["export_limit"] = [3600]
    assert [line for line in component.check_automatic_config([0]) if "export_limit" in line], logs
    print("PASS: GivTCP checker treats the user's kept value as Info")
    return 0


def _test_checker_never_raises(my_predbat=None):
    """A failure inside the checker is one Info line and []."""
    _, component, logs = _checker_component()

    def boom():
        """Fail as a broken plan would."""
        raise ValueError("boom")

    component._legacy_bindings = boom
    assert component.check_automatic_config([0]) == []
    assert logs == ["Info: GivTCP: could not compare the discovery configuration with the previous automatic configuration: boom"], logs
    print("PASS: GivTCP checker never raises")
    return 0


def _test_record_gateway_without_aio_sections(my_predbat=None):
    """A Gateway's AIO count comes from Parallel_Total_AIO_Number: two AIOs with no (or one) AIO section is still driven as a gateway; an unknown count is too, and nothing warns."""
    for listed in (0, 1):
        _, component = _make_component(rest_urls=["http://gw:6345"])
        component.rest[0].inverter.rest_data = _aged_blob(1, serial="GW000001", invertor_type="Gateway", aios=["AA111111", "BB222222"], listed=listed)
        _mark_discovered(component)
        logs = []
        component.log = logs.append
        record = component.build_discovery()["inverters"][0]
        assert record.get("inverter_type") == "GE" and record["composition"] == "gateway", (listed, record)
        assert not [line for line in logs if "cannot control it" in line], logs
    _, component = _make_component(rest_urls=["http://gw:6345"])
    component.rest[0].inverter.rest_data = _aged_blob(1, serial="GW000001", invertor_type="Gateway", aios=["AA111111"], aio_count=None)
    _mark_discovered(component)
    record = component.build_discovery()["inverters"][0]
    assert record.get("inverter_type") == "GE" and record["composition"] == "gateway", record
    print("PASS: Gateway AIO count read from the Gateway, not from the AIO sections")
    return 0


def _test_record_gateway_one_aio_section_missing(my_predbat=None):
    """A Gateway that says it has one AIO is never driven even before that AIO's section appears; the warning names it as unknown only when no other endpoint could be the AIO."""
    _, component = _make_component(rest_urls=["http://gw:6345"])
    component.rest[0].inverter.rest_data = _aged_blob(1, serial="GW000001", invertor_type="Gateway", aios=["AA111111"], listed=0)
    _mark_discovered(component)
    logs = []
    component.log = logs.append
    record = component.build_discovery()["inverters"][0]
    assert "inverter_type" not in record and record["control"] is False, record
    assert logs == ["Warn: GivTCP: the Gateway at http://gw:6345 has one AIO (unknown) behind it and cannot control it - add the AIO's own GivTCP endpoint to givtcp_rest"], logs

    _, component = _make_component(rest_urls=["http://gw:6345", "http://aio:6345"])
    component.rest[0].inverter.rest_data = _aged_blob(1, serial="GW000001", invertor_type="Gateway", aios=["AA111111"], listed=0)
    component.rest[1].inverter.rest_data = _aged_blob(1, serial="AA111111")
    _mark_discovered(component)
    logs = []
    component.log = logs.append
    records = component.build_discovery()["inverters"]
    assert [r.get("inverter_type") for r in records] == [None, "GE"] and not [line for line in logs if "cannot control it" in line], (records, logs)
    print("PASS: one-AIO Gateway not driven before its AIO section appears")
    return 0


def _gateway_capture():
    """
    GivTCP's own recorded /readData output for a Gateway fronting two All in Ones (the giv_tcp repository's
    tests/golden/gateway.json, read cycle 1, MIT licence), with GivTCP_Version filled in and Last_Updated_Time made fresh.
    """
    with open("cases/rest_v3_gateway.json", "r") as handle:
        blob = json.load(handle)
    blob["Stats"]["Last_Updated_Time"] = datetime.now(timezone.utc).isoformat()
    return blob


def _test_record_from_real_gateway_capture(my_predbat=None):
    """A real Gateway capture: recognised as a Gateway of two AIOs, reported as composition gateway with both AIO serials, and driven."""
    _, component = _make_component(rest_urls=["http://gw:6345"])
    component.rest[0].inverter.rest_data = _gateway_capture()
    _mark_discovered(component)
    component.last_answered = {0}
    run_async(component.publish_data())
    rest = component.rest[0]
    assert rest.is_gateway() and rest.gateway_aio_count() == 2, (rest.inverter_type(), rest.gateway_aio_count())
    assert rest.gateway_aio_serials() == ["CH2414G000", "CH2542G000"], rest.gateway_aio_serials()
    record = validated_inverters(component.build_discovery())[0]
    assert record["device_id"] == "givtcp:GW2412G000" and record["inverter_type"] == "GE" and record["composition"] == "gateway", record
    assert record["serials"] == ["CH2414G000", "CH2542G000"] and record["online"] is True, record
    assert record["entities"]["charge_rate"]["entity_id"] == "number.predbat_givtcp_0_charge_rate", sorted(record["entities"])
    print("PASS: real Gateway capture reported as a gateway of two AIOs")
    return 0


# A real GivEnergy EMS /readData capture (GivTCP 3.7.0, two AC3s behind it, #6497), serials replaced
EMS_FIXTURE = "cases/rest_v3_ems.json"


def _ems_blob():
    """The EMS capture as GivTCP returned it."""
    with open(EMS_FIXTURE, "r") as handle:
        return json.load(handle)


def _settled_ems_load_state():
    """An ems_load_step() state for an EMS read earlier today, before any counter had counted: no reset in progress."""
    from givenergy_ems import EMS_COUNTER_NAMES

    return {"latched": dict.fromkeys(EMS_COUNTER_NAMES, 0.0), "day": datetime.now().date(), "reset_from": None, "reset_since": None}


def _ac3_blob(serial):
    """A battery inverter's own GivTCP snapshot, as an AC3 behind the EMS would answer on its own endpoint."""
    blob = _rest_data_blob(version="3.7.0")
    blob["raw"] = {"invertor": {"serial_number": serial}}
    return blob


def test_ems_publishes_its_schedule_and_site_readings(my_predbat=None):
    """
    An EMS endpoint publishes its own slots and the site's readings, not an inverter's controls (#6497).

    The capture's charge slot 1 (04:00-07:00, target 100) and export slot 1 become the charge and export windows; its
    discharge slot 1 is not Predbat's, so is not published (#6693); Remaining_Battery_Wh the SoC; the site Power block the four powers, with the
    grid meter's import-positive reading turned into Predbat's export-positive grid_power; and load_today, which the
    EMS does not report, the energy balance of its daily counters: 31.8 - 0.1 + 0.4 + 5.8 - 16.7 = 21.2 kWh.
    """
    base, component = _rest_from_fixture(EMS_FIXTURE)
    rest = component.rest[0]
    assert rest.is_ems(), rest.inverter_type()
    assert rest.ems_battery_serials() == ["CE0000G001", "CE0000G002"], rest.ems_battery_serials()
    _mark_discovered(component)
    # Already running before this read: a first read in the hour after midnight holds load_today at 0 (ems_load_step()),
    # and publish_data() reads the wall clock, so a fresh start would fail this between 00:00 and 01:00
    component.ems_load_state[0] = _settled_ems_load_state()
    run_async(component.publish_data())

    expected = {
        "select.predbat_givtcp_0_charge_start_time": "04:00:00",
        "select.predbat_givtcp_0_charge_end_time": "07:00:00",
        "number.predbat_givtcp_0_charge_limit": 100.0,
        "select.predbat_givtcp_0_export_start_time": "00:00:00",
        "select.predbat_givtcp_0_export_end_time": "00:00:00",
        "sensor.predbat_givtcp_0_soc_kw": 11.998,
        "sensor.predbat_givtcp_0_battery_power": 3132.0,
        "sensor.predbat_givtcp_0_pv_power": 277.0,
        "sensor.predbat_givtcp_0_grid_power": 75.0,
        "sensor.predbat_givtcp_0_load_power": 3334.0,
        "sensor.predbat_givtcp_0_import_today": 31.8,
        "sensor.predbat_givtcp_0_export_today": 0.1,
        "sensor.predbat_givtcp_0_pv_today": 0.4,
        "sensor.predbat_givtcp_0_load_today": 21.2,
        "sensor.predbat_givtcp_0_export_limit": 6000.0,
        "sensor.predbat_givtcp_0_serial_number": "EMS0000001",
    }
    for entity, value in expected.items():
        assert entity in base.entities, "{} not published; published {}".format(entity, sorted(base.entities))
        state = base.entities[entity]["state"]
        if isinstance(value, float):
            assert abs(float(state) - value) < 1e-6, "{} is {}, expected {}".format(entity, state, value)
        else:
            assert state == value, "{} is {}, expected {}".format(entity, state, value)

    # The reserve is the EMS discharge slot 1's target (7 in the capture). Its minimum is lowered by battery_min_soc as an
    # inverter's is, but read at the EMS's Predbat slot, so only once discovery has given it one
    reserve = base.entities["number.predbat_givtcp_0_reserve"]
    assert reserve["state"] == 7.0 and reserve["attributes"]["min"] == 4, reserve
    base.args["battery_min_soc"] = 0
    run_async(component.publish_data())
    assert base.entities["number.predbat_givtcp_0_reserve"]["attributes"]["min"] == 4, "no slot yet, so no battery_min_soc"
    slot_map = component.discovery_slot_map
    component.discovery_slot_map = lambda: {component._device_id(0): 0}
    run_async(component.publish_data())
    assert base.entities["number.predbat_givtcp_0_reserve"]["attributes"]["min"] == 0, base.entities["number.predbat_givtcp_0_reserve"]
    component.discovery_slot_map = slot_map
    # GivTCP before 3.6.12 cannot write the EMS discharge target: the reserve is still the EMS's own entity, held by the
    # component and never sent, and the user is warned once that hold and Freeze Charge will not take effect
    base2, older = _rest_from_fixture(EMS_FIXTURE)
    older.rest[0].inverter.rest_data["Stats"]["GivTCP_Version"] = "3.6.11"
    older.rest[0].set_ems_discharge_target = AsyncMock(return_value=True)
    logged = []
    older.log = logged.append
    _mark_discovered(older)
    older.ems_load_state[0] = _settled_ems_load_state()
    run_async(older.publish_data())
    assert base2.entities["number.predbat_givtcp_0_reserve"]["state"] == 7.0, base2.entities.get("number.predbat_givtcp_0_reserve")
    run_async(older.number_event("number.predbat_givtcp_0_reserve", 30))
    run_async(older.publish_data())
    assert not older.rest[0].set_ems_discharge_target.called, "a reserve write sent to a GivTCP that cannot make it"
    assert base2.entities["number.predbat_givtcp_0_reserve"]["state"] == 30.0, base2.entities["number.predbat_givtcp_0_reserve"]
    warned = [line for line in logged if "3.6.12" in line]
    assert len(warned) == 1 and warned[0].startswith("Warn:"), logged
    # The rates are held by the component, starting at the cap: with no battery_rate_max, no max attribute, so
    # Inverter falls back to its own default
    for control in GIVTCP_EMS_HELD_RATES:
        entity = base.entities["number.predbat_givtcp_0_{}".format(control)]
        assert entity["state"] == GIVTCP_EMS_DEFAULT_RATE_W and "max" not in entity["attributes"], entity
    # battery_rate_max is read at the EMS's Predbat slot, so not before discovery gives it one; then the rates start at
    # it and it caps them, as Inverter reads the battery's rate from that max
    base.args["battery_rate_max"] = 6000  # MockBase.get_arg ignores index, so a scalar
    run_async(component.publish_data())
    assert base.entities["number.predbat_givtcp_0_charge_rate"]["state"] == GIVTCP_EMS_DEFAULT_RATE_W, "no slot yet, so no battery_rate_max"
    component.discovery_slot_map = lambda: {component._device_id(0): 0}
    run_async(component.publish_data())
    for control in GIVTCP_EMS_HELD_RATES:
        entity = base.entities["number.predbat_givtcp_0_{}".format(control)]
        assert entity["state"] == 6000.0 and entity["attributes"]["max"] == 6000.0, entity

    # An inverter's other controls do not exist on an EMS, its discharge slot is not Predbat's export window, and the EMS
    # discharge slot is not Predbat's idle window either (it spans the day, #6693)
    for entity in ("select.predbat_givtcp_0_inverter_mode", "select.predbat_givtcp_0_discharge_start_time", "sensor.predbat_givtcp_0_battery_calibration", "select.predbat_givtcp_0_idle_start_time"):
        assert entity not in base.entities, "{} published for an EMS".format(entity)

    # The powers balance in Predbat's signs: load = battery + PV - grid (grid positive exporting)
    power = {key: float(base.entities["sensor.predbat_givtcp_0_{}".format(key)]["state"]) for key in ("battery_power", "pv_power", "grid_power", "load_power")}
    assert abs(power["battery_power"] + power["pv_power"] - power["grid_power"] - power["load_power"]) < 1e-6, power
    print("PASS: an EMS publishes its own slots and the site's readings")
    return 0


class _StorageOnly:
    """Stand-in for base.components that serves only the storage component, as ComponentBase.storage looks it up."""

    def __init__(self, storage):
        """Hold the storage to serve."""
        self.storage = storage

    def get_component(self, name):
        """The storage for "storage", nothing for any other component."""
        return self.storage if name == "storage" else None


def test_ems_load_today_holds_through_a_split_midnight_reset(my_predbat=None):
    """
    The derived load_today reads 0 while the EMS's daily counters reset one by one around midnight, never a jump (#6497).

    A balance taken while the charge counter has reset and the import counter has not would add a day's import to
    load_today's history; a counter falling in the afternoon is noise and is held at its day's highest.
    """
    # Imported here so a missing helper fails this test alone rather than the whole module
    from givenergy_ems import ems_load_step

    day = datetime(2026, 12, 7, 23, 50, tzinfo=timezone.utc)
    counters = {"import": 31.8, "export": 0.1, "solar": 0.4, "discharge": 5.8, "charge": 16.7}
    state, load = ems_load_step(None, counters, day)
    assert abs(load - 21.2) < 1e-6, load

    # Charge resets first, just after midnight: the balance would jump to 37.9, so the load reads 0
    split = dict(counters, charge=0.0)
    state, load = ems_load_step(state, split, day + timedelta(minutes=12))
    assert load == 0.0 and state["reset_from"] is not None, (load, state)
    # The rest follow a poll later: the new day starts from the fresh counters
    fresh = {"import": 0.2, "export": 0.0, "solar": 0.0, "discharge": 0.1, "charge": 0.0}
    state, load = ems_load_step(state, fresh, day + timedelta(minutes=13))
    assert state["reset_from"] is None and abs(load - 0.3) < 1e-6, (load, state)

    # A first read in the hour after midnight may be the split itself: it holds at 0, as a reset would, until the
    # counters have all reset or the hour is over - rather than latching yesterday's import beside today's charge
    after_midnight = datetime(2026, 12, 8, 0, 2, tzinfo=timezone.utc)
    state, load = ems_load_step(None, split, after_midnight)
    assert load == 0.0 and state["reset_from"] is not None, (load, state)
    state, load = ems_load_step(state, fresh, after_midnight + timedelta(minutes=1))
    assert state["reset_from"] is None and abs(load - 0.3) < 1e-6, (load, state)
    state, load = ems_load_step(None, split, after_midnight)
    state, load = ems_load_step(state, split, datetime(2026, 12, 8, 1, 0, tzinfo=timezone.utc))
    assert state["reset_from"] is None and abs(load - 37.9) < 1e-6, "the hold ends with the hour after midnight, got {}".format(load)
    # Counters that have all reset are today's, so a first read just after midnight takes them as they are
    state, load = ems_load_step(None, fresh, after_midnight)
    assert state["reset_from"] is None and abs(load - 0.3) < 1e-6, (load, state)

    # A counter falling in the afternoon is not a reset: the day's highest is kept
    noon = datetime(2026, 12, 7, 14, 0, tzinfo=timezone.utc)
    state, load = ems_load_step(None, counters, noon)
    state, load = ems_load_step(state, dict(counters, **{"import": 2.0}), noon + timedelta(minutes=1))
    assert abs(load - 21.2) < 1e-6 and state["reset_from"] is None, (load, state)

    # A restart part-way through the reset: the hold is kept in storage, so the new process carries on at 0 rather than
    # latching the partly reset counters' balance (37.9) as today's load, which history would count as an increase
    with tempfile.TemporaryDirectory() as tmpdir:
        storage = StorageLocalFiles(tmpdir, print)

        def fresh():
            """A newly started component whose base serves this storage, as a restart would build it."""
            base, component = _make_component()
            base.components = _StorageOnly(storage)
            return component

        component = fresh()
        assert abs(run_async(component.ems_load_update(0, counters, day)) - 21.2) < 1e-6
        assert run_async(component.ems_load_update(0, split, day + timedelta(minutes=12))) == 0.0
        assert "0" in run_async(storage.load("givtcp", "ems_load_reset")), "a reset in progress is kept in storage"

        component = fresh()
        load = run_async(component.ems_load_update(0, split, day + timedelta(minutes=13)))
        assert load == 0.0, "after a restart mid-reset load_today must not rise to {}".format(load)
        load = run_async(component.ems_load_update(0, {"import": 0.2, "export": 0.0, "solar": 0.0, "discharge": 0.1, "charge": 0.0}, day + timedelta(minutes=14)))
        assert abs(load - 0.3) < 1e-6, "the restored reset completes as it would have, got {}".format(load)
        assert run_async(storage.load("givtcp", "ems_load_reset")) == {}, "a completed reset is cleared from storage"

        # A reset kept from long ago has run its window: a restart takes the counters as they are
        run_async(storage.save("givtcp", "ems_load_reset", {"0": {"reset_from": counters, "reset_since": day.isoformat()}}, format="json"))
        component = fresh()
        load = run_async(component.ems_load_update(0, split, day + timedelta(hours=3)))
        assert abs(load - 37.9) < 1e-6, "a stale reset in storage is ignored, got {}".format(load)

        # Nothing usable in storage: the counters are taken as they are
        run_async(storage.save("givtcp", "ems_load_reset", {"0": {"reset_from": "bad", "reset_since": "bad"}}, format="json"))
        component = fresh()
        assert abs(run_async(component.ems_load_update(0, counters, day)) - 21.2) < 1e-6
    print("PASS: the EMS load_today holds through a split midnight reset")
    return 0


def test_ems_drives_the_plant_as_one_gee_inverter(my_predbat=None):
    """
    Through the real coordinator, an EMS with its two AC3s' own endpoints listed too configures one GEE inverter (#6497).

    The EMS record carries the AC3s' serials, so their direct records stand by behind it rather than becoming two more
    Predbat inverters driven against the EMS. Every window and the charge target point at the EMS's own entities,
    the export window at its export slot, and nothing at all at the AC3 endpoints'.
    """
    base, component = _make_component(coordinator=True, rest_urls=["http://givtcp:8099/REST1", "http://givtcp:8099/REST2", "http://givtcp:8099/REST3"])
    component.rest[0].read_data = AsyncMock(return_value=_ems_blob())
    component.rest[1].read_data = AsyncMock(return_value=_ac3_blob("CE0000G001"))
    component.rest[2].read_data = AsyncMock(return_value=_ac3_blob("CE0000G002"))
    # An apps.yaml from the GivTCP template before #6651 binds these to the battery inverter's own entities
    template = {
        "charge_limit_enable": ["switch.givtcp_ce0000g001_enable_charge_target"],
        "discharge_target_soc": ["number.givtcp_ce0000g001_battery_discharge_target_soc"],
        "reserve": ["number.givtcp_ce0000g001_battery_power_reserve"],
        "charge_rate": ["number.givtcp_ce0000g001_battery_charge_rate"],
        "discharge_rate": ["number.givtcp_ce0000g001_battery_discharge_rate"],
        "soc_max": ["sensor.givtcp_ce0000g001_battery_capacity_kwh"],
    }
    base.args_from_apps_yaml = copy.deepcopy(template)
    base.args.update(copy.deepcopy(template))

    assert run_async(component.run(seconds=0, first=True)) is True
    assert base.args["num_inverters"] == 1, base.args.get("num_inverters")
    assert base.args["inverter_type"] == ["GEE"], base.args.get("inverter_type")
    # The EMS has no charge-target enable or discharge target, so those are cleared rather than left writing the
    # inverter behind it (GIVTCP_EMS_RESET_SETTINGS); its reserve is the EMS discharge target and its rates are held
    for setting in ("charge_limit_enable", "discharge_target_soc"):
        assert not base.args.get(setting), "{} still bound behind the EMS: {}".format(setting, base.args.get(setting))
    for setting in ("reserve",) + GIVTCP_EMS_HELD_RATES:
        assert base.args.get(setting) == ["number.predbat_givtcp_0_{}".format(setting)], "{} is {}".format(setting, base.args.get(setting))
    # soc_max is the user's to give, so it is kept, but the old template's battery inverter capacity sensor is warned
    # about - through check_automatic_config(), which logs it but returns only differences from the old configuration
    assert base.args.get("soc_max") == template["soc_max"], base.args.get("soc_max")
    logged = []
    component.log = logged.append
    component.automatic_check_logged.clear()  # the coordinator's pass in run() already logged it once
    assert not any("soc_max" in line for line in component.check_automatic_config([])), "the soc_max warning is not a configuration difference"
    soc_max_lines = [line for line in logged if "soc_max" in line]
    assert len(soc_max_lines) == 1 and soc_max_lines[0].startswith("Warn:") and "CE0000G001" in soc_max_lines[0], logged
    # A figure, or the user's own total named after an inverter, is not flagged
    for value in (12.0, "sensor.givtcp_ce0000g001_total_battery_capacity_kwh"):
        base.args["soc_max"] = [value]
        assert component._check_ems_soc_max() == [], "soc_max {} flagged".format(value)
    expected = {
        "charge_start_time": "select.predbat_givtcp_0_charge_start_time",
        "charge_end_time": "select.predbat_givtcp_0_charge_end_time",
        "charge_limit": "number.predbat_givtcp_0_charge_limit",
        "discharge_start_time": "select.predbat_givtcp_0_export_start_time",
        "discharge_end_time": "select.predbat_givtcp_0_export_end_time",
        "soc_kw": "sensor.predbat_givtcp_0_soc_kw",
        "battery_power": "sensor.predbat_givtcp_0_battery_power",
        "grid_power": "sensor.predbat_givtcp_0_grid_power",
        "load_today": "sensor.predbat_givtcp_0_load_today",
    }
    for setting, entity in expected.items():
        assert base.args.get(setting) == [entity], "{} is {}, expected [{}]".format(setting, base.args.get(setting), entity)
    leaked = {key: value for key, value in base.args.items() if "givtcp_1_" in str(value) or "givtcp_2_" in str(value)}
    assert not leaked, "the AC3 endpoints behind the EMS must drive nothing: {}".format(leaked)
    standby = sorted(entry.get("device_id") for entry in component.discovery_standby())
    assert standby == ["givtcp:CE0000G001", "givtcp:CE0000G002"], standby

    record = [record for record in validated_inverters(component.build_discovery()) if record.get("composition") == "ems"][0]
    assert record["device_id"] == "givtcp:EMS0000001" and record["inverter_type"] == "GEE" and record["hybrid"] is False, record
    assert record["serials"] == ["CE0000G001", "CE0000G002"], record.get("serials")
    # The record rebuilds the GEE row but for two facts about an EMS: its clock sensor is ISO formatted, and its SoC is
    # Remaining_Battery_Wh in kWh, where GE Cloud's GEE binds a percentage. The EMS discharge target as its reserve and the
    # held rates give it the row's reserve and power rate control
    assert_definition_complete(record, GivTCPComponent.WRITE_AND_POLL_SLEEP, except_fields=("clock_time_format", "soc_units"))
    print("PASS: an EMS drives the plant as one GEE inverter, its AC3s on standby")
    return 0


def test_ems_writes_reach_the_ems_slots(my_predbat=None):
    """
    Each EMS control writes its own EMS slot or target, keeping the other end of the window; the reserve writes the
    EMS discharge target; the rates are held by the component; and an inverter control is refused (#6497).

    The charge window goes to the EMS charge slot 1, the export window to the export slot 1, and the charge limit to the
    EMS charge target; never to an inverter's charge or discharge slot. Before the endpoint has been read (a component
    restart), whether it is an EMS is unknown, so every write is refused.
    """
    base, component = _rest_from_fixture(EMS_FIXTURE)
    rest = component.rest[0]
    for name in ("set_ems_charge_slot1", "set_ems_export_slot1", "set_ems_charge_target", "set_ems_discharge_target", "set_charge_slot1", "set_discharge_slot1", "set_charge_target", "set_charge_rate", "set_reserve"):
        setattr(rest, name, AsyncMock(return_value=True))

    run_async(component.select_event("select.predbat_givtcp_0_charge_start_time", "05:00:00"))
    run_async(component.select_event("select.predbat_givtcp_0_export_start_time", "16:00:00"))
    run_async(component.number_event("number.predbat_givtcp_0_charge_limit", 80))
    run_async(component.number_event("number.predbat_givtcp_0_charge_rate", 1500))
    run_async(component.number_event("number.predbat_givtcp_0_reserve", 20))
    run_async(component.select_event("select.predbat_givtcp_0_inverter_mode", "Eco"))

    rest.set_ems_charge_slot1.assert_called_once_with("05:00:00", "07:00:00")
    rest.set_ems_export_slot1.assert_called_once_with("16:00:00", "00:00:00")
    rest.set_ems_charge_target.assert_called_once_with(80)
    rest.set_ems_discharge_target.assert_called_once_with(20)
    for name in ("set_charge_slot1", "set_discharge_slot1", "set_charge_target", "set_charge_rate", "set_reserve"):
        assert not getattr(rest, name).called, "{} called for an EMS".format(name)
    # The rate the EMS lacks is held and published back, so Predbat's write-and-poll sees it land; above the cap it is capped
    assert base.entities["number.predbat_givtcp_0_charge_rate"]["state"] == 1500.0, base.entities["number.predbat_givtcp_0_charge_rate"]
    # Before a cap is known nothing is capped, so the write reads back as made; with one, a write above it is capped
    run_async(component.number_event("number.predbat_givtcp_0_charge_rate", 9999))
    assert base.entities["number.predbat_givtcp_0_charge_rate"]["state"] == 9999.0, base.entities["number.predbat_givtcp_0_charge_rate"]
    base.args["battery_rate_max"] = 6000  # MockBase.get_arg ignores index, so a scalar
    component.discovery_slot_map = lambda: {component._device_id(0): 0}
    run_async(component.number_event("number.predbat_givtcp_0_charge_rate", 9999))
    assert base.entities["number.predbat_givtcp_0_charge_rate"]["state"] == 6000.0, base.entities["number.predbat_givtcp_0_charge_rate"]
    assert "select.predbat_givtcp_0_inverter_mode" not in base.entities, "an inverter control the EMS lacks is still refused"

    # After a restart nothing has been read: is_ems() cannot tell, so an inverter write would reach the EMS
    rest.inverter.rest_data = None
    rest.set_charge_target.reset_mock()
    rest.set_ems_charge_target.reset_mock()
    run_async(component.number_event("number.predbat_givtcp_0_charge_limit", 70))
    assert not rest.set_charge_target.called and not rest.set_ems_charge_target.called, "a write before the first read must be refused"
    print("PASS: EMS writes reach the EMS slots and target")
    return 0


# Where GivTCP reports each kind of EMS slot's start and end
EMS_SLOT_KEYS = {"charge": "EMS_Charge_{}_time_slot_{}", "discharge": "EMS_Discharge_{}_time_slot_{}", "export": "Export_{}_time_slot_{}"}


def _ems_slot_component(automatic=True, control=True, blob=None):
    """An EMS endpoint at the capture's discharge slot 1 (07:00-12:59), with Predbat in control unless control is False; its slot write is recorded and lands."""
    base, component = _make_component(coordinator=True, automatic=automatic)
    rest = component.rest[0]
    rest.read_data = AsyncMock(return_value=blob or _ems_blob())
    if control:
        base.set_read_only, base.set_charge_window, base.set_export_window = False, True, True

    async def land(start, finish):
        """The write as GivTCP makes it: the slot times it reports become the ones asked for."""
        rest.inverter.rest_data["Timeslots"].update({"EMS_Discharge_start_time_slot_1": start, "EMS_Discharge_end_time_slot_1": finish})
        return True

    async def clear(kind, slot):
        """A spare slot turned off, as land()."""
        rest.inverter.rest_data["Timeslots"].update({EMS_SLOT_KEYS[kind].format(end, slot): "00:00:00" for end in ("start", "end")})
        return True

    rest.set_ems_discharge_slot1 = AsyncMock(side_effect=land)
    rest.clear_ems_slot = AsyncMock(side_effect=clear)
    return base, component, rest


def test_ems_discharge_slot_put_back_to_the_whole_day(my_predbat=None):
    """
    The EMS's discharge slot 1 is put back to 00:00-23:59, as GE Cloud does, as the plant cannot discharge outside it (#6497).

    The capture's own slot is 07:00-12:59. It is written once, then left alone while it reads the whole day.
    """
    base, component, rest = _ems_slot_component()
    assert run_async(component.run(seconds=0, first=True)) is True
    rest.set_ems_discharge_slot1.assert_called_once_with("00:00:00", "23:59:00")
    run_async(component.run(seconds=GIVTCP_POLL_SECONDS, first=False))
    assert rest.set_ems_discharge_slot1.call_count == 1, "a slot at the whole day is left alone"

    # Moved again, by hand or by another controller: put back on the next poll, but only on a poll
    for key, value in (("EMS_Discharge_start_time_slot_1", "01:00:00"), ("EMS_Discharge_end_time_slot_1", "22:00:00")):
        rest.set_ems_discharge_slot1.reset_mock()
        rest.inverter.rest_data["Timeslots"][key] = value
        run_async(component.run(seconds=GIVTCP_POLL_SECONDS + 1, first=False))
        assert not rest.set_ems_discharge_slot1.called, "nothing is written between polls"
        run_async(component.run(seconds=GIVTCP_POLL_SECONDS * 2, first=False))
        rest.set_ems_discharge_slot1.assert_called_once_with("00:00:00", "23:59:00")

    # Entities named by hand with givtcp_automatic off drive the EMS just the same, one of them being enough
    base, component, rest = _ems_slot_component(automatic=False)
    base.args["charge_start_time"] = ["select.predbat_givtcp_0_charge_start_time"]
    run_async(component.run(seconds=0, first=True))
    rest.set_ems_discharge_slot1.assert_called_once_with("00:00:00", "23:59:00")
    print("PASS: the EMS discharge slot 1 is put back to the whole day")
    return 0


def test_ems_discharge_slot_left_alone_when_not_in_control(my_predbat=None):
    """The EMS's discharge slot 1 is not written unless Predbat controls that EMS and has just read a slot 1 from it (#6497)."""

    def written(component, rest):
        """Whether a first poll writes the slot."""
        run_async(component.run(seconds=0, first=True))
        return rest.set_ems_discharge_slot1.called

    # Nothing is known about control until Predbat has read its settings: read only may be on
    base, component, rest = _ems_slot_component(control=False)
    assert not written(component, rest), "written before Predbat's settings were read"

    for read_only, charge, export, expected in ((True, True, True, False), (False, False, False, False), (False, True, False, True)):
        base, component, rest = _ems_slot_component()
        base.set_read_only, base.set_charge_window, base.set_export_window = read_only, charge, export
        assert written(component, rest) is expected, "read only {} charge {} export {}".format(read_only, charge, export)

    # Not driven through this component: its entities are published, but no setting names one
    base, component, rest = _ems_slot_component(automatic=False)
    base.args["charge_start_time"] = ["select.givtcp_ce0000g001_charge_start_time_slot_1"]
    assert not written(component, rest), "written to an EMS Predbat does not drive"

    # A slot GivTCP does not report, or cannot read, is not guessed at
    for value in (None, "unknown"):
        blob = _ems_blob()
        blob["Timeslots"]["EMS_Discharge_end_time_slot_1"] = value
        base, component, rest = _ems_slot_component(blob=blob)
        assert not written(component, rest), "written over a slot reported as {}".format(value)

    # A poll the EMS does not answer leaves the last snapshot in place, which is not a reading to act on
    base, component, rest = _ems_slot_component()
    run_async(component.run(seconds=0, first=True))
    rest.set_ems_discharge_slot1.reset_mock()
    rest.inverter.rest_data["Timeslots"]["EMS_Discharge_end_time_slot_1"] = "22:00:00"
    rest.read_data = AsyncMock(return_value=None)
    run_async(component.run(seconds=GIVTCP_POLL_SECONDS, first=False))
    assert not rest.set_ems_discharge_slot1.called, "written from a stale snapshot"

    # An ordinary inverter's discharge slot 1 is Predbat's export window
    base, component, rest = _ems_slot_component(blob=_rest_data_blob(version="3.7.0"))
    assert not written(component, rest), "written to an inverter"
    print("PASS: the EMS discharge slot 1 is left alone when Predbat is not in control of it")
    return 0


def test_ems_discharge_slot_failed_write_is_held_off(my_predbat=None):
    """A discharge slot 1 write that does not land is retried after an hour, doubling to a day, and says so each time (#6497)."""
    base, component, rest = _ems_slot_component()
    rest.set_ems_discharge_slot1 = AsyncMock(return_value=False)
    logged = []
    component.log = logged.append
    clock = {"now": datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)}

    def poll(advance):
        """Move the clock on and poll once; whether the slot was written."""
        clock["now"] += advance
        rest.set_ems_discharge_slot1.reset_mock()
        run_async(component.run(seconds=0, first=False))
        return rest.set_ems_discharge_slot1.called

    with patch.object(GivTCPComponent, "now_utc_exact", new_callable=PropertyMock, side_effect=lambda: clock["now"]):
        assert poll(timedelta(0)), "the first poll writes"
        for hours in (1, 2, 4, 8, 16, 24, 24):
            assert "again in {} hour".format(hours) in [line for line in logged if line.startswith("Warn:") and "discharge slot 1" in line][-1], (hours, logged)
            assert not poll(timedelta(hours=hours) - timedelta(minutes=1)), "held off for {} hours".format(hours)
            assert poll(timedelta(minutes=1)), "tried again after {} hours".format(hours)

        # Put right by hand, the hold is forgotten: a later change is written at once, and a failure starts again at an hour
        timeslots = rest.read_data.return_value["Timeslots"]
        timeslots.update({"EMS_Discharge_start_time_slot_1": "00:00:00", "EMS_Discharge_end_time_slot_1": "23:59:00"})
        assert not poll(timedelta(minutes=1))
        timeslots["EMS_Discharge_end_time_slot_1"] = "22:00:00"
        assert poll(timedelta(minutes=1)), "the old hold must not outlive a slot put right"
        assert not poll(timedelta(minutes=59))
        assert poll(timedelta(minutes=1))
    print("PASS: a failed EMS discharge slot 1 write is held off")
    return 0


def test_ems_spare_slots_turned_off(my_predbat=None):
    """
    The EMS's charge, discharge and export slots 2 and 3 are turned off: it runs them whatever Predbat's plan (#6497).

    The capture charges at 13:00-15:00 and 22:00-00:00 and discharges at 16:00-21:59 and 00:01-03:59; its export slots are off.
    """

    def cleared(rest):
        """The spare slots turned off since the last look, in order."""
        calls = [call.args for call in rest.clear_ems_slot.call_args_list]
        rest.clear_ems_slot.reset_mock()
        return calls

    def poll(component):
        """One poll after the first."""
        run_async(component.run(seconds=GIVTCP_POLL_SECONDS, first=False))

    base, component, rest = _ems_slot_component()
    logged = []
    component.log = logged.append
    run_async(component.run(seconds=0, first=True))
    assert cleared(rest) == [("charge", 2), ("charge", 3), ("discharge", 2), ("discharge", 3)], logged
    assert any("charge slot 2" in line and "13:00-15:00" in line for line in logged), "the owner's window must be in the log: {}".format(logged)
    poll(component)
    assert cleared(rest) == [], "slots already off are left alone"
    rest.inverter.rest_data["Timeslots"]["Export_end_time_slot_3"] = "19:00:00"
    poll(component)
    assert cleared(rest) == [("export", 3)]

    # Not without control of the windows, nor over a slot not reported as a time
    base, component, rest = _ems_slot_component()
    base.set_read_only = True
    run_async(component.run(seconds=0, first=True))
    assert cleared(rest) == [], "written while read only"
    # Only the kinds Predbat controls: in Control charge mode the export slots are the owner's. The discharge slots go with
    # either, as the reserve does
    for charge, export, expected in ((True, False, ["charge", "discharge"]), (False, True, ["discharge", "export"])):
        blob = _ems_blob()
        blob["Timeslots"].update({"Export_start_time_slot_2": "17:00:00", "Export_end_time_slot_2": "19:00:00"})
        base, component, rest = _ems_slot_component(blob=blob)
        base.set_charge_window, base.set_export_window = charge, export
        run_async(component.run(seconds=0, first=True))
        assert sorted({kind for kind, _ in cleared(rest)}) == expected, "charge {} export {}".format(charge, export)
    blob = _ems_blob()
    blob["Timeslots"].update({"EMS_Charge_start_time_slot_2": None, "EMS_Charge_end_time_slot_3": "unknown"})
    base, component, rest = _ems_slot_component(blob=blob)
    run_async(component.run(seconds=0, first=True))
    assert cleared(rest) == [("discharge", 2), ("discharge", 3)]

    # The discharge slots wait for discharge slot 1 to span the day, or the plant would have none to discharge in
    clock = {"now": datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)}
    with patch.object(GivTCPComponent, "now_utc_exact", new_callable=PropertyMock, side_effect=lambda: clock["now"]):
        base, component, rest = _ems_slot_component()
        land = rest.set_ems_discharge_slot1.side_effect
        rest.set_ems_discharge_slot1.side_effect = AsyncMock(return_value=False)
        run_async(component.run(seconds=0, first=True))
        assert cleared(rest) == [], "a refusal ends the poll's writes"
        poll(component)
        assert cleared(rest) == [("charge", 2), ("charge", 3)], "discharge slots cleared before slot 1 spans the day"
        rest.set_ems_discharge_slot1.side_effect = land
        clock["now"] += timedelta(hours=1)
        poll(component)
        assert cleared(rest) == [("discharge", 2), ("discharge", 3)]

        # A slot that cannot be turned off is held off on its own, and one failed ladder is enough for a poll
        base, component, rest = _ems_slot_component()
        clear = rest.clear_ems_slot.side_effect

        async def refuse_charge_2(kind, slot):
            """GivTCP refusing one slot only."""
            return False if (kind, slot) == ("charge", 2) else await clear(kind, slot)

        rest.clear_ems_slot.side_effect = refuse_charge_2
        logged = []
        component.log = logged.append
        run_async(component.run(seconds=0, first=True))
        assert cleared(rest) == [("charge", 2)]
        assert any(line.startswith("Warn:") and "charge slot 2" in line and "again in 1 hour" in line for line in logged), logged
        poll(component)
        assert cleared(rest) == [("charge", 3), ("discharge", 2), ("discharge", 3)]
        clock["now"] += timedelta(minutes=59)
        poll(component)
        assert cleared(rest) == []
        clock["now"] += timedelta(minutes=1)
        poll(component)
        assert cleared(rest) == [("charge", 2)]
        clock["now"] += timedelta(minutes=119)
        poll(component)
        assert cleared(rest) == [], "the second refusal is held off for two hours"
    print("PASS: the EMS's spare slots are turned off")
    return 0


def test_ems_is_not_compared_with_the_previous_configuration(my_predbat=None):
    """The checker leaves an EMS out: the previous automatic configuration drove it as a GE inverter (#6497). Other endpoints are still compared."""
    base, component = _rest_from_fixture(EMS_FIXTURE)
    _mark_discovered(component)
    run_async(component.publish_data())
    component.discovery_slot_map = lambda: {}
    component.discovery_standby = lambda: []
    assert component.check_automatic_config([]) == [], "an EMS must raise no difference warnings"

    # Only the EMS is left out: an ordinary inverter on another endpoint is still compared, so one discovery gave no
    # slot is still reported
    base, component = _make_component(rest_urls=["http://givtcp:8099/REST1", "http://givtcp:8099/REST2"])
    component.rest[0].inverter.rest_data = _ems_blob()
    component.rest[1].inverter.rest_data = _rest_data_blob(version="3.7.0")
    _mark_discovered(component)
    run_async(component.publish_data())
    component.discovery_slot_map = lambda: {}
    component.discovery_standby = lambda: []
    warnings = component.check_automatic_config([])
    assert len(warnings) == 1 and "inverter 1" in warnings[0], "the inverter beside the EMS must still be compared: {}".format(warnings)
    print("PASS: an EMS is not compared with the previous automatic configuration")
    return 0


def test_givtcp_component(my_predbat=None):
    """
    ======================================================================
    GIVTCP COMPONENT TEST SUITE
    ======================================================================
    """
    print("\n" + "=" * 70)
    print("GIVTCP COMPONENT TEST SUITE")
    print("=" * 70)

    sub_tests = [
        ("init_scalar", test_initialize_scalar, "initialize with a scalar URL"),
        ("init_list", test_initialize_list, "initialize with a list of URLs"),
        ("publish_no_data", test_publish_data_no_status_yet, "publish_data before first read"),
        ("publish_controls", test_publish_data_controls, "publish_data control entities"),
        ("publish_sensors", test_publish_data_sensors, "publish_data sensor entities"),
        ("auto_config_one", test_automatic_config_single_inverter, "automatic_config, one inverter"),
        ("auto_config_two", test_automatic_config_two_inverters, "automatic_config, two inverters"),
        ("parse_entity", test_parse_entity, "_parse_entity"),
        ("number_charge_rate", test_number_event_charge_rate, "number_event charge_rate"),
        ("write_inline", test_write_event_is_applied_inline_not_deferred, "writes applied inline, not deferred"),
        ("switch_charge_enable", test_switch_event_scheduled_charge_enable, "switch_event scheduled_charge_enable"),
        ("switch_toggle_ignored", test_switch_event_toggle_ignored, "switch_event toggle ignored"),
        ("select_charge_start", test_select_event_charge_start_time_preserves_end, "select_event charge_start_time"),
        ("select_discharge_end", test_select_event_discharge_end_time_preserves_start, "select_event discharge_end_time"),
        ("publish_modes", test_publish_data_mode_entities, "publish_data mode/pause entities"),
        ("select_plain", test_select_event_plain_selects_pass_the_value_through, "plain select writes pass through"),
        ("select_pause_start", test_select_event_pause_start_time_preserves_end, "select_event pause_start_time"),
        ("auto_config_pause", test_automatic_config_pause_keys_need_v3_everywhere, "pause keys need v3 everywhere"),
        ("discharge_target_models", test_discharge_target_not_published_for_unsupported_models, "discharge target withheld for unsupported models (#4517)"),
        ("discovery_captures", test_discovery_parsing_against_real_captures, "discovery parsed from real GivTCP captures"),
        ("calibration", test_calibration_detected_per_version, "calibration detected on both versions"),
        ("rate_max_attr", test_rate_entities_carry_the_real_max, "rate entities carry the real max"),
        ("rate_max_unknown", test_rate_entities_omit_max_when_the_rate_is_unknown, "no max advertised when rate unknown"),
        ("discovery_unpublished", test_discovery_keys_are_only_claimed_when_actually_published, "unpublished discovery keys not claimed"),
        ("discovery_published", test_discovery_keys_still_claimed_when_reported, "reported discovery keys still claimed"),
        ("details_recovered", test_recovered_details_publish_without_a_missing_details_warning, "null raw serial still publishes inverter details"),
        ("details_stale_clock", test_unresolved_details_clear_a_stale_clock, "unresolved details clear a stale inverter clock"),
        ("details_no_clock_discovery", test_unresolved_details_do_not_discover_inverter_time, "unresolved details do not discover inverter_time"),
        ("details_no_clock_value", test_resolved_details_without_a_clock_clear_a_stale_clock, "resolved details without a clock clear a stale clock"),
        ("slot_no_status", test_slot_write_before_any_status_is_refused_not_fabricated, "slot write refused with no status"),
        ("slot_with_status", test_slot_write_still_works_once_status_is_known, "slot write preserves the other end"),
        ("dt_not_v2", test_discharge_target_not_published_on_v2, "no discharge target on v2"),
        ("dt_on_v3", test_discharge_target_still_published_on_v3, "discharge target published on v3"),
        ("dt_mixed_fleet", test_discharge_target_needs_v3_on_every_inverter, "discharge target needs v3 everywhere"),
        ("dt_type_match", test_unsupported_model_detected_from_invertor_type, "unsupported model from Invertor_Type"),
        ("dt_gen2_suppressed", test_gen2_hybrid_suppresses_its_export_target, "Gen2 Hybrid suppresses its export target"),
        ("dt_not_claimed", test_discharge_target_not_claimed_for_unsupported_models, "discharge target not claimed for unsupported models"),
        ("dt_raw_model", test_raw_model_matching_is_unchanged, "raw.invertor.model matching unchanged"),
        ("reserve_min_default", test_reserve_entity_min_defaults_to_the_ge_floor, "reserve entity min defaults to 4"),
        ("reserve_min_lower", test_reserve_entity_min_respects_a_lower_battery_min_soc, "lower battery_min_soc respected"),
        ("reserve_min_no_raise", test_reserve_entity_min_is_never_raised_above_the_floor, "higher floor does not raise min"),
        ("voltage_v2", test_battery_voltage_not_published_or_claimed_on_v2, "no battery voltage on v2"),
        ("voltage_v3", test_battery_voltage_published_and_claimed_on_v3, "battery voltage published on v3"),
        ("voltage_no_loop", test_battery_voltage_never_reads_back_its_own_entity, "no self-referential voltage loop"),
        ("missing_control", test_missing_control_field_does_not_abort_the_publish, "missing Control field skipped"),
        ("missing_schedule", test_missing_schedule_flag_is_not_published_as_off, "unknown schedule flag not published"),
        ("fleet_isolation", test_one_bad_snapshot_does_not_starve_the_rest_of_the_fleet, "one bad inverter does not starve others"),
        ("no_rest_in_inverter", test_inverter_does_no_rest_read, "Inverter does no REST read at all"),
        ("time_options", test_arbitrary_minute_time_is_a_valid_option, "every minute is a valid time option"),
        ("unknown_control", test_unknown_entity_write_logged_not_crashed, "unknown control entity write"),
        ("unknown_inverter", test_unknown_inverter_index_write_logged_not_crashed, "out-of-range inverter index write"),
        ("run_first", test_run_first_call_polls_and_configures, "run() first call"),
        ("run_version", test_run_detects_givtcp_version, "run() detects GivTCP_Version"),
        ("run_no_data", test_run_reports_failure_until_data_arrives, "run() reports failure until data arrives"),
        ("power_ignore", test_automatic_config_respects_power_ignore, "automatic_config respects power_ignore"),
        ("soc_kw_binding", test_automatic_config_uses_soc_kw_not_percent, "automatic_config binds soc_kw"),
        ("write_exception", test_write_event_exception_does_not_propagate, "write exception contained"),
        ("discovered_count", test_automatic_config_counts_discovered_inverters_not_configured_urls, "num_inverters counts discovered inverters"),
        ("discovered_mapping", test_automatic_config_keeps_the_live_endpoint_in_its_own_slot, "live endpoint keeps its own slot"),
        ("discovered_none", test_automatic_config_skipped_when_nothing_was_discovered, "no config when nothing discovered"),
        ("discovery_drops_dead", test_dead_endpoint_is_not_polled_after_discovery, "dead endpoint dropped after discovery"),
        ("discovered_pause_gate", test_pause_keys_gated_on_discovered_inverters_only, "pause gate ignores undiscovered endpoints"),
        ("rediscover_late", test_rediscovery_picks_up_an_inverter_that_was_down_at_startup, "late inverter adopted on re-probe"),
        ("rediscover_append", test_rediscovery_keeps_inverter_identity_by_endpoint, "re-probe keeps slot n on endpoint n"),
        ("leading_endpoint_down", test_leading_endpoint_down_does_not_shift_the_fleet, "leading endpoint down does not shift the fleet (#5209)"),
        ("gated_claim_handed_back", test_gated_claim_is_handed_back_when_a_late_endpoint_lacks_the_capability, "gated claim handed back when a late endpoint lacks the capability"),
        ("gap_and_tail_logged", test_gap_and_tail_slots_are_logged_separately, "gap and tail slots logged separately"),
        ("rediscover_no_shrink", test_rediscovery_never_drops_an_inverter_that_stops_answering, "discovered inverters are never dropped"),
        ("rediscover_cheap", test_rediscovery_uses_a_cheap_single_probe, "re-probe uses a single cheap GET"),
        ("rediscover_complete", test_rediscovery_skipped_once_every_endpoint_is_discovered, "no re-probe when fleet is complete"),
        ("poll_fail_health", test_failed_poll_withholds_the_success_timestamp_and_warns, "failed poll warns and withholds success"),
        ("poll_recover", test_success_timestamp_resumes_once_the_poll_recovers, "success resumes after recovery"),
        ("poll_partial_fail", test_one_failing_inverter_withholds_success_for_the_whole_component, "one failing inverter degrades the component"),
        ("poll_placeholder_ok", test_an_endpoint_never_discovered_does_not_withhold_success, "undiscovered placeholder does not degrade"),
        ("charge_enable_publish", test_charge_limit_enable_switch_is_published, "charge target enable published as a switch"),
        ("charge_enable_config", test_charge_limit_enable_is_auto_configured, "charge_limit_enable auto-configured (#4141)"),
        ("charge_enable_write", test_charge_limit_enable_write_hits_the_enable_register, "enable switch writes the enable register"),
        ("charge_enable_absent", test_charge_limit_enable_withheld_when_the_register_is_absent, "enable switch withheld when unreported"),
        ("soc_max_design", test_soc_max_carries_the_design_capacity, "soc_max is the design capacity"),
        ("soh_dod_publish", test_battery_soh_dod_and_combined_scaling_are_published, "soh/dod/combined published"),
        ("dod_override", test_battery_dod_override_is_folded_into_the_scaling, "givtcp_battery_dod override"),
        ("scaling_config", test_battery_scaling_is_auto_configured_from_the_combined_sensor, "battery_scaling auto-configured"),
        ("scaling_user_wins", test_battery_scaling_apps_yaml_value_wins, "apps.yaml battery_scaling wins (#6520)"),
        ("scaling_kept_no_soh", test_battery_scaling_kept_when_no_health_is_reported, "apps.yaml battery_scaling survives with no SoH (#6520)"),
        ("scaling_neutral_default", test_shipped_neutral_battery_scaling_does_not_block_discovery, "shipped battery_scaling 1.0 does not block discovery"),
        ("user_wins_keys", test_user_wins_keys_treat_only_a_real_correction_as_the_users, "only a real battery_scaling correction is the user's"),
        ("aio_identified",test_all_in_one_is_identified_from_the_device_type_code, "All-in-One identified from its device type code"),
        ("aio_usable_scaling", test_all_in_one_scaling_defaults_to_the_usable_capacity, "All-in-One scaling defaults to 13.5 kWh usable (#6520)"),
        ("no_design_cap", test_no_design_capacity_falls_back_to_the_reported_one, "missing design capacity falls back"),
        ("soh_v3_stack", test_battery_soh_reads_the_v3_stacked_layout, "soh read from v3 stacked layout"),
        ("soh_clamp", test_battery_soh_is_clamped_at_full_health, "soh clamped at 1.0"),
        ("soh_not_design_ratio", test_soh_is_not_derived_from_the_two_design_figures, "soh not derived from design figures"),
        ("rate_tolerance", test_rate_write_tolerance_uses_the_real_max_rate, "rate write tolerance uses real max rate"),
        ("pause_unsupported_publish", test_pause_entities_withheld_when_the_inverter_has_no_pause, "no pause entities without pause registers"),
        ("pause_unsupported_config", test_pause_keys_not_auto_configured_without_pause_support, "pause keys unclaimed without pause registers"),
        ("pause_mode_only", test_pause_mode_kept_when_only_the_time_window_is_missing, "pause_mode kept when only slots are missing"),
        ("pause_mixed_support", test_pause_gate_needs_pause_support_on_every_inverter, "pause needs support on every inverter"),
        ("friendly_names", test_every_published_entity_has_a_friendly_name, "every published entity has a friendly name"),
        ("friendly_names_per_inverter", test_friendly_names_are_not_written_back_into_the_shared_tables, "friendly names are per-inverter copies"),
        ("friendly_names_complete", test_every_control_and_sensor_has_a_friendly_name_defined, "friendly name table covers every entity"),
        ("energy_today_publish", test_energy_today_sensors_are_published_and_claimed, "day energy totals published and claimed"),
        ("energy_today_absent", test_energy_today_keys_not_claimed_when_unreported, "energy totals unclaimed when unreported"),
        ("energy_today_user_wins", test_energy_today_keys_keep_the_users_own_sensors, "an apps.yaml energy sensor wins over auto-config"),
        ("energy_extra", test_extra_energy_figures_are_published_but_not_claimed, "battery flows and lifetime totals published, not claimed"),
        ("automatic_off", test_automatic_config_can_be_turned_off, "givtcp_automatic can be turned off"),
        ("fleet_no_shrink", test_automatic_config_keeps_a_manually_configured_inverter, "num_inverters is never shrunk (#5029)"),
        ("fleet_grows", test_automatic_config_still_grows_the_fleet, "num_inverters still grows past apps.yaml"),
        ("fleet_tail_untouched", test_automatic_config_leaves_the_undiscovered_slot_untouched, "slots past discovery are left as configured"),
        ("discovery_shape", test_build_discovery_shape, "build_discovery record shape"),
        ("record_online_url", _test_record_connection_online_url, "record is local, online and carries its URL"),
        ("record_offline", _test_record_offline_when_stale, "record offline when stale or unanswered"),
        ("record_gateway_two", _test_record_gateway_two_aios, "Gateway with two AIOs reported as a gateway"),
        ("record_gateway_one", _test_record_gateway_one_aio_not_driven, "Gateway with one AIO never driven"),
        ("record_gateway_no_sections", _test_record_gateway_without_aio_sections, "Gateway AIO count from the Gateway"),
        ("record_gateway_one_missing", _test_record_gateway_one_aio_section_missing, "one-AIO Gateway before its AIO section"),
        ("record_gateway_capture", _test_record_from_real_gateway_capture, "real Gateway capture reported as a gateway"),
        ("legacy_pure", _test_legacy_bindings_is_pure, "_legacy_bindings is pure"),
        ("automatic_opts_in", _test_automatic_opts_in, "automatic_config opts in to the coordinator"),
        ("automatic_off_no_opt_in", _test_automatic_off_does_not_opt_in, "givtcp_automatic off does not opt in"),
        ("no_coordinator", _test_no_coordinator_warns_once, "no coordinator warns once"),
        ("checker_matches", _test_checker_matches, "checker: matching args"),
        ("checker_known", _test_checker_known_difference_is_info, "checker: known difference is Info"),
        ("checker_warn", _test_checker_unexpected_is_warn, "checker: unexpected difference is Warn"),
        ("checker_never_raises", _test_checker_never_raises, "checker never raises"),
        ("checker_dummied", _test_checker_dummied_is_info, "checker: dummied setting is Info"),
        ("checker_standby_site", _test_checker_standby_skips_site, "checker: standby skips site totals"),
        ("checker_user_kept", _test_checker_user_kept_value_is_info, "checker: the user's kept value is Info"),
        ("run_opt_in_first", _test_run_opts_in_before_reporting, "opts in before its first report"),
        ("rediscovered_online", _test_rediscovered_endpoint_online, "rediscovered endpoint online at once"),
        ("discovery_hybrid", test_build_discovery_reports_hybrid_from_the_inverter_type, "build_discovery reports hybrid from Invertor_Type"),
        ("discovery_rate_max", test_build_discovery_uses_device_rate_max, "build_discovery uses the per-device rate max"),
        ("discovery_only_discovered", test_build_discovery_only_discovered_endpoints, "build_discovery reports only discovered endpoints"),
        ("discovery_regardless_of_automatic", test_build_discovery_reports_regardless_of_automatic, "build_discovery reports with automatic off"),
        ("discovery_serial_fallback", test_build_discovery_falls_back_to_rest_api_without_a_serial, "device_id falls back to the REST URL"),
        ("discovery_flags", test_build_discovery_flags_follow_the_same_probes_as_automatic_config, "rest_v3/reports_soh flags follow automatic_config()'s own probes"),
        ("discovery_capabilities_constant", test_build_discovery_capabilities_are_the_constant_even_without_probes, "capabilities always carries the seven keys; empty flags omitted"),
        ("discovery_entities_v2_omit", test_build_discovery_entities_omit_what_v2_never_publishes, "v2 catalogue omits entities never published"),
        ("discovery_entities_v3_include", test_build_discovery_entities_include_what_v3_actually_publishes, "v3 catalogue includes entities actually published"),
        ("discovery_round_trip", test_build_discovery_round_trips_through_the_coordinator, "build_discovery round-trips through the real Coordinator"),
        ("discovery_completeness", test_build_discovery_record_rebuilds_the_ge_row, "record rebuilds the GE row"),
        ("discovery_agreement", test_build_discovery_record_agrees_with_automatic_config, "record agrees with automatic_config()"),
        ("discovery_two_inverters", test_build_discovery_two_inverters_get_their_own_entities, "two inverters, two records, distinct entity ids"),
        ("discovery_bound_only", test_build_discovery_entities_are_only_what_automatic_config_binds, "entities hold only what automatic_config() binds"),
        ("discovery_power_ignore", test_build_discovery_power_ignore_keeps_the_power_entities, "power_ignore leaves the power entities in the record"),
        ("discovery_mixed_fleet", test_build_discovery_mixed_fleet_is_described_per_device, "mixed v3/v2 fleet described per device"),
        ("discovery_soc_max_rating", test_build_discovery_soc_max_rating_only_when_givtcp_reports_it, "soc_max rating only from GivTCP's own Battery_Capacity_kWh"),
        ("discovery_write_and_poll_sleep", test_givtcp_write_and_poll_sleep_matches_the_ge_row, "write_and_poll_sleep is the GE row's 10"),
        ("discovery_report_failure_contained", test_report_discovery_failure_does_not_degrade_component_health, "a build_discovery failure is contained, not left to degrade health"),
        ("discovery_rediscovery_ordering", test_rediscovered_inverter_is_reported_only_once_its_entities_exist, "rediscovered inverter reported only once its entities exist"),
        ("discovery_partial_replaced", test_a_partial_first_report_is_replaced_once_the_inverter_fills_it_in, "a partial first report is replaced, an unchanged one is not re-filed"),
        ("export_limit_published", test_export_limit_sensor_is_published, "export_limit sensor published from Export_Limit"),
        ("export_limit_zero", test_export_limit_zero_is_not_a_limit, "a 0 export limit is not a limit"),
        ("export_limit_bad_reading", test_export_limit_bad_reading_is_not_a_limit, "a bad export limit reading is not a limit"),
        ("export_limit_zero_apps_yaml", test_export_limit_zero_with_apps_yaml_value, "an apps.yaml export_limit with a 0 register"),
        ("export_limit_unreported", test_export_limit_not_published_or_claimed_when_unreported, "unreported export limit is neither published nor claimed"),
        ("export_limit_auto", test_export_limit_auto_configured_when_apps_yaml_is_silent, "export_limit auto-configured when apps.yaml is silent"),
        ("export_limit_user_wins", test_export_limit_apps_yaml_value_wins, "apps.yaml export_limit wins, mismatch noted"),
        ("export_limit_no_note", test_export_limit_no_mismatch_note_when_values_agree, "no mismatch note when values agree"),
        ("export_limit_mixed_fleet", test_export_limit_mismatch_noted_in_a_mixed_fleet, "stale export_limit noted in a mixed fleet, advice holds there"),
        ("temperature_history_follows", test_battery_temperature_history_follows_battery_temperature, "battery_temperature_history follows battery_temperature (#6193)"),
        ("temperature_history_unreported", test_battery_temperature_history_left_alone_when_unreported, "battery_temperature_history left to apps.yaml when unreported"),
        ("temperature_history_first_endpoint", test_battery_temperature_history_from_the_first_answering_endpoint, "history from the first answering endpoint, handed back on lapse"),
        ("discovery_temperature_history", test_build_discovery_temperature_history_on_the_first_record_only, "site-wide temperature history on the first record only"),
        ("site_total_source_state_store", test_site_total_source_follows_the_state_store, "grid-CT totals come from an endpoint whose entity exists"),
        ("discovery_temperature_mixed_fleet", test_build_discovery_temperature_history_mixed_fleet, "temperature history follows battery_temperature per device in a mixed fleet"),
        ("ems_publish", test_ems_publishes_its_schedule_and_site_readings, "EMS publishes its own slots and the site's readings (#6497)"),
        ("ems_load_reset", test_ems_load_today_holds_through_a_split_midnight_reset, "EMS load_today holds through a split midnight reset"),
        ("ems_coordinator", test_ems_drives_the_plant_as_one_gee_inverter, "EMS drives the plant as one GEE inverter, AC3s on standby"),
        ("ems_writes", test_ems_writes_reach_the_ems_slots, "EMS writes reach the EMS slots and target"),
        ("ems_discharge_slot", test_ems_discharge_slot_put_back_to_the_whole_day, "EMS discharge slot 1 put back to 00:00-23:59"),
        ("ems_discharge_slot_control", test_ems_discharge_slot_left_alone_when_not_in_control, "EMS discharge slot 1 only written while Predbat controls that EMS"),
        ("ems_discharge_slot_hold", test_ems_discharge_slot_failed_write_is_held_off, "failed EMS discharge slot 1 write held off, doubling to a day"),
        ("ems_spare_slots", test_ems_spare_slots_turned_off, "EMS slots 2 and 3 turned off, as Predbat only uses slot 1"),
        ("ems_checker", test_ems_is_not_compared_with_the_previous_configuration, "EMS not compared with the previous configuration"),
    ]

    sub_tests.append(("client_on_event_loop", test_client_calls_run_on_the_event_loop, "client calls awaited on the event loop, component sessions"))

    passed = 0
    failed = 0
    for key, test_func, description in sub_tests:
        print(f"\n[{key}] {description}")
        print("-" * 70)
        try:
            result = test_func(my_predbat)
            if result:
                print(f"FAILED: {key}")
                failed += 1
            else:
                print(f"PASSED: {key}")
                passed += 1
        except Exception as e:
            print(f"EXCEPTION in {key}: {e}")
            import traceback

            traceback.print_exc()
            failed += 1

    print("\n" + "=" * 70)
    print(f"RESULTS: {passed} passed, {failed} failed out of {len(sub_tests)} tests")
    print("=" * 70)

    return failed > 0
