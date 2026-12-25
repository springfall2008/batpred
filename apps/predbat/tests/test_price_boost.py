"""Price-triggered vehicle Boost with fake Octopus and real Hub protobufs."""

import unittest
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
        """An open Hub session cannot identify a guest or override a disconnected vehicle."""
        self.events = [HOUR]
        self.state = "SMART_CONTROL_NOT_AVAILABLE"
        self.assertTrue(self.ev.session_active)
        await self.tick()
        self.assertEqual(self.actions, [])
        self.hub._send_ev_command.assert_not_called()
        self.assertIsNone(self.ctrl.owner)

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
