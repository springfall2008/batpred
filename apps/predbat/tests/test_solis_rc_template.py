# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""
Battery holds on the solis_rc inverter in templates/solis_local.yaml (#6772).

The Pho3niX90 solis_modbus RC select offers only None, Solis RC Force Battery Charge and Solis RC Force
Battery Discharge, and the RC force charge/discharge powers are setpoints for those modes. On None the
inverter is in self-use and ignores them, so a hold that only writes a 0W discharge power, with the select
left on None, does not hold. These tests build the inverter from the template's own inverter: block and
services, run execute_plan(), and check what the select and the discharge power are left on.
"""

import copy
import os
import re

import yaml

from config import INVERTER_DEF
from inverter import Inverter
from tests.test_inverter import dummy_sleep

RC_TYPE = "SOLIS_RC_TEMPLATE_TEST"
TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "templates", "solis_local.yaml")
RC_SELECT = "select.solis_rc_force_charge_discharge"
RC_CHARGE_POWER = "number.solis_rc_force_battery_charge_power"
RC_DISCHARGE_POWER = "number.solis_rc_force_battery_discharge_power"
SERVICES = ["charge_start_service", "charge_stop_service", "charge_freeze_service", "discharge_start_service", "discharge_stop_service", "discharge_freeze_service"]
RATE_MAX = 3000
OPTION_NONE = "None"
OPTION_CHARGE = "Solis RC Force Battery Charge"
OPTION_DISCHARGE = "Solis RC Force Battery Discharge"


def _template():
    """The pred_bat block of templates/solis_local.yaml."""
    with open(TEMPLATE) as handle:
        return yaml.safe_load(handle)["pred_bat"]


def _resolve_entity(value, entity_id):
    """Swap a template's re: entity pattern for entity_id, checking the pattern matches it."""
    if isinstance(value, str) and value.startswith("re:"):
        if not re.fullmatch(value[3:], entity_id):
            raise ValueError("template pattern {} does not match {}".format(value, entity_id))
        return entity_id
    return value


def _template_services(template):
    """The template's service templates, with the RC select pattern resolved to RC_SELECT."""
    services = {}
    for name in SERVICES:
        entries = copy.deepcopy(template.get(name))
        if entries:
            for entry in entries if isinstance(entries, list) else [entries]:
                if "entity_id" in entry:
                    entry["entity_id"] = _resolve_entity(entry["entity_id"], RC_SELECT)
        services[name] = entries
    return services


def _build_rc_inverter(my_predbat):
    """Build inverter 0 from the template's inverter: block, rate entities and services, at 50% of 10kWh."""
    template = _template()
    ha = my_predbat.ha_interface
    my_predbat.args["inverter_type"] = [RC_TYPE]
    my_predbat.args["inverter"] = template["inverter"]
    my_predbat.args["num_inverters"] = 1
    my_predbat.args["givtcp_rest"] = None
    my_predbat.args["battery_rate_max"] = RATE_MAX
    my_predbat.args["soc_max"] = 10
    my_predbat.args["charge_rate"] = [_resolve_entity(template["charge_rate"][0], RC_CHARGE_POWER)]
    my_predbat.args["discharge_rate"] = [_resolve_entity(template["discharge_rate"][0], RC_DISCHARGE_POWER)]
    for key in ["charge_rate_percent", "discharge_rate_percent", "device_id"]:
        my_predbat.args.pop(key, None)
    my_predbat.args.update(_template_services(template))
    ha.dummy_items[RC_SELECT] = OPTION_NONE
    ha.dummy_items[RC_CHARGE_POWER] = RATE_MAX
    ha.dummy_items[RC_DISCHARGE_POWER] = RATE_MAX
    inv = Inverter(my_predbat, 0)
    inv.sleep = dummy_sleep
    return inv


def _setup_execute(my_predbat, inv):
    """Configure my_predbat to drive inv through execute_plan() in Control charge mode, with one car not charging."""
    my_predbat.inverters = [inv]
    my_predbat.set_read_only = False
    my_predbat.inverter_needs_reset = False
    my_predbat.set_charge_window = True
    my_predbat.set_export_window = True
    my_predbat.set_soc_enable = True
    my_predbat.set_reserve_enable = False
    my_predbat.set_charge_low_power = False
    my_predbat.set_export_low_power = False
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
    my_predbat.reserve = 0
    my_predbat.reserve_percent = 0
    my_predbat.battery_rate_max_charge = my_predbat.battery_rate_max_discharge = my_predbat.battery_rate_max_export = my_predbat.battery_rate_max_charge_dc = RATE_MAX / 60000
    my_predbat.pv_forecast_minute = {}
    my_predbat.last_service_hash.clear()


def _run_cycle(my_predbat, inv, charge_limit_kwh=None, writes=None):
    """
    Run one execute_plan() cycle, with a charge window open now to charge_limit_kwh if given.

    If writes is a list, each RC select option and RC force discharge power written is appended to it, in order.
    Returns (status, the RC select option afterwards, the RC force discharge power afterwards).
    """
    now = my_predbat.minutes_now
    ha = my_predbat.ha_interface
    my_predbat.charge_window_best, my_predbat.charge_limit_best = [], []
    my_predbat.export_window_best, my_predbat.export_limits_best = [], []
    inv.charge_start_time_minutes = inv.charge_end_time_minutes = my_predbat.forecast_minutes
    if charge_limit_kwh is not None:
        my_predbat.charge_window_best, my_predbat.charge_limit_best = [{"start": now, "end": now + 60, "average": 5}], [charge_limit_kwh]
        inv.charge_start_time_minutes, inv.charge_end_time_minutes = now, now + 60

    base_call_service = my_predbat.call_service_wrapper

    def select_option(service, **kwargs):
        """Apply an RC select option and accept the call, as Home Assistant does, so a repeated stop is de-duplicated as it is live."""
        if service == "select/select_option" and kwargs.get("entity_id") == RC_SELECT:
            if writes is not None:
                writes.append((RC_SELECT, kwargs.get("option")))
            ha.dummy_items[RC_SELECT] = kwargs.get("option")
            return True
        if writes is not None and service == "number/set_value" and kwargs.get("entity_id") == RC_DISCHARGE_POWER:
            writes.append((RC_DISCHARGE_POWER, float(kwargs.get("value"))))
        return base_call_service(service, **kwargs)

    my_predbat.call_service_wrapper = select_option
    try:
        status, _ = my_predbat.execute_plan()
    finally:
        my_predbat.call_service_wrapper = base_call_service
    return status, ha.dummy_items.get(RC_SELECT), ha.dummy_items.get(RC_DISCHARGE_POWER)


def _check(test_name, label, got, expect):
    """Report a mismatch; return True when it failed."""
    if got != expect:
        print("ERROR: {} {}: got {} expected {}".format(test_name, label, got, expect))
        return True
    return False


def _check_cycle(test_name, label, result, expect_status, expect_option, expect_discharge_power):
    """Check one cycle's status, and the RC select option and RC force discharge power it left the inverter on."""
    status, option, discharge_power = result
    failed = False
    failed |= _check(test_name, label + " status", status, expect_status)
    failed |= _check(test_name, label + " RC select option", option, expect_option)
    failed |= _check(test_name, label + " RC force discharge power", float(discharge_power), float(expect_discharge_power))
    return failed


def test_solis_rc_holds(test_name, my_predbat):
    """A hold puts the RC select on force discharge with the discharge power at 0W; demand and a real charge are unchanged (#6772)."""
    print("**** Running Test: {} ****".format(test_name))
    inv = _build_rc_inverter(my_predbat)
    _setup_execute(my_predbat, inv)
    failed = False

    # Demand, no hold: the select returns to None (self-use) and discharge is at the maximum
    failed |= _check_cycle(test_name, "demand", _run_cycle(my_predbat, inv), "Demand", OPTION_NONE, RATE_MAX)

    # The reporter's case: the car charges and car_charging_from_battery is off. The discharge power alone
    # is ignored on None, so the hold has to put the select on force discharge as well
    my_predbat.car_charging_now = [True]
    failed |= _check_cycle(test_name, "hold for car", _run_cycle(my_predbat, inv), "Hold for car", OPTION_DISCHARGE, 0)

    # The car stops: back to self-use, discharge at the maximum again
    my_predbat.car_charging_now = [False]
    failed |= _check_cycle(test_name, "after the car hold", _run_cycle(my_predbat, inv), "Demand", OPTION_NONE, RATE_MAX)

    # A real charge still force charges
    failed |= _check_cycle(test_name, "charging", _run_cycle(my_predbat, inv, charge_limit_kwh=8.0), "Charging", OPTION_CHARGE, 0)

    # At the charge target (50%): held, not charged on and not released to self-use
    failed |= _check_cycle(test_name, "at the charge target", _run_cycle(my_predbat, inv, charge_limit_kwh=5.0), "Hold charging", OPTION_DISCHARGE, 0)

    # Just above it (target 49%, SoC 50%): the overshoot hold. Nothing else zeroes the discharge power in
    # this band, so without charge_discharge_with_rate the force discharge would run at the full rate and export
    failed |= _check_cycle(test_name, "just above the charge target", _run_cycle(my_predbat, inv, charge_limit_kwh=4.9), "Hold charging", OPTION_DISCHARGE, 0)

    # iBoost running with iboost_prevent_discharge: the same freeze path as the car hold
    _run_cycle(my_predbat, inv)
    my_predbat.iboost_enable = True
    my_predbat.iboost_prevent_discharge = True
    my_predbat.iboost_running_full = True
    failed |= _check_cycle(test_name, "hold for iBoost", _run_cycle(my_predbat, inv), "Hold for iBoost", OPTION_DISCHARGE, 0)
    my_predbat.iboost_running_full = False
    failed |= _check_cycle(test_name, "after the iBoost hold", _run_cycle(my_predbat, inv), "Demand", OPTION_NONE, RATE_MAX)
    return failed


def test_solis_rc_hold_edges(test_name, my_predbat):
    """
    The order of the RC writes on the cycles a hold starts and ends.

    No service in the template sends {power}, so execute_plan() makes the select change inside its
    per-inverter loop, before apply_rate_intent() writes the discharge power. Entering a hold therefore
    selects force discharge while the power is still at its Demand maximum and writes 0W after it; releasing
    one selects None before the power is restored, so there is no full-rate force discharge on release.
    """
    print("**** Running Test: {} ****".format(test_name))
    inv = _build_rc_inverter(my_predbat)
    _setup_execute(my_predbat, inv)
    failed = False
    _run_cycle(my_predbat, inv)

    writes = []
    my_predbat.car_charging_now = [True]
    _run_cycle(my_predbat, inv, writes=writes)
    failed |= _check(test_name, "hold entry writes", writes, [(RC_SELECT, OPTION_DISCHARGE), (RC_DISCHARGE_POWER, 0.0)])

    writes = []
    my_predbat.car_charging_now = [False]
    _run_cycle(my_predbat, inv, writes=writes)
    failed |= _check(test_name, "hold release writes", writes, [(RC_SELECT, OPTION_NONE), (RC_DISCHARGE_POWER, float(RATE_MAX))])
    return failed


def run_solis_rc_template_tests(my_predbat):
    """Run the solis_rc template hold tests."""
    try:
        failed = test_solis_rc_holds("solis_rc_template_holds", my_predbat)
        failed |= test_solis_rc_hold_edges("solis_rc_template_hold_edges", my_predbat)
        return failed
    finally:
        # The custom type is registered in the global INVERTER_DEF, which outlives this test's PredBat
        INVERTER_DEF.pop(RC_TYPE, None)
