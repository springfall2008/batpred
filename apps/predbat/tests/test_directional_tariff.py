"""Planner input from individual supplier contracts. No external connections."""

from datetime import datetime, timedelta, timezone
import os
import unittest
from unittest.mock import Mock, patch

from fetch import Fetch


def planner(args):
    """Real fetch and basic_rates methods with a synthetic SaaS home and clock."""
    pb = Fetch()
    pb.midnight_utc = datetime(2027, 1, 1, tzinfo=timezone.utc)
    pb.minutes_now = 1435
    pb.now_utc = pb.midnight_utc + timedelta(minutes=pb.minutes_now)
    pb.forecast_minutes = 2880
    pb.args = args
    pb.load_scaling_dynamic = {}
    pb.currency_symbols = ["£", "p"]
    pb.prefix = "predbat"
    pb.get_arg = lambda name, default=None, **kwargs: args.get(name, default)
    pb.get_manual_api = lambda name: []
    pb.resolve_arg = lambda name, value, default: value if value is not None else default
    pb.time_abs_str = str
    pb.dashboard_item = Mock()
    pb.fetch_octopus_rates = Mock(return_value={1435: 22, 1440: 23})
    pb.log = Mock()
    pb.record_status = Mock()
    return pb


def response(pb, direction, revision):
    """Adjacent intervals with a change of price at midnight."""
    midnight = int(pb.midnight_utc.timestamp()) + 86400
    slots = [{"start": midnight - 1800, "end": midnight, "price": -1.25}, {"start": midnight, "end": midnight + 1800, "price": 9.75}]
    return {"direction": direction, "revision": revision, "slots": slots}


class DirectionalTariffTest(unittest.TestCase):
    """A live choice, a disconnected side and an explicit fallback are different decisions."""

    def setUp(self):
        """Leave native rates present to catch accidental precedence inversions."""
        self.route = {"instance_id": "example", "price_key": "synthetic", "revision": "r1", "supplier": "octopus"}
        self.pb = planner({"user_id": "example", "metric_octopus_import": "edf", "metric_octopus_export": "unwanted", "rates_export": [{"rate": 18}], "tariff_directions": {"export": self.route}})
        self.post = Mock()
        self.body = response(self.pb, "export", "r1")
        self.post.return_value.json.return_value = self.body
        self.post.return_value.ok = True
        for context in [patch.dict(os.environ, SUPABASE_URL="https://fake.invalid"), patch("directional_tariff.http_post", self.post)]:
            context.start()
            self.addCleanup(context.stop)

    def test_midnight_and_return_to_native(self):
        """EDF import remains selected even with a second export meter."""
        self.assertEqual(self.pb.fetch_import_rates()[1435], 22)
        prices = self.pb.fetch_export_rates()
        self.assertEqual([prices[i] for i in (1439, 1440, 1469)], [-1.25, 9.75, 9.75])
        self.assertEqual(self.pb.fetch_octopus_rates.call_count, 1)
        self.assertEqual(self.post.call_args.kwargs["json"]["direction"], "export")
        self.assertEqual(self.pb.dashboard_item.call_args.kwargs["state"], "live")
        del self.pb.args["tariff_directions"]
        self.assertEqual(self.pb.fetch_export_rates()[1435], 22)
        self.post.assert_called_once()

    def test_reverse_and_same_supplier(self):
        """Each direction uses its own price key and separate current agreement."""
        self.route["supplier"] = "edf"
        self.pb.args["metric_octopus_import"] = "octopus"
        self.assertEqual(self.pb.fetch_export_rates()[1440], 9.75)
        self.assertEqual(self.pb.fetch_import_rates()[1435], 22)
        self.pb.args["tariff_directions"]["import"] = dict(self.route, revision="r2", price_key="different")
        self.post.return_value.json.return_value = response(self.pb, "import", "r2")
        self.assertEqual(self.pb.fetch_import_rates()[1440], 9.75)
        self.assertEqual(self.post.call_args.kwargs["headers"]["x-tariff-key"], "different")

    def test_stale_gap_changed_revision_wrong_side(self):
        """An unexpected response cannot reactivate an older live supplier."""
        for bad in ({"revision": "r0"}, {"direction": "import"}, {"slots": []}, {"slots": self.body["slots"][1:]}, {"slots": [dict(self.body["slots"][0], end=1)]}):
            self.post.return_value.json.return_value = dict(self.body, **bad)
            with self.assertRaises(ValueError):
                self.pb.fetch_export_rates()
            self.assertEqual(self.pb.dashboard_item.call_args.kwargs["state"], "unavailable")
        self.pb.fetch_octopus_rates.assert_not_called()

    def test_fallback_and_fixed_zero(self):
        """No silent substitution of a saved flat rate behind an explicit live choice."""
        self.post.return_value.ok = False
        self.post.return_value.status_code = 503
        self.route["fallback"] = 12.5
        self.assertEqual(self.pb.fetch_export_rates()[1435], 12.5)
        self.assertEqual(self.pb.dashboard_item.call_args.kwargs["state"], "fallback")
        self.route.update(supplier="fixed", rate=0)
        self.assertEqual(self.pb.fetch_export_rates()[1435], 0)
        self.assertEqual(self.pb.dashboard_item.call_args.kwargs["state"], "fixed")
        self.assertEqual(self.post.call_count, 2)

    def test_revoked_during_refresh(self):
        """A retired tariff also loses the right to supply its fallback."""
        self.route["fallback"] = 8
        self.post.return_value.status_code = 409
        with self.assertRaises(ValueError):
            self.pb.fetch_export_rates()
        self.assertEqual(self.pb.dashboard_item.call_args.kwargs["state"], "unavailable")

    def test_wrong_home(self):
        """Reject a copied route before leaving the process."""
        self.pb.args["user_id"] = "different"
        with self.assertRaises(ValueError):
            self.pb.fetch_export_rates()
        self.post.assert_not_called()

    def test_same_agreement_cache_survives_restart_and_midnight(self):
        """Re-expand absolute intervals, not yesterday's minute offsets. Never store the credential."""
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from storage import StorageLocalFiles
        from http_sync import HttpTimeout

        self.route["fallback"] = 8
        with TemporaryDirectory() as root:
            storage = StorageLocalFiles(root, self.pb.log)
            self.pb.components = Mock()
            self.pb.components.get_component.return_value = storage
            self.pb.midnight_utc = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            self.pb.now_utc = self.pb.midnight_utc + timedelta(minutes=1435)
            self.post.return_value.json.return_value = response(self.pb, "export", "r1")
            self.assertEqual(self.pb.fetch_export_rates()[1435], -1.25)
            self.assertNotIn("synthetic", "".join(p.read_text() for p in (Path(root) / "cache").iterdir()))
            other = planner(self.pb.args)
            other.components = self.pb.components
            other.midnight_utc = self.pb.midnight_utc + timedelta(days=1)
            other.minutes_now = 0
            other.now_utc = other.midnight_utc
            self.post.side_effect = HttpTimeout("private failure with synthetic key")
            self.assertEqual(other.fetch_export_rates()[0], 9.75)
            self.assertEqual(other.dashboard_item.call_args.kwargs["state"], "cached")
            self.assertEqual(self.post.call_count, 3)
            self.assertIn("Timeout", other.record_status.call_args.kwargs["message"])
            self.assertNotIn("synthetic", str(other.log.mock_calls) + str(other.dashboard_item.mock_calls))
            other.minutes_now = 26
            other.now_utc += timedelta(minutes=26)
            self.assertEqual(other.fetch_export_rates()[26], 8)
            self.assertEqual(other.dashboard_item.call_args.kwargs["state"], "fallback")

    def test_rejection_blocks_old_prices_and_fallback(self):
        """A pending refresh, HTTP rejection or mismatched success must invalidate both paths."""
        self.route["fallback"] = 8
        for status, fields in [(200, {"revision": "r2"}), (200, {"direction": "import"}), (401, {}), (403, {}), (409, {})]:
            with self.subTest(status=status, fields=fields):
                self.post.return_value = Mock(ok=True, status_code=200)
                self.post.return_value.json.return_value = self.body
                self.pb.fetch_export_rates()
                self.post.return_value = Mock(ok=status == 200, status_code=status)
                self.post.return_value.json.return_value = dict(self.body, **fields)
                with self.assertRaises(ValueError):
                    self.pb.fetch_export_rates()
                self.post.return_value = Mock(ok=False, status_code=503)
                with self.assertRaises(ValueError):
                    self.pb.fetch_export_rates()
                self.assertEqual(self.pb.dashboard_item.call_args.kwargs["state"], "unavailable")
                self.assertTrue(self.pb.record_status.call_args.kwargs["had_errors"])

    def test_retry_then_invalid_prices(self):
        """Retry once, but never revive cached prices after a gapped or expired response."""
        good = self.post.return_value
        self.post.side_effect = [Mock(ok=False, status_code=502), good]
        self.assertEqual(self.pb.fetch_export_rates()[1435], -1.25)
        self.post.side_effect = None
        self.route["fallback"] = 0
        for slots, reason in [([], "Expired"), ([self.body["slots"][0], dict(self.body["slots"][1], start=1)], "Incomplete"), ([{}], "Malformed")]:
            good.json.return_value = dict(self.body, slots=slots)
            self.assertEqual(self.pb.fetch_export_rates()[1435], 0)
            self.assertIn(reason, self.pb.record_status.call_args.kwargs["message"])
        self.post.return_value = Mock(ok=False, status_code=503)
        self.assertEqual(self.pb.fetch_export_rates()[1435], 0)
        self.route["supplier"] = "edf"
        with self.assertRaises(ValueError):
            self.pb.fetch_export_rates()

    def test_cache_scope_and_compare(self):
        """Separate homes and credentials. Compare edits must never mutate the shared snapshot."""
        self.pb._compare_prices = {}
        self.pb.fetch_export_rates()[1435] = 40
        self.assertEqual(self.pb.fetch_export_rates()[1435], -1.25)
        self.post.assert_called_once()
        self.pb.dashboard_item.assert_not_called()
        self.pb._compare_prices = None
        self.post.return_value = Mock(ok=False, status_code=503)
        for changes in [{"price_key": "other"}, {"revision": "r2"}, {"instance_id": "other"}, {"supplier": "other"}]:
            self.pb.args["tariff_directions"]["export"] = dict(self.route, **changes)
            self.pb.args["user_id"] = changes.get("instance_id", "example")
            with self.assertRaises(ValueError):
                self.pb.fetch_export_rates()

    def test_native_status(self):
        """Distinguish a genuine zero from basic_rates filling an unconfigured export table."""
        for side in ("import", "export"):
            other = "export" if side == "import" else "import"
            rates = "rates_" + side
            metric = "metric_octopus_" + side
            for expected, fixed, sensor in [("unavailable", False, True), ("unavailable", False, False), ("fixed", True, False), ("fallback", True, True)]:
                args = {"tariff_directions": {other: self.route}}
                if sensor:
                    args[metric] = "missing"
                if fixed:
                    args[rates] = [{"rate": 0}]
                pb = planner(args)
                pb.fetch_octopus_rates.return_value = {}
                getattr(pb, "fetch_" + side + "_rates")()
                result = pb.dashboard_item.call_args.kwargs
                self.assertEqual(result["state"], expected)
                self.assertEqual(result["attributes"]["current"], 0 if fixed else None)
                self.assertEqual(result["attributes"]["source"], rates if fixed else metric if sensor else None)


def _planner_cycles(pb):
    """Drive real update_pred, plan_once and sensor acquisition with a stub optimiser and inverter."""
    from tests.test_fetch_sensor_data import _cycle_stubs, _run_fetch

    route = {"instance_id": "example", "price_key": "synthetic", "revision": "r1", "supplier": "octopus", "fallback": 8}
    args = {"user_id": "example", "load_today": "sensor.load_today_test", "rates_import": [{"rate": 25}], "tariff_directions": {"export": route}}
    plans, executions = [], []
    stubs = _cycle_stubs(pb, plans, executions)
    stubs.update(dashboard_item=Mock(), _tariff_cache={}, _tariff_sources={})
    post = Mock()

    def cycles(p):
        """A lost or replaced agreement must not let an earlier plan reach execution."""
        now = int(p.now_utc.timestamp())
        good = {"revision": "r1", "direction": "export", "slots": [{"start": now - 3600, "end": now + 172800, "price": 15}]}
        for status, changes, state, price in [
            (200, {}, "live", 15),
            (503, {}, "cached", 15),
            (200, {"slots": []}, "fallback", 8),
            (200, {}, "live", 15),
            (200, {"revision": "changed"}, "unavailable", None),
            (503, {}, "unavailable", None),
            (200, {}, "live", 15),
        ]:
            post.return_value = Mock(ok=status == 200, status_code=status)
            post.return_value.json.return_value = dict(good, **changes)
            before = len(executions)
            outcome = p.update_pred(scheduled=True)
            report = [c for c in stubs["dashboard_item"].call_args_list if c.args and c.args[0].endswith("_price_source_export")][-1]
            assert report.kwargs["state"] == state, (state, report)
            if price is None:
                assert outcome is None and len(executions) == before and not p.plan_valid
            else:
                assert len(executions) == before + 1 and p.rate_export[p.minutes_now] == price
                assert p.rate_import[p.minutes_now] == 25
                assert state == "cached" or outcome["recomputed"], outcome
        p.args["tariff_directions"] = {"import": dict(route, revision="new")}
        post.return_value = Mock(ok=False, status_code=503)
        before = len(executions)
        assert p.update_pred(scheduled=True) is None and len(executions) == before

    with patch.dict(os.environ, SUPABASE_URL="https://fake.invalid"), patch("directional_tariff.http_post", post):
        _run_fetch(pb, args=args, patches=stubs, call=cycles)


def run_directional_tariff_tests(my_predbat):
    """Run the independent pricing regressions in the standard quick suite."""
    _planner_cycles(my_predbat)
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(DirectionalTariffTest))
    return not result.wasSuccessful()
