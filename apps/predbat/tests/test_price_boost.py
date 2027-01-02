"""Price-triggered vehicle Boost with fake Octopus and real Hub protobufs."""

import unittest
from datetime import datetime, timedelta, timezone
from car_charger_control import DirectPriceCharge
from types import SimpleNamespace
from unittest.mock import AsyncMock
from gateway import GatewayMQTT, PriceBoost, _ev_timestamp, pb

START = "2026-12-25T11:00:00Z"
END = "2026-12-25T12:00:00Z"
HOUR = {"start": START, "end": END}


class PriceTests(unittest.IsolatedAsyncioTestCase):
    """Exercise price eligibility, metering and cancellation without live commands."""

    def setUp(self):
        """Create a stopped vehicle and an open Hub transaction."""
        self.now = int(_ev_timestamp(START))
        self.ctrl = PriceBoost()
        self.status = pb.GatewayStatus(timestamp=self.now)
        inv = self.status.inverters.add(serial="a", connected=True)
        inv.grid.power_w = -1500
        inv.energy.grid_import_today_wh = 5000
        self.ev = self.status.ev_chargers.add(connected=True, charge_point_id="c", session_active=True, status="SuspendedEV", current_limit_a=32, max_current_a=32)
        self.hub = SimpleNamespace(
            gateway_device_id="hub",
            _price_boost=self.ctrl,
            _last_status=self.status,
            _last_ev_status=self.status,
            _inverter_slot_serials=["a"],
            gateway_shared_ct=False,
            gateway_integrate_power=False,
            gateway_evc_control=False,
            gateway_display_only=False,
            _mqtt_connected=True,
            _ev_control_cp_id="c",
            _ev_charger_status=lambda cp: self.ev,
            _ev_control_read_only=lambda: False,
            wall_time=lambda: self.now,
            _send_ev_command=AsyncMock(return_value=True),
            log=lambda message: None,
        )
        self.events = []
        self.rate = dict(valid_from=START, valid_to=END, value_inc_vat=4)
        self.info = dict(status="LIVE", suspended=False, is_charger=False)
        self.actions = []
        self.state = "SMART_CONTROL_CAPABLE"
        self.api = SimpleNamespace(
            on_component_loop=self.handover,
            tariffs={"import": dict(tariffCode="IOG", data=[self.rate])},
            is_intelligent_go_tariff=lambda code: True,
            account_id="a",
            intelligent_devices={"id": self.info},
            billing_credit_events=lambda: self.events,
            async_graphql_query=self.query,
        )
        self.storage = SimpleNamespace(load=AsyncMock(return_value=None), save=AsyncMock(return_value=True))

    async def handover(self, task, **kwargs):
        """Run the supplier request on the test loop."""
        return await task

    async def query(self, query, context, **kwargs):
        """Simulate supplier status and record mutations."""
        if "mutation" in query:
            start = "action: BOOST" in query
            self.actions.append("boost" if start else "cancel")
            self.state = "BOOSTING" if start else "SMART_CONTROL_CAPABLE"
            return {"updateBoostCharge": {"id": "id"}}
        return {"devices": [{"id": "id", "status": {"isSuspended": False, "currentState": self.state}}]}

    async def tick(self, price=4, seconds=0):
        """Advance both the poll clock and the Hub sample."""
        self.now += seconds
        self.status.timestamp = self.now
        await self.ctrl.tick(self.hub, self.api, self.storage, price)

    async def test_component_entry(self):
        """Check component entry."""
        components = {"storage": self.storage, "octopus": self.api}
        self.hub.base = SimpleNamespace(components=SimpleNamespace(get_component=components.get), predbat_mode="Control charge")
        self.hub.get_arg = lambda *args, **kwargs: 4
        self.hub._auto_configured = self.hub._gateway_online = True
        await GatewayMQTT._price_boost_tick(self.hub)
        await GatewayMQTT._price_boost_tick(self.hub, stopping=True)
        self.assertEqual(self.actions, ["boost", "cancel"])

    async def test_preflight_profile_and_restore(self):
        """Check preflight profile and restore."""
        self.events = [HOUR]
        self.status.inverters[0].grid.power_w = -10000
        await self.tick()
        self.assertEqual(self.actions, [])
        self.ev.current_limit_a = self.hub._send_ev_command.await_args.args[1]["current_a"]
        await self.tick(seconds=60)
        await self.tick(None, 60)
        self.assertEqual(self.actions, ["boost", "cancel"])
        self.assertEqual(self.hub._send_ev_command.await_args.args[1]["current_a"], 32)

    async def test_backoff_cancels_and_restores_after_power_stops(self):
        """A rate-limited poll must not block a cancellation mutation or raise the limit while drawing."""
        self.events = [HOUR]
        self.status.inverters[0].grid.power_w = -10000
        await self.tick()
        self.ev.current_limit_a = self.hub._send_ev_command.await_args.args[1]["current_a"]
        await self.tick(seconds=60)
        self.ev.power_w = 4000

        async def backoff(query, context, returns_data=True):
            """Mirror the Octopus poll backoff exemption for mutations."""
            if returns_data:
                return None
            return await self.query(query, context)

        self.api.async_graphql_query = backoff
        await self.tick(None, 60)
        self.assertEqual(self.actions, ["boost", "cancel"])
        self.assertEqual(self.hub._send_ev_command.await_count, 1)
        self.ev.power_w = 0
        await self.tick(None, 60)
        self.hub._send_ev_command.assert_awaited_with("c", {"action": "SetChargingProfile", "current_a": 32})
        self.assertEqual(self.actions, ["boost", "cancel"])

    async def test_failed_cancel_retains_ownership(self):
        """Keep retrying a failed cancellation even if polling times out."""
        await self.tick()
        self.api.async_graphql_query = AsyncMock(side_effect=[TimeoutError(), None, None, {"updateBoostCharge": {"id": "id"}}])
        await self.tick(None, 60)
        self.assertTrue(self.ctrl.owner["boost"])
        await self.tick(None, 60)
        self.assertIsNone(self.ctrl.owner)
        for call in self.api.async_graphql_query.await_args_list[1::2]:
            self.assertIn("action: CANCEL", call.args[0])
            self.assertFalse(call.kwargs["returns_data"])

    async def test_plugged_but_vehicle_unavailable(self):
        """One restart for a paused vehicle, then local control without a supplier mutation."""
        self.events = [HOUR]
        self.state = "SMART_CONTROL_NOT_AVAILABLE"
        await self.tick()
        self.hub._send_ev_command.assert_awaited_with("c", {"action": "RemoteStopTransaction"})
        self.ev.session_active = False
        self.ev.status = "Preparing"
        await self.tick(seconds=60)
        self.hub._send_ev_command.assert_awaited_with("c", {"action": "RemoteStartTransaction", "id_tag": "predbat"})
        self.ev.session_active = True
        self.ev.status = "Charging"
        self.ev.power_w = 7000
        self.ev.session_secs = 59
        await self.tick(seconds=60)
        self.assertEqual(self.hub._send_ev_command.await_count, 2)
        self.ev.session_secs += 60
        await self.tick(None, 60)
        self.hub._send_ev_command.assert_awaited_with("c", {"action": "RemoteStopTransaction"})
        self.assertEqual(self.actions, [])

    async def test_guest_without_session(self):
        """An idle plugged-in guest gets one local start. A different transaction is never stopped."""
        self.ev.session_active = False
        self.ev.status = "Preparing"
        for state in (None, "BOOSTING", "SMART_CONTROL_CAPABLE", "SMART_CONTROL_IN_PROGRESS"):
            self.state = state
            await self.tick()
        self.hub._send_ev_command.assert_not_called()
        self.state = "SMART_CONTROL_NOT_AVAILABLE"
        await self.tick()
        self.hub._send_ev_command.assert_awaited_once_with("c", {"action": "RemoteStartTransaction", "id_tag": "predbat"})
        self.ev.session_active = True
        self.ev.session_secs = 10
        await self.tick(None, 300)
        self.assertEqual(self.hub._send_ev_command.await_count, 1)
        self.assertEqual(self.actions, [])

    async def test_guest_cannot_override_charge(self):
        """No local takeover of an active charge or an unplugged connector."""
        self.state = "SMART_CONTROL_NOT_AVAILABLE"
        self.ev.status = "Charging"
        self.ev.power_w = 7100
        await self.tick()
        self.ev.status = "Available"
        self.ev.session_active = False
        self.ev.power_w = 0
        await self.tick()
        self.hub._send_ev_command.assert_not_called()

    def direct(self, provider, driver, handle):
        """Bind actual provider methods to fake transports."""
        component = SimpleNamespace(
            price_save=AsyncMock(return_value=True),
            storage=self.storage,
            base=SimpleNamespace(predbat_mode="Control charge", components=SimpleNamespace(get_component=lambda name: self.api)),
            charger_control_read_only_now=lambda: False,
            charger_control_force_holds={},
            charger_control_guest=False,
            charger_control_state={},
            charger_control_active=False,
            charger_control_chargers=lambda: [("c", handle)],
            charger_control_connected=lambda obj: True,
            price_poll_seconds=lambda: 60,
            log=lambda message: None,
            now_utc_exact=datetime.fromtimestamp(self.now, timezone.utc),
        )
        for name in ("price_snapshot", "price_start", "price_restore"):
            setattr(component, name, getattr(driver, name).__get__(component))
        self.state = "SMART_CONTROL_NOT_AVAILABLE"
        self.direct_ctrl = DirectPriceCharge(provider)
        return component

    async def delayed_feedback(self, component):
        """The first control tick still has the idle reading from before the command."""
        now = component.now_utc_exact
        await self.direct_ctrl.tick(component, now + timedelta(seconds=60), 4)
        self.assertIsNotNone(self.direct_ctrl.owner)
        self.assertFalse(self.direct_ctrl.owner["ending"])
        self.assertFalse(self.direct_ctrl.blocked)
        component.price_save.assert_awaited_once()

    async def test_zappi_delayed_feedback(self):
        """Keep the original Eco+ mode until Fast is reported, then restore on a price rise."""
        from myenergi import MyEnergiAPI

        ev = SimpleNamespace(online=True, mode="Eco+", power_w=0, boost_active=False)
        component = self.direct("myenergi", MyEnergiAPI, ev)
        component.enable_controls = component.automatic_zappi = True
        component.plugged_state = lambda obj: "on"
        component.transport = SimpleNamespace(set_mode=AsyncMock())
        now = component.now_utc_exact
        await self.direct_ctrl.tick(component, now, 4)
        await self.delayed_feedback(component)
        component.transport.set_mode.assert_awaited_once_with(ev, "Fast")
        ev.mode = "Fast"
        await self.direct_ctrl.tick(component, now + timedelta(seconds=120), 4)
        self.assertIsNotNone(self.direct_ctrl.owner)
        self.rate["value_inc_vat"] = 5
        await self.direct_ctrl.tick(component, now + timedelta(seconds=180), 4)
        component.transport.set_mode.assert_awaited_with(ev, "Eco+")
        self.assertEqual(component.transport.set_mode.await_count, 2)
        self.assertIsNone(self.direct_ctrl.owner)

    async def test_wallbox_early_end(self):
        """A lost resume response and a restart must not turn an old paused sample into a successful stop."""
        from wallbox import WallboxAPI

        ev = SimpleNamespace(paused=True, charging=False, power_w=0)
        component = self.direct("wallbox", WallboxAPI, ev)
        component.charger_control_unplugged = lambda obj: False
        component.api_id = lambda obj: "w"
        component.transport = SimpleNamespace(resume=AsyncMock(side_effect=TimeoutError()), pause=AsyncMock())
        now = component.now_utc_exact
        with self.assertRaises(TimeoutError):
            await self.direct_ctrl.tick(component, now, 4)
        recovered = DirectPriceCharge("wallbox")
        recovered.restore({"price_charge": self.direct_ctrl.owner.copy()})
        await recovered.tick(component, now + timedelta(seconds=60), None)
        self.assertIsNotNone(recovered.owner)
        component.transport.pause.assert_not_awaited()
        ev.paused, ev.charging = False, True
        await recovered.tick(component, now + timedelta(seconds=120), None)
        await recovered.tick(component, now + timedelta(seconds=180), None)
        component.transport.resume.assert_awaited_once_with("w")
        component.transport.pause.assert_awaited_once_with("w")
        self.assertIsNone(recovered.owner)

    async def test_zappi_budget_and_mode(self):
        """Restore Eco+ before the import budget runs out, including other appliances."""
        from myenergi import MyEnergiAPI

        ev = SimpleNamespace(online=True, mode="Eco+", power_w=0, boost_active=False)
        component = self.direct("myenergi", MyEnergiAPI, ev)
        component.enable_controls = component.automatic_zappi = True
        component.plugged_state = lambda obj: "on"
        component.transport = SimpleNamespace(set_mode=AsyncMock())
        component.get_arg = lambda *args, **kwargs: ["sensor.import"]
        self.events = [HOUR]
        now = component.now_utc_exact
        component.get_state_wrapper = lambda entity, raw=False, **kwargs: {"last_changed": now.isoformat()} if raw else 5
        await self.direct_ctrl.tick(component, now, 0)
        component.transport.set_mode.assert_awaited_once_with(ev, "Fast")
        ev.mode = "Fast"
        now += timedelta(seconds=60)
        component.get_state_wrapper = lambda entity, raw=False, **kwargs: {"last_changed": now.isoformat()} if raw else 20
        await self.direct_ctrl.tick(component, now, 0)
        component.transport.set_mode.assert_awaited_with(ev, "Eco+")
        ev.mode = "Eco+"
        self.events.append({"start": END, "end": "2026-12-25T13:00:00Z"})
        now = component.now_utc_exact + timedelta(hours=1)
        await self.direct_ctrl.tick(component, now, 0)
        component.transport.set_mode.assert_awaited_with(ev, "Fast")
        self.assertEqual(self.actions, [])

    async def test_wallbox_price(self):
        """A paused Wallbox is resumed and paused again."""
        from wallbox import WallboxAPI

        ev = SimpleNamespace(paused=True, charging=False, power_w=0)
        component = self.direct("wallbox", WallboxAPI, ev)
        component.charger_control_unplugged = lambda obj: False
        component.api_id = lambda obj: "w"
        component.transport = SimpleNamespace(resume=AsyncMock(), pause=AsyncMock())
        await self.direct_ctrl.tick(component, component.now_utc_exact, 4)
        await self.delayed_feedback(component)
        component.transport.resume.assert_awaited_once_with("w")
        ev.charging = True
        await self.direct_ctrl.tick(component, component.now_utc_exact + timedelta(seconds=120), None)
        component.transport.pause.assert_awaited_once_with("w")

    async def test_hypervolt_price(self):
        """A stopped Hypervolt is released then stopped again."""
        from hypervolt import HypervoltAPI, HypervoltCharger, apply_snapshot, release_command
        import time

        ev = HypervoltCharger("c", pilot_status="B", last_message=self.now - 1)
        apply_snapshot(ev, {"release_state": "released"})
        ev.last_message = time.time()
        apply_snapshot(ev, {"max_current": 32000})
        component = self.direct("hypervolt", HypervoltAPI, ev)
        component.send_command = AsyncMock()
        await self.direct_ctrl.tick(component, component.now_utc_exact, 4)
        await self.delayed_feedback(component)
        await self.direct_ctrl.tick(component, component.now_utc_exact + timedelta(seconds=110), None)
        self.assertIsNotNone(self.direct_ctrl.owner)
        component.send_command.assert_awaited_once_with(ev, release_command(True))
        apply_snapshot(ev, {"release_state": "default"})
        await self.direct_ctrl.tick(component, component.now_utc_exact + timedelta(seconds=120), None)
        component.send_command.assert_awaited_with(ev, release_command(False))

    async def test_ohme_price(self):
        """An Ohme temporarily in Max Charge gets its target restored."""
        from ohme import OhmeAPI, OhmeApiClient

        ev = OhmeApiClient("test", "test", log=lambda message: None)
        ev.serial = "ohme"
        ev._make_request = AsyncMock(side_effect=[[{"mode": "SMART_CHARGE", "appliedRule": {"id": "rule", "targetPercent": 75}}], {}, True, [{"mode": "MAX_CHARGE"}], {}, True, True])
        component = self.direct("ohme", OhmeAPI, ev)
        component.client = ev
        component.charger_mode = OhmeAPI.charger_mode.__get__(component)
        component.charger_target = OhmeAPI.charger_target.__get__(component)
        component.price_poll_seconds = OhmeAPI.price_poll_seconds.__get__(component)
        now = component.now_utc_exact
        await ev.async_get_charge_session()
        ev.last_success_timestamp = now - timedelta(seconds=1)
        await self.direct_ctrl.tick(component, now, 4)
        await self.delayed_feedback(component)
        self.assertEqual(ev._make_request.await_count, 3)
        await ev.async_get_charge_session()
        await self.direct_ctrl.tick(component, now + timedelta(seconds=120), 4)
        self.assertIsNotNone(self.direct_ctrl.owner)
        self.rate["value_inc_vat"] = 5
        await self.direct_ctrl.tick(component, now + timedelta(seconds=180), 4)
        self.assertIsNone(self.direct_ctrl.owner)
        writes = [call for call in ev._make_request.await_args_list if call.args[0] != "GET"]
        self.assertEqual([call.args[0] for call in writes], ["PUT", "PUT", "PATCH"])
        self.assertTrue(writes[0].args[1].endswith("max-charge?enabled=true"))
        self.assertTrue(writes[1].args[1].endswith("max-charge?enabled=false"))
        self.assertEqual(writes[2].kwargs["data"], {"targetPercent": 75})

    async def test_ohme_pending_release(self):
        """Unknown mode and an old session cannot settle a release before Max Charge is visible."""
        from ohme import OhmeAPI, ChargerMode, ChargerStatus

        ev = SimpleNamespace(serial="ohme", status=ChargerStatus.PLUGGED_IN, power=SimpleNamespace(watts=0), async_max_charge=AsyncMock(), async_set_target=AsyncMock())
        component = self.direct("ohme", OhmeAPI, ev)
        now = component.now_utc_exact
        ev.last_success_timestamp = now - timedelta(seconds=1)
        component.charger_mode = lambda: ChargerMode.SMART_CHARGE
        component.charger_target = lambda: 75
        await self.direct_ctrl.tick(component, now, 4)
        await self.direct_ctrl.tick(component, now + timedelta(seconds=180), None)
        self.assertIsNotNone(self.direct_ctrl.owner)
        component.charger_mode = lambda: None
        await self.direct_ctrl.tick(component, now + timedelta(seconds=240), None)
        self.assertIsNotNone(self.direct_ctrl.owner)
        ev.async_max_charge.assert_awaited_once_with(True)
        component.charger_mode = lambda: ChargerMode.MAX_CHARGE
        ev.last_success_timestamp = now + timedelta(seconds=360)
        await self.direct_ctrl.tick(component, ev.last_success_timestamp, None)
        ev.async_max_charge.assert_awaited_with(False)
        ev.async_set_target.assert_awaited_once_with(target_percent=75)
        self.assertIsNone(self.direct_ctrl.owner)

    async def test_wallbox_unconfirmed_start(self):
        """A still paused car after a full poll plus latency is left alone without repeated resumes."""
        from wallbox import WallboxAPI

        ev = SimpleNamespace(paused=True, charging=False, power_w=0)
        component = self.direct("wallbox", WallboxAPI, ev)
        component.price_poll_seconds = lambda: 120
        component.charger_control_unplugged = lambda obj: False
        component.api_id = lambda obj: "w"
        component.transport = SimpleNamespace(resume=AsyncMock(), pause=AsyncMock())
        now = component.now_utc_exact
        await self.direct_ctrl.tick(component, now, 4)
        await self.direct_ctrl.tick(component, now + timedelta(seconds=120), 4)
        self.assertIsNotNone(self.direct_ctrl.owner)
        await self.direct_ctrl.tick(component, now + timedelta(seconds=240), 4)
        self.assertIsNone(self.direct_ctrl.owner)
        await self.direct_ctrl.tick(component, now + timedelta(seconds=360), 4)
        component.transport.resume.assert_awaited_once_with("w")
        component.transport.pause.assert_not_awaited()

    async def test_zappi_manual_change(self):
        """Never claim a later manual Fast charge after the driver selects another mode."""
        from myenergi import MyEnergiAPI

        ev = SimpleNamespace(online=True, mode="Eco+", power_w=0, boost_active=False)
        component = self.direct("myenergi", MyEnergiAPI, ev)
        component.enable_controls = component.automatic_zappi = True
        component.plugged_state = lambda obj: "on"
        component.transport = SimpleNamespace(set_mode=AsyncMock())
        now = component.now_utc_exact
        await self.direct_ctrl.tick(component, now, 4)
        ev.mode = "Eco"
        await self.direct_ctrl.tick(component, now + timedelta(seconds=60), 4)
        self.assertIsNone(self.direct_ctrl.owner)
        ev.mode = "Fast"
        await self.direct_ctrl.tick(component, now + timedelta(seconds=120), None)
        component.transport.set_mode.assert_awaited_once_with(ev, "Fast")

    async def test_gecloud_price(self):
        """Start and stop only a freshly polled GE Cloud charger."""
        from gecloud import GECloudDirect

        component = self.direct("gecloud", GECloudDirect, "id")
        component.evc_status_polled_at = {"id": component.now_utc_exact}
        component.status_poll_seconds = 300
        component.evc_status_current = lambda uuid: True
        component.evc_device = {"id": {"status": "Preparing"}}
        component.charger_control_send = AsyncMock()
        await self.direct_ctrl.tick(component, component.now_utc_exact, 4)
        component.charger_control_send.assert_awaited_once_with("id", True, 0)
        component.evc_device["id"]["status"] = "Charging"
        await self.direct_ctrl.tick(component, component.now_utc_exact, None)
        component.charger_control_send.assert_awaited_with("id", False, 0)

    async def test_gecloud_slow_poll(self):
        """A pre-start reading is inconclusive until the next scheduled GE Cloud poll."""
        from gecloud import GECloudDirect

        component = self.direct("gecloud", GECloudDirect, "id")
        component.price_poll_seconds = GECloudDirect.price_poll_seconds.__get__(component)
        component.evc_status_current = GECloudDirect.evc_status_current.__get__(component)
        component.status_poll_seconds = 1800
        start = component.now_utc_exact
        component.evc_status_polled_at = {"id": start - timedelta(minutes=10)}
        component.evc_command_at = {}
        component.evc_device = {"id": {"status": "Preparing"}}
        component.charger_control_send = AsyncMock()
        await self.direct_ctrl.tick(component, start, 4)
        component.charger_control_send.assert_awaited_once_with("id", True, 0)
        component.evc_command_at["id"] = start
        for minutes in (5, 10, 15, 20):
            component.now_utc_exact = start + timedelta(minutes=minutes)
            if minutes == 20:
                component.evc_status_polled_at["id"] = component.now_utc_exact
                component.evc_device["id"]["status"] = "Charging"
            await self.direct_ctrl.tick(component, component.now_utc_exact, 4)
            self.assertIsNotNone(self.direct_ctrl.owner)
            component.charger_control_send.assert_awaited_once_with("id", True, 0)
        component.now_utc_exact += timedelta(minutes=5)
        self.rate["value_inc_vat"] = 5
        await self.direct_ctrl.tick(component, component.now_utc_exact, 4)
        component.charger_control_send.assert_awaited_with("id", False, 0)
        self.assertIsNone(self.direct_ctrl.owner)

    async def test_local_poll_failure(self):
        """A missing supplier poll cannot start a charge or interrupt an owned Wallbox."""
        from wallbox import WallboxAPI

        ev = SimpleNamespace(paused=True, charging=False, power_w=0)
        component = self.direct("wallbox", WallboxAPI, ev)
        component.charger_control_unplugged = lambda obj: False
        component.api_id = lambda obj: "w"
        component.transport = SimpleNamespace(resume=AsyncMock(), pause=AsyncMock())
        now = component.now_utc_exact
        await self.direct_ctrl.tick(component, now, 4)
        ev.charging = True
        self.api.async_graphql_query = AsyncMock(side_effect=[None, TimeoutError(), False])
        for minute in (1, 2, 3):
            await self.direct_ctrl.tick(component, now + timedelta(minutes=minute), 4)
            self.assertIsNotNone(self.direct_ctrl.owner)
            component.transport.pause.assert_not_awaited()
        self.api.async_graphql_query = self.query
        self.state = "SMART_CONTROL_CAPABLE"
        await self.direct_ctrl.tick(component, now + timedelta(minutes=4), 4)
        component.transport.resume.assert_awaited_once_with("w")
        component.transport.pause.assert_awaited_once_with("w")

    async def test_hub_poll_failure(self):
        """Keep a running local transaction during backoff, but still stop at the price boundary."""
        self.ev.session_active = False
        self.ev.status = "Preparing"
        self.state = "SMART_CONTROL_NOT_AVAILABLE"
        await self.tick()
        self.ev.session_active = True
        self.ev.status = "Charging"
        self.ev.power_w = 7000
        self.api.async_graphql_query = AsyncMock(side_effect=[TimeoutError(), None])
        for seconds in (60, 120):
            self.ev.session_secs = seconds
            await self.tick(seconds=60)
            self.assertFalse(self.ctrl.owner["ending"])
            self.hub._send_ev_command.assert_awaited_once_with("c", {"action": "RemoteStartTransaction", "id_tag": "predbat"})
        self.rate["value_inc_vat"] = 5
        self.ev.session_secs += 60
        await self.tick(seconds=60)
        self.hub._send_ev_command.assert_awaited_with("c", {"action": "RemoteStopTransaction"})

    async def test_hub_suspended_during_charge(self):
        """A definite suspension must end a local charge even if the cached device is still live."""
        self.ev.session_active = False
        self.ev.status = "Preparing"
        self.state = "SMART_CONTROL_NOT_AVAILABLE"
        await self.tick()
        self.ev.session_active = True
        self.ev.session_secs = 60
        self.ev.power_w = 7000
        self.ev.status = "Charging"
        self.api.async_graphql_query = AsyncMock(return_value={"devices": [{"id": "id", "status": {"isSuspended": True, "currentState": self.state}}]})
        await self.tick(seconds=60)
        self.hub._send_ev_command.assert_awaited_with("c", {"action": "RemoteStopTransaction"})

    async def test_supplier_poll_failure(self):
        """An owned Boost survives a missing poll but is still cancelled when the price rises."""
        await self.tick()
        self.api.async_graphql_query = AsyncMock(side_effect=[None, TimeoutError(), {"updateBoostCharge": {"id": "id"}}])
        await self.tick(seconds=180)
        self.assertTrue(self.ctrl.owner["boost"])
        self.assertFalse(self.ctrl.owner["ending"])
        self.rate["value_inc_vat"] = 5
        await self.tick(seconds=60)
        self.assertIn("action: CANCEL", self.api.async_graphql_query.await_args.args[0])
        self.assertIsNone(self.ctrl.owner)

    async def test_gecloud_pending_stop(self):
        """Pre-command readings cannot start another charge or prevent a timely stop."""
        from gecloud import GECloudDirect

        component = self.direct("gecloud", GECloudDirect, "id")
        component.status_poll_seconds = 1800
        now = component.now_utc_exact
        component.evc_status_polled_at = {"id": now - timedelta(minutes=31)}
        component.evc_status_current = lambda uuid: True
        component.evc_device = {"id": {"status": "Preparing"}}
        component.charger_control_send = AsyncMock()
        await self.direct_ctrl.tick(component, now, 4)
        component.charger_control_send.assert_not_awaited()
        component.evc_status_polled_at["id"] = now
        await self.direct_ctrl.tick(component, now, 4)
        component.charger_control_send.assert_awaited_once_with("id", True, 0)
        component.evc_status_current = lambda uuid: False
        component.now_utc_exact += timedelta(minutes=5)
        self.assertFalse(component.price_snapshot("id")["start"])
        await self.direct_ctrl.tick(component, component.now_utc_exact, None)
        component.charger_control_send.assert_awaited_with("id", False, 0)

    async def test_direct_refusals(self):
        """No start for ambiguous, missing meter, busy, offline or unknown supplier state."""
        from wallbox import WallboxAPI

        ev = SimpleNamespace(paused=True, charging=False, power_w=0)
        component = self.direct("wallbox", WallboxAPI, ev)
        component.price_start = AsyncMock()
        now = component.now_utc_exact
        component.get_arg = lambda *args, **kwargs: None
        self.events = [HOUR]
        await self.direct_ctrl.tick(component, now, 4)
        self.events = []
        self.state = None
        await self.direct_ctrl.tick(component, now, 4)
        self.state = "SMART_CONTROL_NOT_AVAILABLE"
        ev.power_w = 1000
        await self.direct_ctrl.tick(component, now, 4)
        ev.power_w = 0
        component.charger_control_connected = lambda obj: False
        await self.direct_ctrl.tick(component, now, 4)
        component.charger_control_connected = lambda obj: True
        component.charger_control_chargers = lambda: [("a", ev), ("b", ev)]
        await self.direct_ctrl.tick(component, now, 4)
        component.price_start.assert_not_called()
        self.assertEqual(self.actions, [])

    async def test_threshold_and_price_change(self):
        """Check threshold and price change."""
        for price in (None, False, 3.99):
            await self.tick(price)
        self.assertEqual(self.actions, [])
        await self.tick()
        await self.tick(seconds=60)
        self.rate["value_inc_vat"] = 4.01
        await self.tick(seconds=60)
        self.assertEqual(self.actions, ["boost", "cancel"])
        self.hub._send_ev_command.assert_not_called()

    async def test_no_conflicts(self):
        """Check no conflicts."""
        for key, value in (("is_charger", True), ("suspended", True), ("planned_dispatches", [HOUR])):
            self.info[key] = value
            await self.tick()
            self.info[key] = False
        self.info["planned_dispatches"] = []
        self.state = "BOOSTING"
        await self.tick()
        self.state = "SMART_CONTROL_CAPABLE"
        self.storage.save.return_value = False
        await self.tick()
        self.assertEqual(self.actions, [])

    async def test_stale_data(self):
        """Check stale data."""
        await self.tick()
        self.now += 180
        await self.ctrl.tick(self.hub, self.api, self.storage, 4)
        self.assertEqual(self.actions, ["boost", "cancel"])

    async def test_joined_only_and_throttle(self):
        """Check joined only and throttle."""
        self.rate["value_inc_vat"] = 30
        await self.tick()
        self.assertEqual(self.actions, [])
        self.events = [HOUR]
        await self.tick(0)
        inv = self.status.inverters[0]
        inv.grid.power_w = -17000
        inv.energy.grid_import_today_wh += 300
        self.ev.power_w = 7000
        await self.tick(0, 60)
        amps = self.hub._send_ev_command.await_args.args[1]["current_a"]
        self.assertTrue(6 <= amps < 32)
        self.ev.current_limit_a = amps
        inv.energy.grid_import_today_wh = 20500
        await self.tick(0, 60)
        self.assertEqual(self.actions, ["boost", "cancel"])
        self.assertEqual(self.hub._send_ev_command.await_count, 1)
        self.ev.power_w = 0
        await self.tick(0, 60)
        self.assertEqual(self.hub._send_ev_command.await_args.args[1]["current_a"], 32)

    async def test_late_start(self):
        """Check late start."""
        self.events = [HOUR]
        await self.tick(seconds=300)
        await self.tick(seconds=60)
        self.assertEqual(self.actions, [])

    def test_separate_budgets_and_reset(self):
        """Check separate budgets and reset."""
        spans = [HOUR, {"start": END, "end": "2026-12-25T13:00:00Z"}]

        def amps(seconds, imported):
            """Read the allowed current at this point in the hour."""
            now = self.now + seconds
            return self.ctrl.allowance(now, spans, (now, imported, 1000), self.ev, 32)

        self.assertEqual(amps(0, 100), 32)
        self.assertEqual(amps(60, 0), 0)
        self.assertEqual(amps(3590, 16000), 0)
        self.assertEqual(amps(3610, 16100), 32)

    async def test_negative_price_restart(self):
        """Check negative price restart."""
        self.rate["value_inc_vat"] = -3
        await self.tick(-2)
        self.storage.load.return_value = dict(self.ctrl.owner)
        self.ctrl = PriceBoost()
        await self.tick(None, 60)
        self.assertEqual(self.actions, ["boost", "cancel"])

    async def test_manual_cancel(self):
        """Check manual cancel."""
        await self.tick()
        self.state = "SMART_CONTROL_CAPABLE"
        await self.tick(seconds=180)
        await self.tick(seconds=180)
        self.assertEqual(self.actions, ["boost"])

    async def test_no_write_in_read_only(self):
        """Check no write in read only."""
        self.hub._ev_control_read_only = lambda: True
        await self.tick()
        self.assertEqual(self.actions, [])

    async def test_handover_before_expiry(self):
        """Check handover before expiry."""
        await self.tick(seconds=3400)
        await self.tick(seconds=120)
        self.assertEqual(self.actions, ["boost", "cancel"])


def run_price_boost_tests(my_predbat=None):
    """Run this group in the PredBat test runner."""
    return not unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromTestCase(PriceTests)).wasSuccessful()
