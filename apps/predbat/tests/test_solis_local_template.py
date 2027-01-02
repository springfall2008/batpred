# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""Exercise the Solis local template through execute_plan() and the mock Home Assistant service interface."""

import os

from ruamel.yaml import YAML

from config import INVERTER_DEF
from const import EXPORT_MODE_FREEZE, EXPORT_MODE_TARGET
from inverter import Inverter
from tests.test_inverter import dummy_sleep
from utils import pack_export_limit

TEST_TYPE = "SOLIS_LOCAL_TEMPLATE_TEST"
TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "templates", "solis_local.yaml")
SERVICES = ["charge_start_service", "charge_stop_service", "charge_freeze_service", "discharge_start_service", "discharge_stop_service", "discharge_freeze_service"]
RATE_MAX = 3000
DISPATCH = "solis_modbus/solis_dispatch"
STOP = "solis_modbus/solis_dispatch_stop"


def test_solis_local_sensors(my_predbat, template):
    """Resolve the Solis sensor patterns with and without a model name (#6088)."""
    suffixes = {
        "load_today": "household_load_today_energy",
        "import_today": "today_energy_imported_from_grid",
        "export_today": "today_energy_fed_into_grid",
        "pv_today": "pv_today_energy_generation",
        "pv_power": "total_pv_power",
        "grid_power": "grid_power_net",
        "load_power": "household_load_power",
        "battery_power": "battery_power_net",
        "soc_percent": "battery_soc",
    }
    failed = False
    for prefix in ("sensor.solis_", "sensor.solis_s6_eh1p_", "sensor.solis_s6_eh3p10k_h_zp_"):
        # Put the plain power sensor first so an ambiguous pattern cannot pass by luck.
        state_keys = [prefix + "battery_power"] + [prefix + suffix for suffix in suffixes.values()]
        for key, suffix in suffixes.items():
            expected = prefix + suffix
            matched, entity = my_predbat.resolve_arg_re(key, template[key], state_keys)
            if not matched or entity != expected:
                print("ERROR: Solis {} resolved to {} (matched {}), expected {}".format(key, entity, matched, expected))
                failed = True
    return failed


def _build_inverter(my_predbat, template):
    """Use the real service definitions with a 3kW inverter and a 10kWh battery."""
    my_predbat.args["inverter_type"] = [TEST_TYPE]
    my_predbat.args["inverter"] = template["inverter"]
    my_predbat.args["num_inverters"] = 1
    my_predbat.args["givtcp_rest"] = None
    my_predbat.args["battery_rate_max"] = RATE_MAX
    my_predbat.args["soc_max"] = 10
    my_predbat.args.pop("device_id", None)
    for key in ["charge_rate", "discharge_rate", "charge_rate_percent", "discharge_rate_percent"]:
        if key in template:
            raise ValueError("Unexpected {} binding in the Solis Remote Dispatch template".format(key))
        my_predbat.args.pop(key, None)
    for key in SERVICES:
        my_predbat.args[key] = template[key]
    inv = Inverter(my_predbat, 0)
    inv.sleep = dummy_sleep
    return inv


def _setup_execute(my_predbat, inv):
    """Start at 50% SoC with a 10% reserve and both charge and export enabled."""
    my_predbat.inverters = [inv]
    my_predbat.set_read_only = False
    my_predbat.inverter_needs_reset = False
    my_predbat.set_charge_window = True
    my_predbat.set_export_window = True
    my_predbat.set_soc_enable = True
    my_predbat.set_reserve_enable = False
    my_predbat.set_charge_low_power = False
    my_predbat.set_export_low_power = True
    my_predbat.set_export_freeze = True
    my_predbat.set_export_freeze_only = False
    my_predbat.best_soc_min = 0
    my_predbat.set_discharge_during_charge = True
    my_predbat.set_freeze_export_during_demand = False
    my_predbat.balance_inverters_enable = False
    my_predbat.iboost_enable = False
    my_predbat.num_cars = 1
    my_predbat.car_charging_from_battery = False
    my_predbat.car_charging_now = [False]
    my_predbat.car_charging_slots = [[]]
    my_predbat.car_charging_soc = [0]
    my_predbat.car_charging_limit = [100]
    my_predbat.soc_max = inv.soc_max = 10
    my_predbat.soc_kw = inv.soc_kw = 5
    inv.soc_percent = 50
    my_predbat.reserve = inv.reserve = 1.0
    my_predbat.reserve_percent = inv.reserve_percent = 10
    my_predbat.battery_rate_max_charge = my_predbat.battery_rate_max_discharge = my_predbat.battery_rate_max_export = my_predbat.battery_rate_max_charge_dc = RATE_MAX / 60000
    my_predbat.pv_forecast_minute = {}
    my_predbat.last_service_hash.clear()


def _run_cycle(my_predbat, inv, charge=None, export=None):
    """Run a window starting now. Keep service de-duplication state across cycles."""
    now = my_predbat.minutes_now
    window = {"start": now, "end": now + 60, "average": 5}
    my_predbat.charge_window_best, my_predbat.charge_limit_best = [], []
    my_predbat.export_window_best, my_predbat.export_limits_best = [], []
    inv.charge_start_time_minutes = inv.charge_end_time_minutes = my_predbat.forecast_minutes
    if charge is not None:
        my_predbat.charge_window_best, my_predbat.charge_limit_best = [window], [charge]
        inv.charge_start_time_minutes, inv.charge_end_time_minutes = now, now + 60
    if export is not None:
        my_predbat.export_window_best, my_predbat.export_limits_best = [window], [export]

    ha = my_predbat.ha_interface
    ha.service_store_enable = True
    ha.service_store = []
    try:
        status, _ = my_predbat.execute_plan()
        # Capture legacy RC writes as well, so the test fails if the
        # template accidentally issues both RC and Remote Dispatch commands.
        calls = [(service, data) for service, data in ha.get_service_store() if service.startswith("solis_modbus/") or "_rc_force_" in str(data.get("entity_id"))]
        return status, calls
    finally:
        ha.service_store_enable = False


def _check_cycle(label, result, expected_status, mode=None, refresh=False, **fields):
    """A stop may precede a change of mode, but must never cancel the new dispatch."""
    status, calls = result
    if mode is None:
        valid = calls and all(call == (STOP, {}) for call in calls)
        expected = "stop only"
    else:
        data = {"mode": mode, "failsafe_minutes": 10, "disable_discharge": mode == "self_consumption", "allow_grid_charge": mode == "battery_charge", **fields}
        expected = (DISPATCH, data)
        valid = calls == [expected] or (not refresh and calls == [(STOP, {}), expected])
        if valid:
            # A numeric zero compares equal to False. The service expects actual booleans.
            valid = all(calls[-1][1][key] is data[key] for key in ("disable_discharge", "allow_grid_charge"))
    if status != expected_status or not valid:
        print("ERROR: {} got {} {} expected {} {}".format(label, status, calls, expected_status, expected))
        return True
    return False


def test_solis_local_holds(my_predbat, inv):
    """Car, iBoost and charge target holds must all prevent discharge (#6772)."""
    failed = _check_cycle("initial demand", _run_cycle(my_predbat, inv), "Demand")
    my_predbat.car_charging_now = [True]
    failed |= _check_cycle("car", _run_cycle(my_predbat, inv), "Hold for car", "self_consumption")
    my_predbat.car_charging_now = [False]
    failed |= _check_cycle("after car", _run_cycle(my_predbat, inv), "Demand")
    if _run_cycle(my_predbat, inv) != ("Demand", []):
        print("ERROR: Unchanged demand should not repeat a dispatch stop")
        failed = True

    my_predbat.iboost_enable = True
    my_predbat.iboost_prevent_discharge = True
    my_predbat.iboost_running_full = True
    failed |= _check_cycle("iBoost", _run_cycle(my_predbat, inv), "Hold for iBoost", "self_consumption")
    my_predbat.iboost_running_full = False
    failed |= _check_cycle("after iBoost", _run_cycle(my_predbat, inv), "Demand")
    my_predbat.iboost_enable = False

    failed |= _check_cycle("charge", _run_cycle(my_predbat, inv, charge=8.0), "Charging", "battery_charge", soc_max="80", power_watts=str(RATE_MAX))
    failed |= _check_cycle("at target", _run_cycle(my_predbat, inv, charge=5.0), "Hold charging", "self_consumption")
    failed |= _check_cycle("1% above target", _run_cycle(my_predbat, inv, charge=4.9), "Hold charging", "self_consumption")
    failed |= _check_cycle("after target hold", _run_cycle(my_predbat, inv), "Demand")
    return failed


def test_solis_local_dispatch(my_predbat, inv):
    """Check consecutive modes, including identical commands that must refresh the ten-minute failsafe."""
    export = pack_export_limit(EXPORT_MODE_TARGET, 40)
    half_power = pack_export_limit(EXPORT_MODE_TARGET, 40, 0.5)
    freeze = pack_export_limit(EXPORT_MODE_FREEZE)

    def check_refresh(label, status, mode, charge=None, export=None, **fields):
        """A second identical plan must refresh the dispatch without sending a stop."""
        failed = _check_cycle(label, _run_cycle(my_predbat, inv, charge, export), status, mode, **fields)
        failed |= _check_cycle(label + " refresh", _run_cycle(my_predbat, inv, charge, export), status, mode, refresh=True, **fields)
        return failed

    failed = check_refresh("charge", "Charging", "battery_charge", charge=8.0, soc_max="80", power_watts=str(RATE_MAX))
    failed |= check_refresh("charge to freeze charge", "Freeze charging", "self_consumption", charge=my_predbat.reserve)
    failed |= check_refresh("freeze charge to export", "Exporting", "battery_discharge", export=export, soc_min="40", power_watts=str(RATE_MAX))

    # Change the power without changing the SoC target. This cycle must already send the new rate.
    failed |= _check_cycle("half power", _run_cycle(my_predbat, inv, export=half_power), "Exporting", "battery_discharge", soc_min="40", power_watts=str(RATE_MAX // 2))
    failed |= _check_cycle("export to charge", _run_cycle(my_predbat, inv, charge=8.0), "Charging", "battery_charge", soc_max="80", power_watts=str(RATE_MAX))
    failed |= _check_cycle("after charge", _run_cycle(my_predbat, inv), "Demand")
    failed |= _check_cycle("freeze charge", _run_cycle(my_predbat, inv, charge=my_predbat.reserve), "Freeze charging", "self_consumption")
    failed |= check_refresh("freeze charge to freeze export", "Freeze exporting", "feed_in_priority", export=freeze)
    failed |= _check_cycle("after freeze export", _run_cycle(my_predbat, inv), "Demand")
    return failed


def run_solis_local_template_tests(my_predbat):
    """Run the Solis local template tests with the same inverter across transitions."""
    # Reject duplicate keys so a second charge_freeze_service cannot silently replace the first.
    with open(TEMPLATE) as handle:
        template = YAML(typ="safe").load(handle)["pred_bat"]
    failed = test_solis_local_sensors(my_predbat, template)
    try:
        inv = _build_inverter(my_predbat, template)
        # These tests supply the plan directly, bypassing the capability checks in fetch_inverter_data().
        for flag in ("inv_support_charge_freeze", "inv_support_discharge_freeze", "inv_support_feedin_first"):
            if getattr(inv, flag) is not True:
                print("ERROR: Solis local template should enable {}".format(flag))
                failed = True
        _setup_execute(my_predbat, inv)
        failed |= test_solis_local_holds(my_predbat, inv)
        failed |= test_solis_local_dispatch(my_predbat, inv)
        return failed
    finally:
        INVERTER_DEF.pop(TEST_TYPE, None)
