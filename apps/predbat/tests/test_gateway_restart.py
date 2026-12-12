# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
"""Tests for the Predbat Gateway's inverter restart switch (GatewayMQTT._send_inverter_restart and its binding)."""

import asyncio
import json
import threading
from unittest.mock import MagicMock

import gateway_status_pb2 as pb
from gateway import GIVENERGY_RESTART_REGISTER, GIVENERGY_RESTART_VALUE, GatewayMQTT
from tests.test_gateway import TestAutomaticConfig

SERIAL = "CE123456789"
RESTART_ENTITY = "switch.predbat_gateway_456789_restart_inverter"


class TestGatewayRestart:
    """The restart switch: published and bound for a single-phase GivEnergy inverter only, and sent once as register 163 = 100."""

    def _make_gateway(self, model="", inv_type=None, serials=(SERIAL,)):
        """A configured gateway whose publishes are captured, with the given model and type on every inverter."""
        fixture = TestAutomaticConfig()
        gw = fixture._make_gateway()
        status = pb.GatewayStatus()
        status.device_id = "pbgw_test"
        status.timestamp = 1741789200
        for serial in serials:
            inv = fixture._make_inverter(status, serial=serial, inv_type=inv_type)
            inv.model = model
        gw._last_status = status
        gw.automatic_config()
        gw.base.set_read_only = False
        gw.gateway_display_only = False
        gw._mqtt_client = object()
        gw._mqtt_connected = True
        gw.topic_command = "predbat/devices/pbgw_test/command"
        gw._command_lock = threading.Lock()
        gw._command_id = 0
        gw.get_state_wrapper = MagicMock(return_value="off")
        gw._published = []

        async def fake_publish_raw(topic, payload, retain=False):
            """Record the publish instead of sending it."""
            gw._published.append((topic, json.loads(payload)))
            return True

        gw._publish_raw = fake_publish_raw
        return gw

    def _press(self, gw, service="turn_on", entity_id=RESTART_ENTITY):
        """Call the switch handler as a service call would."""
        asyncio.run(gw.switch_event(entity_id, service))

    def test_restart_value_is_never_factory_reset(self):
        """Register 163 takes 100 to restart and 1 to factory reset: only the restart value is ever used."""
        assert GIVENERGY_RESTART_REGISTER == 163
        assert GIVENERGY_RESTART_VALUE == 100

    def test_binds_restart_switch_for_givenergy(self):
        """A single-phase GivEnergy inverter gets inverter_restart bound to its restart switch."""
        gw = self._make_gateway()
        assert gw._args["inverter_restart"] == [RESTART_ENTITY]

    def test_no_restart_for_three_phase(self):
        """A 3-phase GivEnergy unit uses another register map, so it gets no restart switch."""
        gw = self._make_gateway(model="Hybrid 3ph")
        assert gw._args["inverter_restart"] is None

    def test_mixed_fleet_binds_per_inverter(self):
        """Only the units that can be restarted get a switch; the rest are None in their slot."""
        fixture = TestAutomaticConfig()
        gw = fixture._make_gateway()
        status = pb.GatewayStatus()
        status.device_id = "pbgw_test"
        fixture._make_inverter(status, serial="CE123456789")
        three_phase = fixture._make_inverter(status, serial="CH2330G098")
        three_phase.model = "Hybrid 3ph"
        gw._last_status = status
        gw.automatic_config()
        bound = dict(zip(gw._inverter_slot_serials, gw._args["inverter_restart"]))
        assert bound == {"CE123456789": RESTART_ENTITY, "CH2330G098": None}

    def test_discovery_entities_match_binding(self):
        """The discovery record names the same restart switch, and leaves it out where there is none."""
        gw = self._make_gateway()
        inv = gw._last_status.inverters[0]
        assert gw._discovery_entities(inv, 0, 1)["inverter_restart"]["entity_id"] == RESTART_ENTITY
        inv.model = "Hybrid 3ph"
        assert "inverter_restart" not in gw._discovery_entities(inv, 0, 1)

    def test_supports_restart(self):
        """Only a single-phase GivEnergy battery inverter can be restarted: not a 3-phase unit, a coordinator or another make."""
        inv = pb.GatewayStatus().inverters.add()
        inv.type = pb.INVERTER_TYPE_GIVENERGY
        assert GatewayMQTT._supports_restart(inv)
        inv.model = "AC 3ph"
        assert not GatewayMQTT._supports_restart(inv)
        inv.model = ""
        inv.type = pb.INVERTER_TYPE_GIVENERGY_EMS
        assert not GatewayMQTT._supports_restart(inv)
        inv.type = pb.INVERTER_TYPE_GIVENERGY_GATEWAY
        assert not GatewayMQTT._supports_restart(inv)
        assert not GatewayMQTT._supports_restart(None)

    def test_turn_on_sends_one_restart(self):
        """Turning the switch on publishes a single write of 100 to register 163 for that inverter, and the switch reads off again."""
        gw = self._make_gateway()
        self._press(gw)
        assert len(gw._published) == 1
        topic, payload = gw._published[0]
        assert topic == "predbat/devices/pbgw_test/command"
        assert payload["command"] == "write_register"
        assert payload["address"] == 163
        assert payload["value"] == 100
        assert payload["serial"] == SERIAL
        assert payload["command_id"].startswith("PBAT")
        gw.dashboard_item.assert_any_call(RESTART_ENTITY, "off", attributes={"friendly_name": "Restart Inverter", "icon": "mdi:restart"}, app="gateway")

    def test_turn_on_bypasses_the_journal(self):
        """The restart is not entered in the command journal, which would resend it while no clean ack arrives."""
        gw = self._make_gateway()
        gw.publish_command = MagicMock(side_effect=AssertionError("the restart must not go through publish_command"))
        self._press(gw)
        assert len(gw._published) == 1

    def test_turn_off_sends_nothing(self):
        """Turning the switch off does nothing: it is an action, not a state."""
        gw = self._make_gateway()
        self._press(gw, service="turn_off")
        assert gw._published == []

    def test_read_only_sends_nothing(self):
        """In read-only mode the restart is not sent."""
        gw = self._make_gateway()
        gw.base.set_read_only = True
        self._press(gw)
        assert gw._published == []

    def test_not_connected_sends_nothing(self):
        """With the MQTT connection down the restart is not sent."""
        gw = self._make_gateway()
        gw._mqtt_connected = False
        self._press(gw)
        assert gw._published == []

    def test_display_only_sends_nothing(self):
        """A display-only Hub is never written to."""
        gw = self._make_gateway()
        gw.gateway_display_only = True
        self._press(gw)
        assert gw._published == []

    def test_three_phase_sends_nothing(self):
        """A restart addressed to a 3-phase unit is refused, even if its switch is called."""
        gw = self._make_gateway(model="Hybrid 3ph")
        self._press(gw)
        assert gw._published == []
