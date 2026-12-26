"""Offline regressions for entity regexes that don't match at startup."""

import unittest
from datetime import datetime, timezone
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

from config import CONFIG_ITEMS
from predbat import PredBat
from userinterface import UserInterface
from utils import is_debug_excluded_key

FREE_SESSION_PATTERN = "re:(event.test_free_.*)"
FREE_SESSION_ENTITY = "event.test_free_session"


class DiscoveryProbe(UserInterface):
    """Exercise real configuration methods against synthetic HA state."""

    def __init__(self, args):
        """Attach synthetic configuration and an initially empty HA state cache."""
        self.args = args.copy()
        self.unmatched_args = {}
        self._pending_discovery = {}
        self._discovery_next_retry = 0
        self._discovery_retries_remaining = 0
        self.prediction_started = False
        self.states = {}
        self.log = Mock()
        self._invalidate_log_secret_pattern = Mock()
        self.get_state_wrapper = Mock(side_effect=self.read_state)

    def read_state(self, entity_id=None, attribute=None):
        """Return the synthetic state cache or one entity attribute."""
        if entity_id is None:
            return self.states
        return self.states.get(entity_id, {}).get(attribute)

    def prepare_timer(self):
        """Stub unrelated timer work, keeping discovery and validation retry wiring real."""
        self.ha_interface = SimpleNamespace(websocket_active=True, db_primary=False, states_refresh_pending=False)
        self.update_pending = False
        self.check_entity_refresh = Mock()
        self.validate_config_retries_remaining = 0
        self.validate_config_next_retry_time = None
        self.validate_config_check_retry = MethodType(PredBat.validate_config_check_retry, self)
        self.dynamic_load_car_poll = Mock()
        self.car_charging_now_poll = Mock()
        self.octopus_cap_poll = Mock()
        self.load_user_config = Mock()
        self.validate_config = Mock(return_value=0)
        self.validate_config_schedule_retry = Mock()
        self.update_pred = Mock()
        self.create_entity_list = Mock()
        self.expose_config = Mock()
        self.config_index = {item["name"]: item for item in CONFIG_ITEMS}
        self.inverter_data_last_fetch = None
        self.quick_inverter_data_update = Mock()


class RegexRecoveryTests(unittest.TestCase):
    """Cover bounded retry, startup compatibility and recovery into real consumers."""

    def test_free_session_recovers_on_timer(self):
        """Warn once, defer during prediction and pass the recovered zero-rate slot to planning."""
        with patch("userinterface.time.monotonic", return_value=0) as clock:
            probe = DiscoveryProbe({"octopus_free_session": FREE_SESSION_PATTERN, "watch_list": ["{octopus_free_session}"]})
            probe.prepare_timer()
            probe.now_utc = datetime(2026, 11, 21, 12, tzinfo=timezone.utc)
            start, end = "2026-11-21T13:00:00+00:00", "2026-11-21T14:00:00+00:00"
            priced_slots = []
            probe.update_pred.side_effect = lambda scheduled: priced_slots.extend(PredBat.fetch_octopus_sessions(probe)[0])
            probe.auto_config()
            probe.auto_config(final=True)
            probe.auto_config(final=True)
            self.assertNotIn("octopus_free_session", probe.args)
            self.assertEqual(probe.unmatched_args, {"octopus_free_session": FREE_SESSION_PATTERN})
            probe.log.assert_called_once()
            self.assertIn("disabled for now; will retry up to four times", probe.log.call_args.args[0])
            self.assertEqual(PredBat.fetch_octopus_sessions(probe)[0], [])
            probe.get_state_wrapper.reset_mock()
            clock.return_value = 59
            PredBat.update_time_loop(probe, None)
            probe.get_state_wrapper.assert_not_called()
            clock.return_value = 60
            PredBat.update_time_loop(probe, None)
            probe.get_state_wrapper.assert_called_once()
            probe.log.assert_called_once()
            probe.states = {FREE_SESSION_ENTITY: {"events": [{"start": start, "end": end, "code": None}]}}
            clock.return_value = 359
            PredBat.update_time_loop(probe, None)
            probe.get_state_wrapper.assert_called_once()
            clock.return_value = 360
            probe.prediction_started = True
            PredBat.update_time_loop(probe, None)
            probe.get_state_wrapper.assert_called_once()
            probe.update_pred.assert_not_called()
            probe.prediction_started = False
            PredBat.update_time_loop(probe, None)
            clock.return_value = 660
            PredBat.update_time_loop(probe, None)
            self.assertEqual(probe.get_state_wrapper.call_count, 3)
            probe.get_state_wrapper.assert_called_with(entity_id=FREE_SESSION_ENTITY, attribute="events")
            self.assertEqual(probe.args["octopus_free_session"], FREE_SESSION_ENTITY)
            self.assertEqual(priced_slots, [{"start": start, "end": end, "rate": 0}])
            self.assertFalse(probe.unmatched_args)
            self.assertEqual(probe.watch_list, [FREE_SESSION_ENTITY])
            probe.update_pred.assert_called_once_with(scheduled=False)
            probe.validate_config.assert_called_once()

    def test_reported_tariff_forecast_and_carbon_settings_recover(self):
        """Restore the scalar settings reported in #6299 in one discovery pass."""
        keys = ("metric_octopus_import", "metric_octopus_export", "pv_forecast_today", "pv_forecast_tomorrow", "carbon_intensity")
        with patch("userinterface.time.monotonic", return_value=0) as clock:
            probe = DiscoveryProbe({key: "re:(sensor.{})".format(key) for key in keys})
            probe.prepare_timer()
            probe.auto_config(final=True)
            self.assertEqual(probe.args, {})
            self.assertEqual(set(probe.unmatched_args), set(keys))
            probe.states = {"sensor." + key: {} for key in keys}
            probe.get_state_wrapper.reset_mock()
            clock.return_value = 60
            PredBat.update_time_loop(probe, None)
            probe.get_state_wrapper.assert_called_once_with()
            self.assertEqual([probe.get_arg(key, indirect=False) for key in keys], ["sensor." + key for key in keys])
            self.assertFalse(probe.unmatched_args)
            probe.update_pred.assert_called_once_with(scheduled=False)

    def test_partial_containers_recover_without_rematching_siblings(self):
        """Handle nested missing members across both startup passes and multiple retries."""
        with patch("userinterface.time.monotonic", return_value=0) as clock:
            probe = DiscoveryProbe({"sensors": ["re:sensor.early_.*", {"first": "re:sensor.first", "second": "re:sensor.second"}]})
            probe.states = {"sensor.early_original": {}}
            probe.auto_config()
            self.assertEqual(probe.args["sensors"], ["sensor.early_original", {"first": None, "second": None}])
            probe.auto_config(final=True)
            self.assertFalse(probe.unmatched_args)
            probe.states = {"sensor.early_other": {}, "sensor.first": {}}
            clock.return_value = 60
            self.assertTrue(probe.retry_entity_discovery())
            self.assertEqual(probe.args["sensors"], ["sensor.early_original", {"first": "sensor.first", "second": None}])
            probe.states = {"sensor.second": {}}
            clock.return_value = 360
            self.assertTrue(probe.retry_entity_discovery())
            self.assertEqual(probe.args["sensors"], ["sensor.early_original", {"first": "sensor.first", "second": "sensor.second"}])
            self.assertFalse(probe._pending_discovery)

    def test_missing_stock_patterns_stop_retrying(self):
        """Stock defaults for absent hardware never cause indefinite polling or repeated warnings."""
        stock_energy = "re:(sensor.myenergi_zappi_[0-9a-z]+_charge_added_session|sensor.wallbox_portal_added_energy)"
        stock_planned = "re:(sensor.wallbox_portal_status_description|sensor.myenergi_zappi_[0-9a-z]+_plug_status)"
        with patch("userinterface.time.monotonic", return_value=0) as clock:
            probe = DiscoveryProbe({"car_charging_energy": stock_energy, "car_charging_planned": [stock_planned], "octopus_free_session": FREE_SESSION_PATTERN})
            probe.prepare_timer()
            probe.auto_config()
            self.assertEqual(probe.args["car_charging_planned"], [None])
            probe.auto_config(final=True)
            self.assertEqual(probe.args, {"car_charging_planned": [None]})
            self.assertNotIn("car_charging_planned", probe.unmatched_args)
            probe.get_state_wrapper.reset_mock()
            probe.log.reset_mock()
            for tick in (60, 360, 660, 960, 1260, 1860):
                clock.return_value = tick
                PredBat.update_time_loop(probe, None)
            self.assertEqual(probe.get_state_wrapper.call_count, 4)
            self.assertFalse(probe._pending_discovery)
            self.assertEqual(probe.unmatched_args["car_charging_energy"], stock_energy)
            probe.log.assert_not_called()
            probe.update_pred.assert_not_called()

    def test_explicit_override_or_deletion_cancels_retry(self):
        """Never restore the saved regex after the setting is edited or removed."""
        for value in (None, "event.explicit"):
            with self.subTest(value=value), patch("userinterface.time.monotonic", return_value=0) as clock:
                probe = DiscoveryProbe({"octopus_free_session": FREE_SESSION_PATTERN})
                probe.auto_config(final=True)
                probe.set_arg("octopus_free_session", value)
                probe.get_state_wrapper.reset_mock()
                clock.return_value = 60
                self.assertFalse(probe.retry_entity_discovery())
                probe.get_state_wrapper.assert_not_called()
                self.assertEqual(probe.args.get("octopus_free_session"), value)
                self.assertFalse(probe.unmatched_args)

    def test_component_replacement_is_not_overwritten(self):
        """Some integrations assign into args directly; honour their replacement too."""
        with patch("userinterface.time.monotonic", return_value=0) as clock:
            probe = DiscoveryProbe({"octopus_free_session": FREE_SESSION_PATTERN, "sensors": ["re:sensor.late"]})
            probe.auto_config(final=True)
            probe.args["octopus_free_session"] = "event.component"
            probe.args["sensors"][0] = "sensor.component"
            probe.get_state_wrapper.reset_mock()
            clock.return_value = 60
            self.assertFalse(probe.retry_entity_discovery())
            probe.get_state_wrapper.assert_not_called()
            self.assertEqual(probe.args, {"octopus_free_session": "event.component", "sensors": ["sensor.component"]})
            self.assertFalse(probe.unmatched_args)

    def test_retry_state_is_private_and_cleared_on_reset(self):
        """A reset cancels discovery, and private retry state does not enter debug dumps."""
        probe = DiscoveryProbe({"octopus_free_session": FREE_SESSION_PATTERN})
        probe.auto_config(final=True)
        PredBat.reset(probe)
        self.assertFalse(probe.unmatched_args)
        self.assertFalse(probe._pending_discovery)
        self.assertEqual(probe._discovery_retries_remaining, 0)
        self.assertEqual(probe._discovery_next_retry, 0)
        for key in ("_pending_discovery", "_discovery_next_retry", "_discovery_retries_remaining"):
            self.assertTrue(is_debug_excluded_key(key), key)


def run_regex_recovery_tests(my_predbat):
    """Register isolated regressions with the canonical Predbat runner."""
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(RegexRecoveryTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return not result.wasSuccessful()
