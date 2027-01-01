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
        self.route["fallback"] = 12.5
        self.assertEqual(self.pb.fetch_export_rates()[1435], 12.5)
        self.assertEqual(self.pb.dashboard_item.call_args.kwargs["state"], "fallback")
        self.route.update(supplier="fixed", rate=0)
        self.assertEqual(self.pb.fetch_export_rates()[1435], 0)
        self.assertEqual(self.pb.dashboard_item.call_args.kwargs["state"], "fixed")
        self.post.assert_called_once()

    def test_revoked_during_refresh(self):
        """A retired tariff also loses the right to supply its fallback."""
        self.route["fallback"] = 8
        self.post.return_value.status_code = 409
        with self.assertRaises(PermissionError):
            self.pb.fetch_export_rates()
        self.assertEqual(self.pb.dashboard_item.call_args.kwargs["state"], "unavailable")

    def test_wrong_home(self):
        """Reject a copied route before leaving the process."""
        self.pb.args["user_id"] = "different"
        with self.assertRaises(ValueError):
            self.pb.fetch_export_rates()
        self.post.assert_not_called()


def run_directional_tariff_tests(my_predbat):
    """Run the independent pricing regressions in the standard quick suite."""
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(DirectionalTariffTest))
    return not result.wasSuccessful()
