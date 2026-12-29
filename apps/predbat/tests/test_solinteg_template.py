# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
"""
The Solinteg inverter set up by templates/solinteg.yaml and templates/solinteg_package.yaml.

Predbat calls one Home Assistant script with the complete state it wants. These tests build the inverter
from the template's own inverter: block and services, run execute_plan(), play the calls through a small
model of the script (restart mode, a delayed stop, only differing values written) and check the state the
inverter is left in and how much was written to it.
"""

import copy
import os

import yaml

from config import INVERTER_DEF
from inverter import Inverter
from tests.test_inverter import dummy_sleep

TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "templates")
TEST_TYPE = "SOLINTEG_TEMPLATE_TEST"
SCRIPT = "predbat_solinteg_control"
SERVICES = ["charge_start_service", "charge_stop_service", "charge_freeze_service", "discharge_start_service", "discharge_stop_service", "discharge_freeze_service"]
NOT_REGISTERS = ["settle"]

DEMAND = {"working_mode": "EMS General", "discharge_current": 200}
HOLD = {"working_mode": "EMS General", "discharge_current": 0.1}
CHARGE = {"working_mode": "EMS BattCtrl", "discharge_current": 200, "battery_power": -10.0, "grid_import": -20.0}
EXPORT = {"working_mode": "EMS BattCtrl", "discharge_current": 200, "battery_power": 10.0, "grid_import": 0.0}
FREEZE_EXPORT = {"working_mode": "Feed-In", "discharge_current": 200}


def _load(name):
    """The parsed contents of a file in templates/."""
    with open(os.path.join(TEMPLATES_DIR, name), encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def _check(test_name, label, got, expect):
    """Report a mismatch; return True when it failed."""
    if got != expect:
        print("ERROR: {} {}: got {} expected {}".format(test_name, label, got, expect))
        return True
    return False


class SolintegModel:
    """The inverter's registers behind the package's control script."""

    def __init__(self):
        """Start in the inverter's own General mode, which no service asks for."""
        self.registers = {"working_mode": "General", "discharge_current": 200, "battery_power": 0, "grid_export": 0, "grid_import": 0}
        self.calls = []
        self.writes = []

    def call_service(self, service, **kwargs):
        """Note a call to the script, and accept it as Home Assistant does."""
        if service == "script/turn_on" and kwargs.get("entity_id") == "script." + SCRIPT:
            self.calls.append(kwargs["variables"])
        return True

    def settle(self):
        """Play the calls made since last time: one that waits before writing is replaced by the call that follows it."""
        self.writes = []
        for index, variables in enumerate(self.calls):
            if variables.get("settle") and index + 1 < len(self.calls):
                continue
            for name in sorted(variables, key=lambda key: key == "working_mode"):
                if name not in NOT_REGISTERS and self.registers[name] != variables[name]:
                    self.registers[name] = variables[name]
                    self.writes.append(name)
        self.calls = []


def _build_inverter(my_predbat):
    """Build inverter 0 from the template's inverter: block and services, at 50% of 10kWh."""
    template = _load("solinteg.yaml")["pred_bat"]
    my_predbat.args["inverter_type"] = [TEST_TYPE]
    my_predbat.args["inverter"] = template["inverter"]
    my_predbat.args["num_inverters"] = 1
    my_predbat.args["givtcp_rest"] = None
    my_predbat.args["soc_max"] = 10
    for key in ["battery_rate_max", "inverter_limit", "inverter_limit_charge", "inverter_limit_discharge"]:
        my_predbat.args[key] = template[key]
    for key in ["charge_rate", "discharge_rate", "charge_rate_percent", "discharge_rate_percent", "device_id"]:
        my_predbat.args.pop(key, None)
    for name in SERVICES:
        my_predbat.args[name] = copy.deepcopy(template[name])
    inv = Inverter(my_predbat, 0)
    inv.sleep = dummy_sleep
    return inv


def _setup_execute(my_predbat, inv):
    """Configure my_predbat to drive inv through execute_plan() in Control charge & discharge mode."""
    my_predbat.inverters = [inv]
    my_predbat.set_read_only = False
    my_predbat.inverter_needs_reset = False
    my_predbat.set_charge_window = True
    my_predbat.set_export_window = True
    my_predbat.set_soc_enable = True
    my_predbat.set_reserve_enable = False
    my_predbat.set_charge_low_power = False
    my_predbat.set_export_low_power = False
    my_predbat.set_charge_freeze = True
    my_predbat.set_export_freeze = True
    my_predbat.set_export_freeze_only = False
    my_predbat.set_discharge_during_charge = True
    my_predbat.set_freeze_export_during_demand = False
    my_predbat.balance_inverters_enable = False
    my_predbat.iboost_enable = False
    my_predbat.num_cars = 0
    my_predbat.soc_max = inv.soc_max = 10
    my_predbat.soc_kw = inv.soc_kw = 5
    inv.soc_percent = 50
    my_predbat.reserve = 1
    my_predbat.reserve_percent = 10
    my_predbat.pv_forecast_minute = {}
    my_predbat.last_service_hash.clear()


def _run_cycle(my_predbat, inv, model, charge_limit=None, export_limit=None):
    """Run one execute_plan() cycle with a charge window (limit in kWh) or an export window (limit in %) open now; return the status."""
    now = my_predbat.minutes_now
    my_predbat.charge_window_best, my_predbat.charge_limit_best = [], []
    my_predbat.export_window_best, my_predbat.export_limits_best = [], []
    inv.charge_start_time_minutes = inv.charge_end_time_minutes = my_predbat.forecast_minutes
    window = {"start": now, "end": now + 60, "average": 5}
    if charge_limit is not None:
        my_predbat.charge_window_best, my_predbat.charge_limit_best = [window], [charge_limit]
        inv.charge_start_time_minutes, inv.charge_end_time_minutes = now, now + 60
    if export_limit is not None:
        my_predbat.export_window_best, my_predbat.export_limits_best = [window], [export_limit]

    base_call_service = my_predbat.call_service_wrapper
    my_predbat.call_service_wrapper = model.call_service
    try:
        status, _ = my_predbat.execute_plan()
    finally:
        my_predbat.call_service_wrapper = base_call_service
    model.settle()
    return status


def test_solinteg_plan_states(test_name, my_predbat):
    """Each plan state leaves the right registers, changes the mode at most once, and a repeat of it writes nothing."""
    print("**** Running Test: {} ****".format(test_name))
    inv = _build_inverter(my_predbat)
    _setup_execute(my_predbat, inv)
    model = SolintegModel()
    failed = False
    cycles = [
        ("demand", {}, "Demand", DEMAND),
        ("charge", {"charge_limit": 8.0}, "Charging", CHARGE),
        ("hold at the charge target", {"charge_limit": 5.0}, "Hold charging", HOLD),
        ("charge after a hold", {"charge_limit": 8.0}, "Charging", CHARGE),
        ("export after a charge", {"export_limit": 10}, "Exporting", EXPORT),
        ("freeze export", {"export_limit": 99}, "Freeze exporting", FREEZE_EXPORT),
        ("freeze charge", {"charge_limit": 1.0}, "Freeze charging", HOLD),
        ("export after a hold", {"export_limit": 10}, "Exporting", EXPORT),
        ("demand after an export", {}, "Demand", DEMAND),
    ]
    for label, plan, expect_status, expect in cycles:
        status = _run_cycle(my_predbat, inv, model, **plan)
        failed |= _check(test_name, label + " status", status.split(" target")[0], expect_status)
        failed |= _check(test_name, label + " registers", {name: model.registers[name] for name in expect}, expect)
        failed |= _check(test_name, label + " mode written at most once, and last", "working_mode" in model.writes[:-1], False)
        _run_cycle(my_predbat, inv, model, **plan)
        failed |= _check(test_name, label + " repeated writes", model.writes, [])
        failed |= _check(test_name, label + " repeated registers", {name: model.registers[name] for name in expect}, expect)
    return failed


def test_solinteg_self_heal(test_name, my_predbat):
    """A charge or export that was changed from outside is put right on the next cycle."""
    print("**** Running Test: {} ****".format(test_name))
    inv = _build_inverter(my_predbat)
    _setup_execute(my_predbat, inv)
    model = SolintegModel()
    failed = False
    for label, plan, expect in [("charge", {"charge_limit": 8.0}, CHARGE), ("export", {"export_limit": 10}, EXPORT)]:
        _run_cycle(my_predbat, inv, model, **plan)
        model.registers["working_mode"] = "General"
        _run_cycle(my_predbat, inv, model, **plan)
        failed |= _check(test_name, label + " restored", model.registers["working_mode"], expect["working_mode"])
        failed |= _check(test_name, label + " writes", model.writes, ["working_mode"])
    return failed


def test_solinteg_files_match(test_name):
    """The template only calls the package's script, through script.turn_on, with fields the script has."""
    print("**** Running Test: {} ****".format(test_name))
    failed = False
    template = _load("solinteg.yaml")["pred_bat"]
    script = _load("solinteg_package.yaml")["script"][SCRIPT]
    failed |= _check(test_name, "script mode", script["mode"], "restart")
    failed |= _check(test_name, "script writes the mode last", script["sequence"][-1]["then"][0]["action"], "select.select_option")
    for name in SERVICES:
        for entry in template[name]:
            failed |= _check(test_name, name + " service", (entry["service"], entry["entity_id"]), ("script.turn_on", "script." + SCRIPT))
            failed |= _check(test_name, name + " unknown fields", sorted(set(entry["variables"]) - set(script["fields"])), [])
            missing = [field for field, detail in script["fields"].items() if detail.get("required") and field not in entry["variables"]]
            failed |= _check(test_name, name + " missing fields", missing, [])
    # Predbat calls discharge_stop_service after a charge start or freeze as well, so repeating it would undo them
    failed |= _check(test_name, "discharge_stop_service repeat", any(entry.get("repeat") for entry in template["discharge_stop_service"]), False)
    for service, limit in [("charge_start_service", "inverter_limit_charge"), ("discharge_start_service", "inverter_limit_discharge")]:
        failed |= _check(test_name, limit + " matches " + service, template[limit][0], abs(template[service][0]["variables"]["battery_power"]) * 1000)
    return failed


def run_solinteg_template_tests(my_predbat):
    """Run the Solinteg template and package tests."""
    try:
        failed = test_solinteg_files_match("solinteg_files_match")
        failed |= test_solinteg_plan_states("solinteg_plan_states", my_predbat)
        failed |= test_solinteg_self_heal("solinteg_self_heal", my_predbat)
        return failed
    finally:
        # The custom type is registered in the global INVERTER_DEF, which outlives this test's PredBat
        INVERTER_DEF.pop(TEST_TYPE, None)
