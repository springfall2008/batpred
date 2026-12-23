# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

from datetime import datetime, timedelta, timezone
from utils import unpack_export_limit
from const import PREDBAT_MAX_CARS, MINUTE_WATT, CAR_SOLAR_EXPORT_ALWAYS
from prediction import Prediction
import sys
import matplotlib

# Force the non-interactive Agg backend unless --plot was passed; otherwise merely importing
# pyplot activates a GUI backend (bouncing the dock icon on macOS) even though plt.show() is
# normally gated behind PLOT_ENABLED and not called in typical runs. Checked against sys.argv
# directly since this import runs before argparse.
if "--plot" not in sys.argv:
    matplotlib.use("Agg")
from matplotlib import pyplot as plt
import asyncio
import numpy as np
from unittest.mock import MagicMock

# Whether a failure plot is displayed on screen as well as written to a PNG. Off by default and
# turned on by the harness --plot flag: plt.show() blocks until the window is closed, so leaving
# it on makes a failing run hang rather than report.
PLOT_ENABLED = False


def set_plot_enabled(enabled):
    """
    Enable or disable on-screen display of failure plots
    """
    global PLOT_ENABLED
    PLOT_ENABLED = bool(enabled)


def run_async(coro):
    """Helper function to run async coroutines in sync test functions"""
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
    return loop.run_until_complete(coro)


class MockStorageComponents:
    """
    Minimal components mock returning a pre-configured storage component, for tests of code that saves
    and loads through Storage.
    """

    def __init__(self, storage):
        """Initialise with a storage instance (may be None to simulate unavailable)."""
        self._storage = storage

    def get_component(self, name):
        """Return the mocked storage for 'storage', None for everything else."""
        if name == "storage":
            return self._storage
        return None


def make_test_storage(predbat, tmpdir):
    """Create a StorageComponent backed by a real local-file backend in tmpdir."""
    from storage import StorageComponent, StorageLocalFiles

    storage = StorageComponent(predbat)
    storage.backend = StorageLocalFiles(tmpdir, predbat.log)
    return storage


def create_aiohttp_mock_response(status=200, json_data=None, json_exception=None):
    """Create a mock aiohttp response object"""
    mock_response = MagicMock()
    mock_response.status = status

    if json_exception:
        # If a JSON exception is explicitly provided
        async def raise_json_exception():
            raise json_exception

        mock_response.json = raise_json_exception
    elif json_data is not None:
        # If JSON data is provided
        async def return_json():
            return json_data

        mock_response.json = return_json
    else:
        # Default: return empty dict
        async def return_empty_json():
            return {}

        mock_response.json = return_empty_json

    # Setup async context manager
    async def aenter(self):
        return mock_response

    async def aexit(self, *args):
        pass

    mock_response.__aenter__ = aenter
    mock_response.__aexit__ = aexit
    return mock_response


def _make_mock_context(mock_response):
    """Wrap a single mock response in an async context manager (as returned by session.get/post)."""
    mock_context = MagicMock()

    async def aenter(*args, **kwargs):
        return mock_response

    async def aexit(*args):
        return None

    mock_context.__aenter__ = aenter
    mock_context.__aexit__ = aexit
    return mock_context


def create_aiohttp_mock_session(mock_response=None, exception=None):
    """Helper to create a mock aiohttp ClientSession.

    ``mock_response`` may be a single response (every get/post call returns it) or a
    list of responses consumed in order across successive get/post calls — useful when
    the code under test reuses one ``ClientSession`` (or a patched constructor returning
    the same mock) across a retry loop, e.g. a 401 followed by a successful retry.
    """
    mock_session = MagicMock()

    if exception:
        # Raise exception when trying to perform request
        mock_session.get = MagicMock(side_effect=exception)
        mock_session.post = MagicMock(side_effect=exception)
    else:
        if mock_response is None:
            mock_response = create_aiohttp_mock_response()

        if isinstance(mock_response, list):
            # Independent iterators for get/post so either (or both) can be driven in sequence.
            mock_session.get = MagicMock(side_effect=[_make_mock_context(resp) for resp in mock_response])
            mock_session.post = MagicMock(side_effect=[_make_mock_context(resp) for resp in mock_response])
        else:
            mock_context = _make_mock_context(mock_response)

            # Setup both GET and POST methods
            mock_session.get = MagicMock(return_value=mock_context)
            mock_session.post = MagicMock(return_value=mock_context)

    async def session_aenter(*args):
        return mock_session

    async def session_aexit(*args):
        return None

    mock_session.__aenter__ = session_aenter
    mock_session.__aexit__ = session_aexit

    return mock_session


class FakeComponentTask:
    """Stand-in for the threading.Thread Components.start() creates, reporting itself alive."""

    def is_alive(self):
        """The fake task never dies, so Components.is_alive() is left to judge the component."""
        return True


class FakeInverterComponent:
    """Stand-in for a registered inverter component reporting a given current health.

    Lives here rather than in the individual test suites because both test_components.py and
    test_inverter.py need one, and the health surface it mirrors (ComponentBase.get_error_count /
    api_started / last_updated_time) changes shape rarely but across both suites when it does.
    """

    def __init__(self, errors=0, api_started=True, updated_recently=True):
        """Record the health this fake component should report back."""
        self.count_errors = errors
        self.api_started = api_started
        self.updated_recently = updated_recently

    def get_error_count(self):
        """Errors recorded so far, as ComponentBase.get_error_count() reports them."""
        return self.count_errors

    def is_alive(self):
        """Current health, as ComponentBase.is_alive() reports it."""
        return self.api_started and self.updated_recently

    def last_updated_time(self):
        """Time of the last successful operation, or None if never succeeded."""
        return datetime.now(timezone.utc) if self.updated_recently else None


class DummyInverter:
    # A minimal stand-in for Inverter. adjust_battery_target_multi() reads soc_kw, soc_max, reserve, battery_rate_max_charge,
    # battery_rate_max_discharge and, for a forced export, battery_rate_max_export from every inverter in my_predbat.inverters.
    # A test that exercises another path through it may need this extended.
    def __init__(self, log, inverter_id=0):
        self.soc_kw = 0
        self.soc_max = 100
        self.soc_percent = 0
        self.battery_rate_max_charge = 1.0
        self.battery_rate_max_discharge = 1.0
        self.battery_rate_max_export = 1.0
        self.battery_rate_max = 1.0 * 60 * 1000
        self.log = log
        self.id = inverter_id
        self.count_register_writes = 0
        self.reserve = 0

    def adjust_battery_target(self, soc, isCharging=False, isExporting=False, isFreezeCharge=False):
        self.soc_target = soc
        self.isFreezeCharge = isFreezeCharge
        self.isCharging = isCharging
        self.isExporting = isExporting


class TestHAInterface:
    def __init__(self):
        self.step = 5
        self.build_history()
        self.history_enable = True
        self.dummy_items = {}
        self.service_store_enable = False
        self.service_store = []
        self.service_store_fail = set()
        self.db_primary = False
        self.states_refresh_pending = False
        # Set by create_predbat() so set_state_external() can route a CONFIG_ITEMS entity's
        # change through the real switch/input_number/select service simulation, the same way
        # HAInterface.set_state_external() does. None for the handful of narrower component
        # tests that build a TestHAInterface() directly without a base to wire it to.
        self.base = None
        self.delete_state_calls = []

    def get_service_store(self):
        stored_service = self.service_store
        self.service_store = []
        return stored_service

    def build_history(self, days=30):
        history = []
        now = datetime.now()
        start = now - timedelta(days=days)
        state = 0.0
        for count in range(int(days * 24 * 60 / self.step)):
            point = start + timedelta(minutes=count * self.step)
            history.append({"state": state, "last_changed": point})
        self.history = history

    def get_state(self, entity_id=None, default=None, attribute=None, refresh=False, raw=False):
        if not entity_id:
            return self.get_all_state()
        elif entity_id in self.dummy_items:
            result = self.dummy_items[entity_id]
            if raw:
                return result
            elif isinstance(result, dict):
                if attribute:
                    result = result.get(attribute, "")
                else:
                    result = result.get("state", default)
            else:
                if attribute:
                    result = default
            # print("Getting state: {} attribute {} => {}".format(entity_id, attribute, result))
            return result
        else:
            # print("Getting state: {} attribute {} => default {} ".format(entity_id, attribute, default))
            return default

    def get_all_state(self):
        """
        Build the whole-state dict shape the real HAInterface.get_state() returns when called
        with no entity_id: {entity_id: {"state", "attributes", "last_changed"}}.

        dummy_items stores each entity as either a bare state value, or (via set_state()/the
        test 'set_entity' helpers) a dict with 'state' plus every attribute as a flat sibling key
        - not nested under an 'attributes' key the way the real interface stores it. This
        reshapes each entry into the real shape on the way out, so callers of get_state() with no
        entity_id (e.g. agent_tools.py's search_entities/get_entity_state) see the same contract
        in tests as they do against a live Predbat.
        """
        all_state = {}
        for entity_id, item in self.dummy_items.items():
            if isinstance(item, dict):
                state = item.get("state")
                attributes = {key: value for key, value in item.items() if key not in ("state", "last_changed")}
                last_changed = item.get("last_changed")
            else:
                state = item
                attributes = {}
                last_changed = None
            all_state[entity_id] = {"state": state, "attributes": attributes, "last_changed": last_changed}
        return all_state

    def call_service(self, service, **kwargs):
        print("Calling service: {} {}".format(service, kwargs))
        if self.service_store_enable:
            self.service_store.append([service, kwargs])
            # Services in service_store_fail simulate a service that doesn't exist (e.g. testing a
            # try-new-service-then-fall-back-to-old caller) - everything else succeeds, matching real
            # HA behaviour for a registered service call.
            return None if service in self.service_store_fail else True

        if service == "number/set_value":
            entity_id = kwargs.get("entity_id", None)
            if not entity_id.startswith("number."):
                print("Warn: Service for entity {} not a number".format(entity_id))
            elif entity_id in self.dummy_items:
                print("Setting state: {} to {}".format(entity_id, kwargs.get("value", 0)))
                self.dummy_items[entity_id] = kwargs.get("value", 0)
            else:
                print("Warn: Service for entity {} not found".format(entity_id))
        elif service == "switch/turn_on":
            entity_id = kwargs.get("entity_id", None)
            if not entity_id.startswith("switch."):
                print("Warn: Service for entity {} not a switch".format(entity_id))
            elif entity_id in self.dummy_items:
                self.dummy_items[entity_id] = "on"
        elif service == "switch/turn_off":
            entity_id = kwargs.get("entity_id", None)
            if not entity_id.startswith("switch."):
                print("Warn: Service for entity {} not a switch".format(entity_id))
            elif entity_id in self.dummy_items:
                self.dummy_items[entity_id] = "off"
        elif service in ["input_boolean/turn_on", "input_boolean/turn_off"]:
            entity_id = kwargs.get("entity_id", None)
            if not entity_id.startswith("input_boolean."):
                print("Warn: Service for entity {} not an input_boolean".format(entity_id))
            elif entity_id in self.dummy_items:
                self.dummy_items[entity_id] = "on" if service.endswith("turn_on") else "off"
        elif service == "select/select_option":
            entity_id = kwargs.get("entity_id", None)
            if not entity_id.startswith("select."):
                print("Warn: Service for entity {} not a select".format(entity_id))
            elif entity_id in self.dummy_items:
                self.dummy_items[entity_id] = kwargs.get("option", None)
        elif service == "time/set_value":
            entity_id = kwargs.get("entity_id", None)
            if not entity_id.startswith("time."):
                print("Warn: Service for entity {} not a time".format(entity_id))
            elif entity_id in self.dummy_items:
                self.dummy_items[entity_id] = kwargs.get("time", None)
        elif service == "input_datetime/set_datetime":
            entity_id = kwargs.get("entity_id", None)
            if not entity_id.startswith("input_datetime."):
                print("Warn: Service for entity {} not an input_datetime".format(entity_id))
            elif entity_id in self.dummy_items:
                self.dummy_items[entity_id] = kwargs.get("time", kwargs.get("datetime", kwargs.get("date", None)))
        return None

    def set_state(self, entity_id, state, attributes=None):
        # print("Setting state: {} to {} attributes {}".format(entity_id, state, str(attributes)))
        if attributes:
            self.dummy_items[entity_id] = attributes.copy()
            self.dummy_items[entity_id]["state"] = state
        else:
            self.dummy_items[entity_id] = state
        # print("Item now: {}".format(self.dummy_items[entity_id]))
        return None

    async def set_state_external(self, entity_id, state, attributes=None):
        """
        Mirror HAInterface.set_state_external(): when entity_id names a CONFIG_ITEMS entity,
        route the change through the same switch/input_number/select service-call simulation
        production code uses (self.base.trigger_callback), so a config switch flipped this way in
        a test actually updates config_index[name]["value"] - what get_ha_config() reads - the
        same way a real turn_on/turn_off service call would, rather than only ever touching the
        entity's raw display state the way set_state() does.

        Anything that is not a CONFIG_ITEMS entity, or when self.base was never wired up (the
        narrower component tests that build a TestHAInterface() directly, with no base), falls
        back to set_state()'s plain state write.
        """
        if self.base is not None:
            for item in getattr(self.base, "CONFIG_ITEMS", []):
                if item.get("entity") != entity_id:
                    continue
                old_value = item.get("value")
                if old_value is None:
                    old_value = item.get("default")
                if old_value == state:
                    return
                item_type = item.get("type", "")
                service_data = {"domain": item_type}
                if item_type == "switch":
                    service_data["service"] = "turn_on" if state else "turn_off"
                    service_data["service_data"] = {"entity_id": entity_id}
                elif item_type == "input_number":
                    service_data["service"] = "set_value"
                    service_data["service_data"] = {"entity_id": entity_id, "value": state}
                elif item_type == "select":
                    service_data["service"] = "select_option"
                    service_data["service_data"] = {"entity_id": entity_id, "option": state}
                else:
                    break
                await self.base.trigger_callback(service_data)
                return
        self.set_state(entity_id, state, attributes)

    def delete_state(self, entity_id):
        """Delete a state from the test HA state store."""
        entity_id = entity_id.lower()
        self.delete_state_calls.append(entity_id)
        self.dummy_items.pop(entity_id, None)
        return True

    def get_history(self, entity_id, now=None, days=30):
        # print("Getting history for {}".format(entity_id))
        if entity_id == "predbat.status":
            return [[{"state": "idle", "last_changed": datetime.now()}]]
        if self.history_enable:
            return [self.history]
        else:
            return None


class TestInverter:
    def __init__(self):
        self.id = 0
        self.inv_battery_export_permitted = True
        self.inv_min_export_minutes = 5
        self.inv_reserve_full_only_above_80 = False

    def refresh_config(self, quiet=False):
        """
        No-op stand-in for Inverter.refresh_config().

        The real one re-reads runtime config on each cycle now that the Inverter objects persist;
        this double carries no config, so there is nothing to re-read.
        """
        pass

    def find_rate_grid_samples(self, discharge=False, days=None):
        """No rate grid history (the grids gather evidence every cycle, auto mode or not)."""
        return None


class MockConfigProvider:
    """
    Mock configuration provider for testing fetch_config_options.
    Provides a reusable way to mock get_arg() calls with test configuration.
    """

    def __init__(self):
        self.config = self.get_default_config()

    def get_default_config(self):
        """
        Return default test configuration values
        """
        return {
            "debug_enable": True,
            "plan_debug": False,
            "forecast_hours": 48,
            "num_cars": 2,
            "calculate_plan_every": 10,
            "calculate_savings_max_charge_slots": 2,
            "holiday_days_left": 0,
            "holiday_load_scaling": 0.7,
            "load_forecast_only": False,
            "days_previous": [7, 14],
            "days_previous_weight": [1.0, 0.5],
            "days_previous_auto": False,
            "metric_min_improvement": 0.1,
            "metric_min_improvement_export": 0.2,
            "metric_min_improvement_swap": 0.3,
            "metric_min_improvement_plan": 0.4,
            "metric_min_improvement_export_freeze": 0.5,
            "metric_battery_cycle": 0.6,
            "metric_self_sufficiency": 0.7,
            "metric_future_rate_offset_import": 0.8,
            "metric_future_rate_offset_export": 0.9,
            "metric_inday_adjust_damping": 1.0,
            "metric_pv_calibration_enable": True,
            "metric_dynamic_load_adjust": 0.5,
            "rate_low_threshold": 0.75,
            "rate_high_threshold": 1.25,
            "inverter_soc_reset": False,
            "metric_battery_value_scaling": 1.0,
            "notify_devices": ["notify"],
            "pv_scaling": 1.0,
            "pv_metric10_weight": 0.5,
            "calculate_pv90_plan": False,
            "pv_metric90_weight": 0.0,
            "load_scaling": 1.0,
            "load_scaling10": 1.0,
            "load_scaling90": 1.0,
            "charge_scaling10": 1.0,
            "load_scaling_saving": 0.8,
            "load_scaling_free": 0.9,
            "battery_rate_max_scaling": 1.0,
            "battery_rate_max_scaling_discharge": 1.0,
            "metric_cloud_enable": False,
            "metric_load_divergence_enable": True,
            "battery_capacity_nominal": 10.0,
            "battery_loss": 0.05,
            "battery_loss_discharge": 0.05,
            "inverter_loss": 0.05,
            "inverter_hybrid": False,
            "base_load": 100,
            "import_export_scaling": 1.0,
            "best_soc_min": 0.0,
            "best_soc_max": 10.0,
            "best_soc_keep": 1.0,
            "best_soc_keep_weight": 1.0,
            "inverter_set_charge_before": True,
            "octopus_intelligent_charging": False,
            "octopus_intelligent_ignore_unplugged": False,
            "octopus_intelligent_consider_full": False,
            "car_charging_planned": "no",
            "car_charging_now": "no",
            "car_charging_plan_smart": False,
            "car_charging_plan_max_price": 0.0,
            "car_charging_plan_time": "07:00:00",
            "car_charging_battery_size": 100.0,
            "car_charging_rate": 7400,
            "car_charging_limit": 100.0,
            "car_charging_exclusive": False,
            "car_charging_from_battery": False,
            "car_charging_planned_response": ["yes", "on", "enable", "true"],
            "car_charging_now_response": ["yes", "on", "enable", "true", "charging"],
            "combine_rate_threshold": 1.0,
            "combine_export_slots": True,
            "combine_charge_slots": True,
            "set_read_only": False,
            "axle_control": False,
            "set_reserve_enable": True,
            "set_export_freeze": True,
            "set_charge_freeze": True,
            "set_charge_low_power": False,
            "set_export_low_power": False,
            "charge_low_power_margin": 10,
            "set_status_notify": False,
            "set_inverter_notify": False,
            "set_export_freeze_only": False,
            "set_charge_freeze_only": False,
            "set_discharge_during_charge": True,
            "set_freeze_export_during_demand": False,
            "mode": "Control charge & discharge",
            "calculate_export_oncharge": True,
            "calculate_export_on_pv": True,
            "calculate_second_pass": True,
            "calculate_inday_adjustment": True,
            "calculate_import_low_export": True,
            "calculate_export_high_import": True,
            "balance_inverters_enable": False,
            "balance_inverters_charge": True,
            "balance_inverters_discharge": True,
            "balance_inverters_crosscharge": True,
            "balance_inverters_threshold_charge": 1.0,
            "balance_inverters_threshold_discharge": 1.0,
            "load_filter_modal": True,
            "carbon_enable": False,
            "carbon_metric": 0,
            "iboost_enable": False,
            "iboost_gas": 4.0,
            "iboost_gas_export": 4.0,
            "iboost_smart": False,
            "iboost_smart_min_length": 60,
            "iboost_on_export": False,
            "iboost_prevent_discharge": False,
            "iboost_solar": False,
            "iboost_solar_excess": 1.0,
            "iboost_rate_threshold": 10.0,
            "iboost_rate_threshold_export": 10.0,
            "iboost_charging": False,
            "iboost_gas_scale": 1.0,
            "iboost_max_energy": 3.0,
            "iboost_max_power": 3000,
            "iboost_min_power": 500,
            "iboost_min_soc": 0.0,
            "iboost_today": 0.0,
            "iboost_value_scaling": 1.0,
            "iboost_energy_subtract": False,
            "car_charging_hold": True,
            "car_energy_reported_load": True,
            "car_charging_manual_soc": False,
            "car_charging_threshold": 60.0,
            "car_charging_energy_scale": 1.0,
            "forecast_plan_hours": 8,
            "inverter_clock_skew_start": 0,
            "inverter_clock_skew_end": 0,
            "inverter_clock_skew_discharge_start": 0,
            "inverter_clock_skew_discharge_end": 0,
            "set_window_minutes": 0,
            # Car charging config for each car (postfix _0, _1, etc.)
            "car_charging_rate_0": 7.4,
            "car_charging_rate_1": 7.4,
            "car_charging_rate_2": 7.4,
            "car_charging_rate_3": 7.4,
            "car_charging_rate_4": 7.4,
            "car_charging_rate_5": 7.4,
            "car_charging_rate_6": 7.4,
            "car_charging_rate_7": 7.4,
            "car_charging_battery_size_0": 100.0,
            "car_charging_battery_size_1": 100.0,
            "car_charging_limit_0": 100.0,
            "car_charging_limit_1": 100.0,
            "car_charging_plan_time_0": "07:00:00",
            "car_charging_plan_time_1": "07:00:00",
            "car_charging_plan_smart_0": False,
            "car_charging_plan_smart_1": False,
            "car_charging_plan_max_price_0": 0.0,
            "car_charging_plan_max_price_1": 0.0,
            "car_charging_exclusive_0": False,
            "car_charging_exclusive_1": False,
            "car_charging_from_battery_0": False,
            "car_charging_from_battery_1": False,
        }

    def get_arg(self, key, default=None, index=None, indirect=True, required_unit=None):
        """
        Mock get_arg method that returns values from config dict (required_unit is accepted, as the real
        get_arg takes it, but the mock's config values are already in the unit asked for)
        """
        return self.config.get(key, default)


def prime_flat_prediction(my_predbat):
    """Give my_predbat zero PV and zero load for the whole forecast, and a Prediction built from them."""
    step = 5
    pv_step = {minute: 0.0 for minute in range(0, my_predbat.forecast_minutes, step)}
    load_step = {minute: 0.0 for minute in range(0, my_predbat.forecast_minutes, step)}
    my_predbat.load_minutes_step = load_step
    my_predbat.load_minutes_step10 = load_step
    my_predbat.pv_forecast_minute_step = pv_step
    my_predbat.pv_forecast_minute10_step = pv_step
    my_predbat.prediction = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)


def reset_rates(my_predbat, ir, xr):
    my_predbat.combine_charge_slots = True
    for minute in range(my_predbat.forecast_minutes + my_predbat.minutes_now):
        my_predbat.rate_import[minute] = ir
        my_predbat.rate_export[minute] = xr
    my_predbat.rate_export_min = xr
    my_predbat.rate_scan(my_predbat.rate_import, print=False)
    my_predbat.rate_min_base = my_predbat.rate_min
    my_predbat.rate_max_base = my_predbat.rate_max
    my_predbat.rate_scan_export(my_predbat.rate_export, print=False)


def reset_rates2(my_predbat, ir, xr):
    my_predbat.combine_charge_slots = True
    for minute in range(my_predbat.forecast_minutes + my_predbat.minutes_now):
        if minute % 60 < 30:
            my_predbat.rate_import[minute] = ir
            my_predbat.rate_export[minute] = xr
        else:
            my_predbat.rate_import[minute] = ir * 2
            my_predbat.rate_export[minute] = xr * 2
    my_predbat.rate_export_min = xr
    my_predbat.rate_scan(my_predbat.rate_import, print=False)
    my_predbat.rate_min_base = my_predbat.rate_min
    my_predbat.rate_max_base = my_predbat.rate_max
    my_predbat.rate_scan_export(my_predbat.rate_export, print=False)


def update_rates_import(my_predbat, charge_window_best):
    for window in charge_window_best:
        for minute in range(window["start"], window["end"]):
            my_predbat.rate_import[minute] = window["average"]
    my_predbat.rate_scan(my_predbat.rate_import, print=False)


def update_rates_export(my_predbat, export_window_best):
    for window in export_window_best:
        for minute in range(window["start"], window["end"]):
            my_predbat.rate_export[minute] = window["average"]
    my_predbat.rate_scan_export(my_predbat.rate_export, print=False)


# The fixture's clock: noon. create_predbat() pins minutes_now/now_utc from it so a standalone run
# behaves like the suite, reset_inverter re-asserts the same value after its scenarios, and modules
# that want to check their own clock import it rather than restating the literal - so the three can
# never silently diverge (#5026).
FIXTURE_MINUTES_NOW = 12 * 60


def clear_manual_times(my_predbat):
    """Clear every per-type manual override list, so manual_all_times, which is derived from them, is empty."""
    my_predbat.manual_charge_times = []
    my_predbat.manual_export_times = []
    my_predbat.manual_demand_times = []
    my_predbat.manual_freeze_charge_times = []
    my_predbat.manual_freeze_export_times = []


def reset_inverter(my_predbat):
    my_predbat.inverter_limit = 1 / 60.0
    my_predbat.num_inverters = 1
    my_predbat.export_limit = 10 / 60.0
    my_predbat.pv_ac_limit = 0
    my_predbat.site_import_limit = 0
    my_predbat.inverters = [TestInverter()]
    my_predbat.charge_window = []
    my_predbat.export_window = []
    my_predbat.export_limits = []
    my_predbat.current_charge_limit = 0
    my_predbat.soc_kw = 0.0
    my_predbat.soc_max = 100.0
    my_predbat.reserve = 0.0
    my_predbat.reserve_percent = 0.0
    my_predbat.reserve_current = 0.0
    my_predbat.reserve_percent_current = 0.0
    my_predbat.battery_rate_max_charge = 1 / 60.0
    my_predbat.battery_rate_max_charge_dc = 1 / 60.0
    my_predbat.battery_rate_max_discharge = 1 / 60.0
    my_predbat.battery_rate_min = 0
    my_predbat.charge_rate_now = 1 / 60.0
    my_predbat.discharge_rate_now = 1 / 60.0
    my_predbat.pv_power = 0
    my_predbat.load_power = 0
    my_predbat.battery_loss = 1.0
    my_predbat.inverter_loss = 1.0
    my_predbat.battery_loss_discharge = 1.0
    my_predbat.inverter_hybrid = False
    my_predbat.inverter_support_feedin_first = False
    my_predbat.inverter_reserve_full_only_above_80 = False
    my_predbat.min_export_minutes = 5
    my_predbat.battery_charge_power_curve = {}
    my_predbat.battery_discharge_power_curve = {}
    my_predbat.battery_rate_max_scaling = 1.0
    my_predbat.battery_rate_max_scaling_discharge = 1.0
    my_predbat.metric_battery_cycle = 0
    my_predbat.num_cars = 0
    my_predbat.car_charging_slots[0] = []
    my_predbat.car_charging_from_battery = True
    my_predbat.car_charging_limit = [100.0] * PREDBAT_MAX_CARS
    my_predbat.car_charging_soc = [0] * PREDBAT_MAX_CARS
    my_predbat.iboost_enable = False
    my_predbat.iboost_solar = False
    my_predbat.iboost_gas = False
    my_predbat.iboost_gas_export = False
    my_predbat.iboost_charging = False
    my_predbat.iboost_smart = False
    my_predbat.iboost_on_export = False
    my_predbat.iboost_prevent_discharge = False
    my_predbat.minutes_now = FIXTURE_MINUTES_NOW
    my_predbat.best_soc_keep = 0.0
    my_predbat.carbon_enable = 0
    my_predbat.inverter_soc_reset = True
    my_predbat.car_charging_soc_next = [None for car_n in range(PREDBAT_MAX_CARS)]
    my_predbat.charge_limit_best = []
    my_predbat.charge_window_best = []
    my_predbat.export_limits_best = []
    my_predbat.export_window_best = []
    clear_manual_times(my_predbat)
    my_predbat.set_charge_window = True
    my_predbat.set_export_window = True
    my_predbat.set_charge_freeze = True
    my_predbat.set_export_freeze = True


def plot(name, prediction):
    """
    Plot the prediction
    """
    fig, ax = plt.subplots()
    # Predict_soc is a hash on minutes since the start of simulation and the SOC value
    # Convert this into a NP array for plotting
    minutes = np.array(list(prediction.predict_soc.keys()))
    predict_soc = np.array(list(prediction.predict_soc.values()))
    metric_pence = list(prediction.predict_metric_best.values())
    metric = [round(x / 100, 2) for x in metric_pence]
    metric = np.array(metric)
    ax.plot(minutes, predict_soc, label="soc")
    ax.plot(minutes, metric, label="metric")
    ax.set_xticks(range(0, prediction.forecast_minutes, 240))
    ax.set(xlabel="time (minutes)", ylabel="Value", title=name)
    ax.legend()
    plt.savefig("{}.png".format(name))
    if PLOT_ENABLED:
        plt.show()
    else:
        # plt.show() blocks until the window is closed, so a failing run would never terminate.
        # Close the figure instead - matplotlib warns once more than 20 are left open.
        plt.close(fig)


def simple_scenario(
    name,
    my_predbat,
    load_amount,
    pv_amount,
    assert_final_metric,
    assert_final_soc,
    with_battery=True,
    battery_loss=1.0,
    battery_size=100.0,
    battery_soc=0.0,
    hybrid=False,
    export_limit=10.0,
    inverter_limit=1.0,
    reserve=0.0,
    charge=0,
    charge_period_divide=1,
    discharge=100,
    charge_window_best=None,
    charge_limit_best=None,
    inverter_loss=1.0,
    inverter_freeze_export_discharge_rate=0.0,
    battery_rate_max_charge=1.0,
    battery_rate_max_charge_dc=None,
    charge_car=0,
    car_charging_from_battery=True,
    car_energy_reported_load=True,
    car_charging_solar=False,
    car_solar_max_power=7.4,
    car_solar_min_power=0.0,
    car_solar_power_step=0.0,
    car_solar_min_soc=0.0,
    car_solar_limit=100.0,
    car_solar_export_threshold=None,
    assert_final_car_solar=None,
    iboost_solar=False,
    iboost_solar_excess=False,
    iboost_gas=False,
    iboost_gas_export=False,
    rate_gas=0,
    gas_scale=1.0,
    iboost_charging=False,
    iboost_max_energy=100.0,
    iboost_smart_min_length=30,
    assert_final_iboost=0.0,
    end_record=None,
    pv10=False,
    carbon=0,
    assert_final_carbon=0.0,
    keep=0.0,
    keep_weight=0.5,
    assert_keep=0.0,
    assert_battery_cycle=None,
    save="best",
    quiet=False,
    iboost_rate_threshold=9999,
    iboost_rate_threshold_export=9999,
    iboost_smart=False,
    iboost_enable=False,
    iboost_on_export=False,
    iboost_prevent_discharge=False,
    charge_scaling10=1.0,
    assert_iboost_running=False,
    assert_iboost_running_solar=False,
    assert_iboost_running_full=False,
    car_soc=0,
    car_limit=100,
    set_charge_low_power=False,
    set_charge_window=True,
    battery_temperature=20,
    set_export_freeze_only=False,
    inverter_can_charge_during_export=True,
    inverter_support_feedin_first=False,
    prediction_handle=None,
    return_prediction_handle=False,
    ignore_failed=False,
    set_charge_freeze=True,
    calculate_export_on_pv=True,
    assert_clipped=0,
    pv_ac_limit=0,
    pv_hours=None,
    site_import_limit=0,
):
    """
    No PV, No Load
    """
    if charge_window_best is None:
        charge_window_best = []
    if not quiet:
        print("Run scenario {}".format(name))

    battery_rate = 1.0 if with_battery else 0.0
    if battery_rate_max_charge_dc is None:
        battery_rate_max_charge_dc = battery_rate_max_charge
    my_predbat.battery_loss = battery_loss
    my_predbat.battery_loss_discharge = battery_loss
    my_predbat.battery_rate_max_scaling = battery_rate
    my_predbat.battery_rate_max_scaling_discharge = battery_rate
    my_predbat.battery_temperature = battery_temperature
    my_predbat.battery_temperature_charge_curve = {
        20: 1.0,
        10: 0.5,
        9: 0.5,
        8: 0.5,
        7: 0.5,
        6: 0.3,
        5: 0.1,
        4: 0.08,
        3: 0.07,
        2: 0.05,
        1: 0.05,
        0: 0,
    }
    my_predbat.battery_temperature_discharge_curve = {
        20: 1.0,
        10: 0.5,
        9: 0.5,
        8: 0.5,
        7: 0.5,
        6: 0.3,
        5: 0.3,
        4: 0.3,
        3: 0.3,
        2: 0.3,
        1: 0.3,
        0: 0.3,
        -1: 0.2,
        -2: 0.2,
        -3: 0.2,
        -4: 0.2,
        -5: 0.2,
        -6: 0.2,
        -7: 0.1,
        -8: 0.1,
        -9: 0.05,
        -10: 0.01,
    }
    my_predbat.soc_max = battery_size
    my_predbat.soc_kw = battery_soc
    my_predbat.inverter_hybrid = hybrid
    my_predbat.export_limit = export_limit / 60.0
    my_predbat.inverter_limit = inverter_limit / 60.0
    my_predbat.pv_ac_limit = pv_ac_limit / 60.0
    my_predbat.site_import_limit = site_import_limit / 60.0
    my_predbat.reserve = reserve
    my_predbat.inverter_loss = inverter_loss
    my_predbat.inverter_freeze_export_discharge_rate = inverter_freeze_export_discharge_rate / MINUTE_WATT
    my_predbat.battery_rate_max_charge = battery_rate_max_charge / 60.0
    my_predbat.battery_rate_max_charge_dc = battery_rate_max_charge_dc / 60.0
    my_predbat.battery_rate_max_discharge = battery_rate_max_charge / 60.0
    my_predbat.battery_rate_max_export = battery_rate_max_charge / 60.0
    my_predbat.car_charging_from_battery = car_charging_from_battery
    my_predbat.car_energy_reported_load = car_energy_reported_load
    my_predbat.set_charge_low_power = set_charge_low_power
    my_predbat.set_charge_window = set_charge_window
    my_predbat.set_charge_freeze = set_charge_freeze
    my_predbat.set_export_freeze_only = set_export_freeze_only
    my_predbat.calculate_export_on_pv = calculate_export_on_pv

    my_predbat.iboost_enable = iboost_enable
    my_predbat.iboost_gas = iboost_gas
    my_predbat.iboost_gas_export = iboost_gas_export
    my_predbat.iboost_solar = iboost_solar
    my_predbat.iboost_solar_excess = iboost_solar_excess
    my_predbat.iboost_smart = iboost_smart
    my_predbat.iboost_rate_threshold = iboost_rate_threshold
    my_predbat.iboost_rate_threshold_export = iboost_rate_threshold_export
    my_predbat.iboost_min_power = 0.0
    my_predbat.iboost_max_power = export_limit / 60.0
    my_predbat.iboost_max_energy = iboost_max_energy
    my_predbat.iboost_smart_min_length = iboost_smart_min_length
    my_predbat.iboost_on_export = iboost_on_export
    my_predbat.iboost_prevent_discharge = iboost_prevent_discharge
    my_predbat.rate_gas = {n: rate_gas for n in range(my_predbat.forecast_minutes + my_predbat.minutes_now)}
    my_predbat.iboost_gas_scale = gas_scale
    my_predbat.iboost_charging = iboost_charging
    my_predbat.best_soc_keep = keep
    my_predbat.best_soc_keep_weight = keep_weight
    my_predbat.car_charging_soc[0] = car_soc
    my_predbat.car_charging_limit[0] = car_limit
    my_predbat.car_charging_solar[0] = car_charging_solar
    my_predbat.car_charging_plugged[0] = car_charging_solar
    my_predbat.car_charging_solar_max_power[0] = car_solar_max_power
    my_predbat.car_charging_solar_min_power[0] = car_solar_min_power
    my_predbat.car_charging_solar_power_step[0] = car_solar_power_step
    my_predbat.car_charging_solar_min_soc = car_solar_min_soc
    # None means "no limit" - solar is always taken, matching the shipped default
    my_predbat.car_charging_solar_export_threshold[0] = CAR_SOLAR_EXPORT_ALWAYS if car_solar_export_threshold is None else car_solar_export_threshold
    if car_charging_solar:
        # Solar diversion cap (separate from car_charging_limit, the grid plan target)
        my_predbat.car_charging_solar_limit[0] = car_solar_limit
    my_predbat.inverter_can_charge_during_export = inverter_can_charge_during_export
    my_predbat.inverter_support_feedin_first = inverter_support_feedin_first
    my_predbat.charge_scaling10 = charge_scaling10

    if my_predbat.iboost_enable and (((not iboost_solar) and (not iboost_charging)) or iboost_smart):
        my_predbat.iboost_plan = my_predbat.plan_iboost_smart()
    else:
        my_predbat.iboost_plan = []

    if end_record:
        my_predbat.end_record = end_record
    else:
        my_predbat.end_record = my_predbat.forecast_minutes

    my_predbat.carbon_intensity = {n: carbon for n in range(my_predbat.forecast_minutes + my_predbat.minutes_now)}
    my_predbat.carbon_enable = carbon

    assert_final_metric = round(assert_final_metric / 100.0, 2)
    assert_final_soc = round(assert_final_soc, 2)
    pv_step = {}
    load_step = {}
    pv10_step = {}
    load10_step = {}

    for minute in range(0, my_predbat.forecast_minutes, 5):
        # pv_hours limits PV to the first N hours of the forecast, otherwise it runs at pv_amount all day
        pv_now = 0 if (pv_hours is not None and minute >= pv_hours * 60) else pv_amount
        pv_step[minute] = pv_now / (60 / 5) if not pv10 else 0
        load_step[minute] = load_amount / (60 / 5) if not pv10 else 0
        pv10_step[minute] = pv_now / (60 / 5) if pv10 else 0
        load10_step[minute] = load_amount / (60 / 5) if pv10 else 0

    if charge_car or car_charging_solar:
        my_predbat.num_cars = 1
        if charge_car:
            # Planned (grid) charging slot spanning the horizon; combine with car_charging_solar to test coexistence
            my_predbat.car_charging_slots[0] = [{"start": my_predbat.minutes_now, "end": my_predbat.forecast_minutes + my_predbat.minutes_now, "kwh": charge_car * my_predbat.forecast_minutes / 60.0}]
        else:
            # Opportunistic solar car with no planned grid slots, diversion modelled in the prediction
            my_predbat.car_charging_slots[0] = []
    else:
        my_predbat.num_cars = 0
        my_predbat.car_charging_slots[0] = []

    # When the C++ prediction kernel is enabled, run kernel-supported scenarios with save=None so
    # the prediction dispatches to the kernel and the scenario asserts validate the kernel results.
    # Scenarios relying on save-run-only behaviour (low-power charge, standing charge) keep the
    # Python engine as those never apply to optimisation scenario runs.
    kernel_mode = bool(getattr(my_predbat, "prediction_kernel_enable", False))
    kernel_eligible = kernel_mode and not (my_predbat.set_charge_window and my_predbat.set_charge_low_power) and my_predbat.metric_standing_charge == 0
    if kernel_eligible and not quiet:
        print("Scenario {} routed via the C++ prediction kernel".format(name))

    if prediction_handle:
        prediction = prediction_handle
    else:
        prediction = Prediction(my_predbat, pv_step, pv10_step, load_step, load10_step)

    if kernel_eligible and not getattr(prediction, "kernel_handle", 0):
        print("ERROR: Scenario {} expected the C++ prediction kernel but it is not available".format(name))
        return (True, prediction) if return_prediction_handle else True

    compute_charge_limit = False
    if charge_limit_best is None:
        compute_charge_limit = True
        charge_limit_best = []
    if charge > 0:
        if compute_charge_limit:
            charge_limit_best = [charge]
        if not charge_window_best:
            charge_window_best = [{"start": my_predbat.minutes_now, "end": int(my_predbat.forecast_minutes / charge_period_divide) + my_predbat.minutes_now, "average": 0}]
    export_limit_best = []
    export_window_best = []
    if discharge < 100:
        # Callers express this as the packed percentage the encoding used to be (99 = freeze, a
        # number = a target, with any fraction the export power) - normalise to an instruction
        export_limit_best = [unpack_export_limit(discharge)]
        export_window_best = [{"start": my_predbat.minutes_now, "end": int(my_predbat.forecast_minutes / charge_period_divide) + my_predbat.minutes_now, "average": 0}]
    if save == "none":
        (
            metric,
            import_kwh_battery,
            import_kwh_house,
            export_kwh,
            soc_min,
            final_soc,
            soc_min_minute,
            battery_cycle,
            metric_keep,
            final_iboost,
            final_carbon_g,
        ) = prediction.thread_run_prediction_single(charge_limit_best, charge_window_best, export_window_best, export_limit_best, pv10, end_record=(my_predbat.end_record), step=5)
    else:
        (
            metric,
            import_kwh_battery,
            import_kwh_house,
            export_kwh,
            soc_min,
            final_soc,
            soc_min_minute,
            battery_cycle,
            metric_keep,
            final_iboost,
            final_carbon_g,
            predict_soc,
            car_charging_soc_next,
            iboost_next,
            iboost_running,
            iboost_running_solar,
            iboost_running_full,
        ) = prediction.run_prediction(charge_limit_best, charge_window_best, export_window_best, export_limit_best, pv10, end_record=(my_predbat.end_record), save=None if kernel_eligible else save)
        prediction.predict_soc = predict_soc
        prediction.car_charging_soc_next = car_charging_soc_next
        prediction.iboost_next = iboost_next
        prediction.iboost_running = iboost_running
        prediction.iboost_running_solar = iboost_running_solar
        prediction.iboost_running_full = iboost_running_full
    metric = round(metric / 100.0, 2)
    final_soc = round(final_soc, 2)
    final_iboost = round(final_iboost, 2)

    failed = False
    if abs(metric - assert_final_metric) >= 0.1:
        if not ignore_failed:
            print("ERROR: Metric {} should be {}".format(metric, assert_final_metric))
        failed = True
    if abs(final_soc - assert_final_soc) >= 0.1:
        if not ignore_failed:
            print("ERROR: Final SOC {} should be {}".format(final_soc, assert_final_soc))
        failed = True
    if assert_battery_cycle is not None and abs(battery_cycle - assert_battery_cycle) >= 0.001:
        if not ignore_failed:
            print("ERROR: Battery cycle {} should be {}".format(battery_cycle, assert_battery_cycle))
        failed = True
    if abs(final_iboost - assert_final_iboost) >= 0.1:
        if not ignore_failed:
            print("ERROR: Final iBoost {} should be {}".format(final_iboost, assert_final_iboost))
        failed = True
    if abs(final_carbon_g - assert_final_carbon) >= 0.1:
        if not ignore_failed:
            print("ERROR: Final Carbon {} should be {}".format(final_carbon_g, assert_final_carbon))
        failed = True
    if abs(metric_keep - assert_keep) >= 0.5:
        if not ignore_failed:
            print("ERROR: Metric keep {} should be {}".format(metric_keep, assert_keep))
        failed = True
    if assert_iboost_running != prediction.iboost_running:
        if not ignore_failed:
            print("ERROR: iBoost running should be {}".format(assert_iboost_running))
        failed = True
    if assert_iboost_running_solar != prediction.iboost_running_solar:
        if not ignore_failed:
            print("ERROR: iBoost running solar should be {}".format(assert_iboost_running_solar))
        failed = True
    if assert_iboost_running_full != prediction.iboost_running_full:
        if not ignore_failed:
            print("ERROR: iBoost running full should be {}".format(assert_iboost_running_full))
        failed = True

    # predict_car_solar_best is only populated on a save run, which kernel-eligible scenarios skip (they run
    # with save=None so the prediction dispatches to the kernel). The kernel's diversion is still validated by
    # the metric/final_soc/export asserts above - reducing pv_now changes all three - and byte-for-byte by
    # test_kernel_parity.
    if assert_final_car_solar is not None and not kernel_eligible:
        total_car_solar = prediction.predict_car_solar_best[max(prediction.predict_car_solar_best.keys())] if prediction.predict_car_solar_best else 0
        if abs(total_car_solar - assert_final_car_solar) >= 0.1:
            if not ignore_failed:
                print("ERROR: Final car solar {} should be {}".format(total_car_solar, assert_final_car_solar))
            failed = True

    if save != "none" and not kernel_eligible:
        total_clipped = prediction.predict_clipped_best[max(prediction.predict_clipped_best.keys())] if prediction.predict_clipped_best else 0
        if abs(total_clipped - assert_clipped) >= 0.9:
            if not ignore_failed:
                print("ERROR: Total clipped {} should be {}".format(total_clipped, assert_clipped))
            failed = True

    if failed and not ignore_failed:
        (
            metric,
            import_kwh_battery,
            import_kwh_house,
            export_kwh,
            soc_min,
            final_soc,
            soc_min_minute,
            battery_cycle,
            metric_keep,
            final_iboost,
            final_carbon_g,
            predict_soc,
            car_charging_soc_next,
            iboost_next,
            iboost_running,
            iboost_running_solar,
            iboost_running_full,
        ) = prediction.run_prediction(charge_limit_best, charge_window_best, export_window_best, export_limit_best, pv10, end_record=(my_predbat.end_record), save=save)
        prediction.predict_soc = predict_soc
        prediction.car_charging_soc_next = car_charging_soc_next
        prediction.iboost_next = iboost_next
        prediction.iboost_running = iboost_running
        prediction.iboost_running_solar = iboost_running_solar
        prediction.iboost_running_full = iboost_running_full
        print("charge_limit_best: {} charge_window_best: {} export_window_best: {} export_limit_best: {} pv10: {}".format(charge_limit_best, charge_window_best, export_window_best, export_limit_best, pv10))
        plot(name, prediction)

    if return_prediction_handle:
        return failed, prediction
    else:
        return failed
