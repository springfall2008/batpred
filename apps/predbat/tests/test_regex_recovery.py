"""Offline regressions for late discovery of the Octopus free-session feed."""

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
        self._free_session_pattern = None
        self._free_session_next_retry = 0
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
    """Cover late free-session discovery without changing discovery for other settings."""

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
            self.assertIn("disabled until discovery succeeds; will retry", probe.log.call_args.args[0])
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

    def test_other_patterns_keep_startup_behaviour(self):
        """Missing charger patterns keep their old values and do not trigger polling."""
        stock_energy = "re:(sensor.myenergi_zappi_[0-9a-z]+_charge_added_session|sensor.wallbox_portal_added_energy)"
        stock_planned = "re:(sensor.wallbox_portal_status_description|sensor.myenergi_zappi_[0-9a-z]+_plug_status)"
        probe = DiscoveryProbe({"car_charging_energy": stock_energy, "car_charging_planned": [stock_planned]})
        probe.auto_config()
        self.assertEqual(probe.args, {"car_charging_energy": stock_energy, "car_charging_planned": [None]})
        probe.auto_config(final=True)
        self.assertEqual(probe.args, {"car_charging_planned": [None]})
        self.assertEqual(probe.unmatched_args, {"car_charging_energy": stock_energy})
        probe.get_state_wrapper.reset_mock()
        self.assertFalse(probe.retry_free_session_discovery())
        probe.get_state_wrapper.assert_not_called()

    def test_explicit_override_or_deletion_cancels_retry(self):
        """Never restore the saved regex after the setting is edited or removed."""
        for value in (None, "event.explicit"):
            with self.subTest(value=value), patch("userinterface.time.monotonic", return_value=0) as clock:
                probe = DiscoveryProbe({"octopus_free_session": FREE_SESSION_PATTERN})
                probe.auto_config(final=True)
                probe.set_arg("octopus_free_session", value)
                probe.get_state_wrapper.reset_mock()
                clock.return_value = 60
                self.assertFalse(probe.retry_free_session_discovery())
                probe.get_state_wrapper.assert_not_called()
                self.assertEqual(probe.args.get("octopus_free_session"), value)
                self.assertFalse(probe.unmatched_args)

    def test_component_replacement_is_not_overwritten(self):
        """Some integrations assign into args directly; honour their replacement too."""
        with patch("userinterface.time.monotonic", return_value=0) as clock:
            probe = DiscoveryProbe({"octopus_free_session": FREE_SESSION_PATTERN})
            probe.auto_config(final=True)
            probe.args["octopus_free_session"] = "event.component"
            probe.get_state_wrapper.reset_mock()
            clock.return_value = 60
            self.assertFalse(probe.retry_free_session_discovery())
            probe.get_state_wrapper.assert_not_called()
            self.assertEqual(probe.args["octopus_free_session"], "event.component")
            self.assertFalse(probe.unmatched_args)

    def test_retry_state_is_private_and_cleared_on_reset(self):
        """A reset cancels discovery, and private retry state does not enter debug dumps."""
        probe = DiscoveryProbe({"octopus_free_session": FREE_SESSION_PATTERN})
        probe.auto_config(final=True)
        PredBat.reset(probe)
        self.assertFalse(probe.unmatched_args)
        self.assertIsNone(probe._free_session_pattern)
        self.assertEqual(probe._free_session_next_retry, 0)
        for key in ("_free_session_pattern", "_free_session_next_retry"):
            self.assertTrue(is_debug_excluded_key(key), key)


def run_regex_recovery_tests(my_predbat):
    """Register isolated regressions with the canonical Predbat runner."""
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(RegexRecoveryTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return not result.wasSuccessful()
