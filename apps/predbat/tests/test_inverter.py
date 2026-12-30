# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

import json
import io
import copy
import yaml
import os
import pytz
from datetime import datetime, timedelta
from userinterface import DEBUG_YAML_LOADER, dump_debug_yaml
from utils import calc_percent_limit, is_entity_id
from tests.test_infra import TestHAInterface, run_async
from predbat import PredBat
from inverter import Inverter, within_fuzzy, SOLIS_MISSING_SWITCH_CHARGE, SOLIS_MISSING_SWITCH_DISCHARGE, SOLIS_MISSING_SWITCH_HOLD
from givtcp_rest import GivTCPRest
from gecloud import status_poll_seconds_from
from config import INVERTER_DEF
from const import INVERTER_MAX_RETRY, MINUTE_WATT, TIME_FORMAT_SECONDS


def test_foxess_support_discharge_freeze_matches_foxcloud():
    """
    FoxESS (modbus) and FoxCloud are the same hardware via two different connection methods - "feed-in
    first"/freeze export does not hold SoC flat on either, PV above the export limit still charges the
    battery instead of being clipped (#4207). Both are now True: that spillover-charges-the-battery
    behaviour is correctly modelled (prediction.py's freeze branch, gated on support_feedin_first)
    rather than being a reason to disable freeze outright for this hardware - see
    test_freeze_export_recapture_beyond_limit in test_optimise_solar.py for the modelling itself.
    """
    failed = False
    if INVERTER_DEF["FoxESS"]["support_discharge_freeze"] is not True:
        print("ERROR: FoxESS support_discharge_freeze should be True, got {}".format(INVERTER_DEF["FoxESS"]["support_discharge_freeze"]))
        failed = True
    if INVERTER_DEF["FoxESS"]["support_discharge_freeze"] != INVERTER_DEF["FoxCloud"]["support_discharge_freeze"]:
        print("ERROR: FoxESS support_discharge_freeze ({}) should match FoxCloud ({}) - same hardware, different connection method".format(INVERTER_DEF["FoxESS"]["support_discharge_freeze"], INVERTER_DEF["FoxCloud"]["support_discharge_freeze"]))
        failed = True
    return failed


def test_has_solis_energy_control_is_opt_in():
    """
    has_solis_energy_control says Predbat drives the Solis Energy Storage Control Switch. Both
    Modbus Solis types need it - FB00 firmware moved the timed charge enable into the slot
    registers, but the switch's grid charging bit still decides whether a charge slot can charge
    from the grid at all, and a SolisCloud session can leave it cleared.
    """
    failed = False
    expect_solis = {"GS", "GS_fb00"}

    for inverter_type, definition in INVERTER_DEF.items():
        declared = definition.get("has_solis_energy_control", False)
        if declared != (inverter_type in expect_solis):
            print("ERROR: {} has_solis_energy_control should be {}, got {}".format(inverter_type, inverter_type in expect_solis, declared))
            failed = True

    # FB00 freezes a charge by switching grid charging off inside the charge slot, and an export by
    # switching to Feed-in priority
    for key in ("support_charge_freeze", "support_discharge_freeze"):
        if INVERTER_DEF["GS_fb00"][key] is not True:
            print("ERROR: GS_fb00 {} should be True, got {}".format(key, INVERTER_DEF["GS_fb00"][key]))
            failed = True
    return failed


def test_solis_energy_control(test_name, my_predbat, ha, inverter_type, switch_state, action, expect_state, configured=True):
    """
    The Solis Energy Storage Control Switch ends up where the inverter type needs it after action(inv).

    GS has no target SoC, so adjust_battery_target reaches the switch through mimic_target_soc and
    uses its Timed Charge/Discharge bit as the charge enable (35). GS_fb00 has a target SoC and slot
    enables, so adjust_charge_immediate - which execute calls every cycle - keeps the switch on
    Backup/Reserve (49): Self-Use with the Battery Reserve bit, so the reserve Predbat writes (the
    Reserved SOC) is a real discharge floor, and grid charging allowed. A freeze or hold turns grid
    charging off, Backup/Reserve - No Grid Charging (17), so the inverter cannot import to reach a reserve
    raised to SoC + 1. Each type has exactly one writer, so the two never fight.
    """
    failed = False
    print("Test: {}".format(test_name))

    entity_id = "select.solis_energy_storage_control_switch"
    # Restored whole: constructing a GS Inverter repoints charge_limit and friends at Predbat-made sensors
    saved_args = copy.deepcopy(my_predbat.args)
    services = []
    orig_call = my_predbat.call_service_wrapper
    try:
        my_predbat.args["inverter_type"] = [inverter_type]
        if configured:
            my_predbat.args["energy_control_switch"] = entity_id
        else:
            my_predbat.args.pop("energy_control_switch", None)
        ha.dummy_items[entity_id] = switch_state
        ha.dummy_items["number.charge_limit"] = 100

        inv = Inverter(my_predbat, 0, quiet=True)
        inv.sleep = dummy_sleep
        inv.soc_percent = 50
        my_predbat.call_service_wrapper = lambda service, **kwargs: services.append((service, kwargs.get("entity_id"))) or orig_call(service, **kwargs)
        action(inv)
    finally:
        my_predbat.call_service_wrapper = orig_call
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)

    state = ha.get_state(entity_id)
    if state != expect_state:
        print("ERROR: {}: energy control switch should be {} got {}".format(test_name, expect_state, state))
        failed = True

    switch_writes = [service for service, target in services if target == entity_id]
    if state == switch_state and switch_writes:
        print("ERROR: {}: switch already at {} but was written {}".format(test_name, state, switch_writes))
        failed = True
    return failed


def test_solis_gs_current_hold(my_predbat, ha):
    """
    A GS hold at 0 A survives every other writer of the timed current, in both directions, end to end on a real Inverter (#5972).

    GS has no target SoC, so a hold at the target is mimic_target_soc writing 0 A to the timed current. In
    execute_plan apply_inverter_rates then calls adjust_charge_rate / adjust_discharge_rate, whose #4415
    re-assert used to write the full current straight back, and a forced export or a re-enabled charge
    window wrote it before mimic_target_soc each cycle. cycle() runs one execute_plan's worth in order:
    start the hold cycle, the in-loop body, end the hold cycle, then the rate pass. Each step is
    (description, action, expected charge current, expected discharge current, expected register writes or
    None), with the battery at 50 V.
    """
    failed = False
    print("Test: solis_gs_current_hold")
    charge_entity = "number.timed_charge_current"
    discharge_entity = "number.timed_discharge_current"
    touched = ["select.solis_energy_storage_control_switch", "number.charge_limit", charge_entity, discharge_entity]
    saved_items = {key: ha.dummy_items[key] for key in touched if key in ha.dummy_items}
    saved_args = copy.deepcopy(my_predbat.args)
    try:
        my_predbat.args["inverter_type"] = ["GS"]
        my_predbat.args["energy_control_switch"] = "select.solis_energy_storage_control_switch"
        my_predbat.args["timed_charge_current"] = charge_entity
        my_predbat.args["timed_discharge_current"] = discharge_entity
        ha.dummy_items["select.solis_energy_storage_control_switch"] = "Self-Use"
        ha.dummy_items["number.charge_limit"] = 100
        ha.dummy_items[charge_entity] = 60.0
        ha.dummy_items[discharge_entity] = 60.0

        inv = Inverter(my_predbat, 0, quiet=True)
        inv.sleep = dummy_sleep
        inv.rest_data = None
        inv.rest_api = None
        inv.battery_voltage = 50.0
        inv.inv_current_dp = 1

        def at_soc(soc, action):
            """Set the SoC, then run action."""
            inv.soc_percent = soc
            action()

        # The rates are the inverter's maxima, which the rate entities Predbat creates for GS are seeded with
        charge_w = inv.battery_rate_max_charge * MINUTE_WATT
        discharge_w = inv.battery_rate_max_discharge * MINUTE_WATT
        full_charge = round(charge_w / 50.0, 1)
        full_discharge = round(discharge_w / 50.0, 1)
        rates = lambda: (inv.adjust_charge_rate(charge_w), inv.adjust_discharge_rate(discharge_w))

        def cycle(*body):
            """One execute_plan: start the hold cycle, run the in-loop body, end the hold cycle, then the rate pass."""
            inv.start_current_hold_cycle()
            for action in body:
                action()
            inv.end_current_hold_cycle()
            rates()

        hold_charge = lambda: inv.adjust_battery_target(50, isCharging=True)
        hold_export = lambda: inv.adjust_battery_target(50, isExporting=True)
        # The writers that run before mimic_target_soc in the loop: a re-enabled charge window and a forced export
        enable_charge = lambda: inv.enable_charge_discharge_with_time_current("charge", True)
        enable_export = lambda: inv.enable_charge_discharge_with_time_current("discharge", True)
        steps = [
            ("rates with no hold", rates, full_charge, full_discharge, None),
            ("charge hold at the target", lambda: at_soc(50, lambda: cycle(hold_charge)), 0.0, full_discharge, None),
            ("renewed hold: no writer lifts it and nothing is written", lambda: cycle(enable_charge, hold_charge), 0.0, full_discharge, 0),
            ("60 s rebalance between cycles keeps the hold", rates, 0.0, full_discharge, 0),
            ("a cycle that does not renew the hold restores the current, with no rate pass needed", lambda: (inv.start_current_hold_cycle(), inv.end_current_hold_cycle()), full_charge, full_discharge, None),
            ("charge hold above the target (grid charge off)", lambda: at_soc(60, lambda: cycle(hold_charge)), 0.0, full_discharge, None),
            ("below the target the hold ends within the cycle", lambda: at_soc(40, lambda: cycle(enable_charge, hold_charge)), full_charge, full_discharge, None),
            ("export hold at the target", lambda: at_soc(50, lambda: cycle(enable_export, hold_export)), full_charge, 0.0, None),
            ("renewed export hold: the forced export does not lift it and nothing is written", lambda: cycle(enable_export, hold_export), full_charge, 0.0, 0),
            ("above the export target the hold ends within the cycle", lambda: at_soc(60, lambda: cycle(enable_export, hold_export)), full_charge, full_discharge, None),
            ("export hold again", lambda: at_soc(50, lambda: cycle(hold_export)), full_charge, 0.0, None),
            ("plan leaves export within the cycle: mimic's ECO path releases the hold", lambda: cycle(lambda: inv.adjust_battery_target(100)), full_charge, full_discharge, None),
            ("export hold before dipping below its target", lambda: at_soc(50, lambda: cycle(hold_export)), full_charge, 0.0, None),
            ("below the export target the end of the cycle restores the current", lambda: at_soc(40, lambda: (inv.start_current_hold_cycle(), hold_export(), inv.end_current_hold_cycle())), full_charge, full_discharge, None),
            ("charge hold for the rate-pass test", lambda: at_soc(50, lambda: cycle(hold_charge)), 0.0, full_discharge, None),
            ("unrenewed hold the rate pass will write is only released: no write here", lambda: (inv.start_current_hold_cycle(), inv.end_current_hold_cycle(rate_pass_writes={"charge", "discharge"})), 0.0, full_discharge, 0),
            ("then the rate pass writes the current", rates, full_charge, full_discharge, None),
            ("charge hold for the read-only test", lambda: at_soc(50, lambda: cycle(hold_charge)), 0.0, full_discharge, None),
            ("read-only writes nothing and keeps the hold", lambda: (inv.start_current_hold_cycle(), inv.end_current_hold_cycle(read_only=True)), 0.0, full_discharge, 0),
            ("a rebalance during read-only cannot lift it", lambda: inv.adjust_charge_rate(charge_w), 0.0, full_discharge, 0),
            ("battery voltage unknown: the hold is kept, as the restore can not be written", lambda: (setattr(inv, "battery_voltage", None), inv.start_current_hold_cycle(), inv.end_current_hold_cycle()), 0.0, full_discharge, 0),
            (
                "battery voltage unknown with a rate pass due: still kept, as the re-assert can not write either",
                lambda: (setattr(inv, "battery_voltage", None), inv.start_current_hold_cycle(), inv.end_current_hold_cycle(rate_pass_writes={"charge", "discharge"})),
                0.0,
                full_discharge,
                0,
            ),
            ("first control cycle afterwards restores it", lambda: (setattr(inv, "battery_voltage", 50.0), inv.start_current_hold_cycle(), inv.end_current_hold_cycle()), full_charge, full_discharge, None),
            ("hold for the reset test", lambda: at_soc(50, lambda: cycle(hold_charge, hold_export)), 0.0, 0.0, None),
            ("an export-only reset releases only the export hold", lambda: (inv.release_current_holds(["discharge"]), rates()), 0.0, full_discharge, None),
            ("voltage unknown: a release keeps the hold, as the write after it can not happen", lambda: (setattr(inv, "battery_voltage", None), inv.release_current_holds(), setattr(inv, "battery_voltage", 50.0), rates()), 0.0, full_discharge, None),
            ("reset or calibration releases every hold before writing full rates", lambda: (inv.release_current_holds(), rates()), full_charge, full_discharge, None),
            ("charge hold before a 100% target", lambda: at_soc(50, lambda: cycle(hold_charge)), 0.0, full_discharge, None),
            # soc_percent rounds 99.5% up to 100, so a hold at a 100% target would stop the top-up short of full (#6501)
            ("a 100% target reading 100% keeps charging: the hold is released", lambda: at_soc(100, lambda: cycle(lambda: inv.adjust_battery_target(100, isCharging=True))), full_charge, full_discharge, None),
            ("and is not re-sent each cycle", lambda: cycle(lambda: inv.adjust_battery_target(100, isCharging=True)), full_charge, full_discharge, 0),
            # A freeze charge's target is the current SoC, which also reads 100 from 99.5%: a freeze still holds there
            ("a freeze charge reading 100% still holds at 0 A", lambda: cycle(lambda: inv.adjust_battery_target(100, isCharging=True, isFreezeCharge=True)), 0.0, full_discharge, None),
        ]
        for description, action, expect_charge, expect_discharge, expect_writes in steps:
            writes_before = inv.count_register_writes
            action()
            charge_current = ha.get_state(charge_entity)
            discharge_current = ha.get_state(discharge_entity)
            if charge_current != expect_charge or discharge_current != expect_discharge:
                print("ERROR: solis_gs_current_hold: {}: currents should be charge {} discharge {}, got {} {}".format(description, expect_charge, expect_discharge, charge_current, discharge_current))
                failed = True
            writes = inv.count_register_writes - writes_before
            if expect_writes is not None and writes != expect_writes:
                print("ERROR: solis_gs_current_hold: {}: expected {} register writes, got {}".format(description, expect_writes, writes))
                failed = True
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        for key in touched:
            if key in saved_items:
                ha.dummy_items[key] = saved_items[key]
            else:
                ha.dummy_items.pop(key, None)
    return failed


def test_solis_energy_control_missing_warnings(my_predbat, ha):
    """
    With no energy_control_switch on GS_fb00, a freeze or hold warns that it cannot be enforced, as a charge warns
    that grid charging cannot be made sure of; each is a warning at most hourly and Info in between, and idle says
    nothing. On GS the charge and discharge enables warn the same way, and eco says nothing (#5857).
    """
    failed = False
    print("Test: solis_energy_control_missing_warnings")
    saved_args = copy.deepcopy(my_predbat.args)
    saved_charge_limit = ha.dummy_items.get("number.charge_limit")
    saved_now = my_predbat.now_utc
    try:
        prefix = "energy_control_switch is not set in apps.yaml, so "
        for inverter_type, steps, expected in (
            (
                "GS_fb00",
                ("freeze", "freeze", "charge", "charge", "idle", "later", "freeze", "charge", "earlier", "freeze"),
                [
                    ("Warn", SOLIS_MISSING_SWITCH_HOLD),
                    ("Info", SOLIS_MISSING_SWITCH_HOLD),
                    ("Warn", SOLIS_MISSING_SWITCH_CHARGE),
                    ("Info", SOLIS_MISSING_SWITCH_CHARGE),
                    ("Warn", SOLIS_MISSING_SWITCH_HOLD),
                    ("Warn", SOLIS_MISSING_SWITCH_CHARGE),
                    ("Warn", SOLIS_MISSING_SWITCH_HOLD),
                ],
            ),
            ("GS", ("enable_charge", "enable_charge", "enable_discharge", "enable_eco"), [("Warn", SOLIS_MISSING_SWITCH_CHARGE), ("Info", SOLIS_MISSING_SWITCH_CHARGE), ("Warn", SOLIS_MISSING_SWITCH_DISCHARGE)]),
        ):
            log_messages = []
            orig_log = my_predbat.log
            try:
                my_predbat.args["inverter_type"] = [inverter_type]
                my_predbat.args.pop("energy_control_switch", None)
                ha.dummy_items["number.charge_limit"] = 100
                inv = Inverter(my_predbat, 0, quiet=True)
                inv.sleep = dummy_sleep
                inv.soc_percent = 50
                my_predbat.log = lambda msg, *args, **kwargs: log_messages.append(str(msg))
                for step in steps:
                    if step == "freeze":
                        inv.adjust_charge_immediate(50, freeze=True)
                    elif step in ("charge", "idle"):
                        inv.adjust_charge_immediate(100 if step == "charge" else 0)
                    elif step == "later":
                        my_predbat.now_utc += timedelta(minutes=61)
                    elif step == "earlier":
                        my_predbat.now_utc -= timedelta(minutes=120)  # the clock set back: the next message warns again
                    else:
                        inv.alt_charge_discharge_enable(step.split("_")[1], True)
            finally:
                my_predbat.log = orig_log
                my_predbat.now_utc = saved_now
                my_predbat.args.clear()
                my_predbat.args.update(saved_args)

            missing = [msg for msg in log_messages if prefix in msg]
            want = ["{}: Inverter 0 {}{}".format(level, prefix, text) for level, text in expected]
            if missing != want:
                print("ERROR: solis_energy_control_missing_warnings {}: expected {} got {}".format(inverter_type, want, missing))
                failed = True
    finally:
        if saved_charge_limit is None:
            ha.dummy_items.pop("number.charge_limit", None)
        else:
            ha.dummy_items["number.charge_limit"] = saved_charge_limit
    return failed


def test_custom_type_respects_configured_time_entity(my_predbat):
    """
    Regression test for issue #4738: for an inverter type whose charge_time_format is not
    HH:MM:SS, a real time entity the user set in apps.yaml for charge/discharge start/end time must
    be used, not silently replaced by a self-created dummy sensor.

    "Set in apps.yaml" is judged from args_from_apps_yaml, the snapshot taken before Predbat's own
    defaulting, so a dummy Predbat wrote into args on an earlier refresh never reads back as user
    configuration. Since #5126 inverters persist and refresh_config() runs every plan cycle, so the
    refresh path is tested on one object as well as fresh construction.
    """
    failed = False
    print("Test: test_custom_type_respects_configured_time_entity")

    # Restored in place: other objects hold a reference to this dict, so rebinding the attribute
    # would leave them with the mutated one
    saved_args = copy.deepcopy(my_predbat.args)
    had_raw = hasattr(my_predbat, "args_from_apps_yaml")
    saved_raw = copy.deepcopy(getattr(my_predbat, "args_from_apps_yaml", None))
    # Each construction also writes its dummy entities into the shared HA mock
    saved_items = dict(getattr(my_predbat.ha_interface, "dummy_items", {}))
    test_types = ["TEST_TIME_ENTITY", "TEST_TIME_ENTITY_2"]
    saved_defs = {name: copy.deepcopy(INVERTER_DEF.get(name)) for name in test_types}
    time_args = ["charge_start_time", "charge_end_time", "discharge_start_time", "discharge_end_time"]

    def configure(apps_yaml):
        """Stand in for loading apps.yaml: args and its pre-defaulting snapshot both get the values."""
        for arg in time_args:
            my_predbat.args.pop(arg, None)
        my_predbat.args.update(copy.deepcopy(apps_yaml))
        my_predbat.args_from_apps_yaml = copy.deepcopy(apps_yaml)

    def dummy(arg, inverter_type="TEST_TIME_ENTITY", inverter_id=0):
        """The entity id create_entity() gives this inverter's dummy."""
        return "sensor.{}_{}_{}_{}".format(my_predbat.prefix, inverter_type, inverter_id, arg)

    def check(case, arg, expected, inverter_id=0):
        """Report a mismatch in the live args slot."""
        got = my_predbat.args[arg][inverter_id]
        if got != expected:
            print("ERROR: test_custom_type_respects_configured_time_entity: {}: {}[{}] should be {}, got {}".format(case, arg, inverter_id, expected, got))
            return True
        return False

    try:
        my_predbat.args["inverter_type"] = ["TEST_TIME_ENTITY"]
        my_predbat.args["inverter"] = {"charge_time_format": "S", "has_time_window": True, "has_charge_enable_time": True, "has_discharge_enable_time": True}
        my_predbat.args["givtcp_rest"] = None

        # Case 1: real entities set in apps.yaml are kept, on construction and on every refresh
        configure({arg: ["time.real_" + arg] for arg in time_args})
        inv = Inverter(my_predbat, 0, quiet=True)
        inv.refresh_config()
        for arg in time_args:
            failed |= check("apps.yaml list value", arg, "time.real_" + arg)

        # Case 2: a single (non-list) value in apps.yaml is kept too - create_missing_arg() turns a
        # single value into a list of defaults, so it has to be put back
        configure({"discharge_start_time": "time.real_single"})
        Inverter(my_predbat, 0, quiet=True)
        failed |= check("apps.yaml single value", "discharge_start_time", "time.real_single")

        # Case 3: nothing set - the dummy is created
        configure({})
        inv = Inverter(my_predbat, 0, quiet=True)
        failed |= check("unset", "discharge_start_time", dummy("discharge_start_time"))

        # Case 4: persisted object - refresh keeps its own dummy (it is not in apps.yaml, so it never
        # reads back as configuration) and re-creates the state if HA has lost it
        my_predbat.ha_interface.dummy_items.pop(dummy("discharge_start_time"), None)
        inv.refresh_config()
        failed |= check("refresh after HA lost the dummy", "discharge_start_time", dummy("discharge_start_time"))
        if my_predbat.get_state_wrapper(dummy("discharge_start_time")) is None:
            print("ERROR: test_custom_type_respects_configured_time_entity: refresh should re-create the dummy state HA lost")
            failed = True

        # Case 5: the inverter type changes on the persisted object, as it does in production (execute.py
        # refreshes rather than rebuilds) - the old type's dummy is replaced by the new type's
        my_predbat.args["inverter_type"] = ["TEST_TIME_ENTITY_2"]
        inv.refresh_config()
        failed |= check("type change on refresh", "discharge_start_time", dummy("discharge_start_time", "TEST_TIME_ENTITY_2"))
        my_predbat.args["inverter_type"] = ["TEST_TIME_ENTITY"]

        # Case 6: a bare placeholder set in apps.yaml (the shipped Sofar templates do this) is not an
        # entity - the dummy replaces it. And it stays a dummy on refresh: apps.yaml did set the key,
        # but not to an entity, so the dummy now in the live slot must not be trusted as configured
        configure({"discharge_start_time": ["00:00:00"]})
        inv = Inverter(my_predbat, 0, quiet=True)
        failed |= check("bare placeholder", "discharge_start_time", dummy("discharge_start_time"))
        my_predbat.ha_interface.dummy_items.pop(dummy("discharge_start_time"), None)
        inv.refresh_config()
        if my_predbat.get_state_wrapper(dummy("discharge_start_time")) is None:
            print("ERROR: test_custom_type_respects_configured_time_entity: bare placeholder: the dummy was read back as configured on refresh and its lost state not re-created")
            failed = True

        # Case 7: an entity in args that apps.yaml never set is not user configuration
        configure({})
        my_predbat.args["discharge_start_time"] = ["time.not_from_apps_yaml"]
        Inverter(my_predbat, 0, quiet=True)
        failed |= check("entity not from apps.yaml", "discharge_start_time", dummy("discharge_start_time"))

        # Case 8: apps.yaml names inverter 0 only. Inverter 1 gets its own dummy, and it is still
        # treated as a dummy on refresh - its live slot then holds an entity id, but apps.yaml set
        # nothing for it, so a lost state must be re-created rather than the slot trusted as configured
        my_predbat.args["inverter_type"] = ["TEST_TIME_ENTITY", "TEST_TIME_ENTITY"]
        configure({"discharge_start_time": ["time.real_inverter0"]})
        Inverter(my_predbat, 0, quiet=True)
        inv1 = Inverter(my_predbat, 1, quiet=True)
        my_predbat.ha_interface.dummy_items.pop(dummy("discharge_start_time", inverter_id=1), None)
        inv1.refresh_config()
        failed |= check("multi-inverter, inverter 0", "discharge_start_time", "time.real_inverter0", 0)
        failed |= check("multi-inverter, inverter 1", "discharge_start_time", dummy("discharge_start_time", inverter_id=1), 1)
        if my_predbat.get_state_wrapper(dummy("discharge_start_time", inverter_id=1)) is None:
            print("ERROR: test_custom_type_respects_configured_time_entity: multi-inverter: inverter 1's dummy was read back as configured and its lost state not re-created")
            failed = True

        # Case 8b: a single value in apps.yaml is inverter 0's - inverter 1 gets its own dummy and
        # keeps treating it as one on refresh
        configure({"discharge_start_time": "time.real_single"})
        Inverter(my_predbat, 0, quiet=True)
        inv1 = Inverter(my_predbat, 1, quiet=True)
        my_predbat.ha_interface.dummy_items.pop(dummy("discharge_start_time", inverter_id=1), None)
        inv1.refresh_config()
        failed |= check("single value, inverter 0", "discharge_start_time", "time.real_single", 0)
        failed |= check("single value, inverter 1", "discharge_start_time", dummy("discharge_start_time", inverter_id=1), 1)
        if my_predbat.get_state_wrapper(dummy("discharge_start_time", inverter_id=1)) is None:
            print("ERROR: test_custom_type_respects_configured_time_entity: single value: inverter 1's dummy was read back as configured and its lost state not re-created")
            failed = True
        my_predbat.args["inverter_type"] = ["TEST_TIME_ENTITY"]

        # Case 9: a malformed value (a nested list) must not crash the refresh; the dummy is used
        configure({"discharge_start_time": [["time.nested"]]})
        Inverter(my_predbat, 0, quiet=True)
        failed |= check("malformed value", "discharge_start_time", dummy("discharge_start_time"))

        # Case 10: a re: pattern that matched nothing. auto_config() deletes a single unmatched key and
        # leaves None in an unmatched list slot, so the first cycle writes the dummy there - and from
        # then on the pattern must not make that dummy read back as the user's entity
        for shape, apps_yaml_value, live_value in (("single", "re:(time\\.nothing_.*)", None), ("list", ["re:(time\\.nothing_.*)"], [None])):
            configure({})
            my_predbat.args_from_apps_yaml = {"discharge_start_time": apps_yaml_value}
            if live_value is not None:
                my_predbat.args["discharge_start_time"] = live_value
            inv = Inverter(my_predbat, 0, quiet=True)
            failed |= check("unmatched re: ({})".format(shape), "discharge_start_time", dummy("discharge_start_time"))
            my_predbat.ha_interface.dummy_items.pop(dummy("discharge_start_time"), None)
            inv.refresh_config()
            if my_predbat.get_state_wrapper(dummy("discharge_start_time")) is None:
                print("ERROR: test_custom_type_respects_configured_time_entity: unmatched re: ({}): the dummy was read back as configured and its lost state not re-created".format(shape))
                failed = True
            my_predbat.args["inverter_type"] = ["TEST_TIME_ENTITY_2"]
            inv.refresh_config()
            failed |= check("unmatched re: ({}), type change".format(shape), "discharge_start_time", dummy("discharge_start_time", "TEST_TIME_ENTITY_2"))
            my_predbat.args["inverter_type"] = ["TEST_TIME_ENTITY"]

        # Case 11: a re: pattern that did match is the user's entity, and stays so across refreshes
        configure({})
        my_predbat.args_from_apps_yaml = {"discharge_start_time": ["re:(time\\.matched_.*)"]}
        my_predbat.args["discharge_start_time"] = ["time.matched_x"]
        inv = Inverter(my_predbat, 0, quiet=True)
        inv.refresh_config()
        failed |= check("matched re:", "discharge_start_time", "time.matched_x")
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        if had_raw:
            my_predbat.args_from_apps_yaml = saved_raw
        elif hasattr(my_predbat, "args_from_apps_yaml"):
            del my_predbat.args_from_apps_yaml
        items = getattr(my_predbat.ha_interface, "dummy_items", None)
        if items is not None:
            items.clear()
            items.update(saved_items)
        for name, saved_def in saved_defs.items():
            if saved_def is None:
                INVERTER_DEF.pop(name, None)
            else:
                INVERTER_DEF[name] = saved_def

    return failed


def test_ems_discharge_slot_kept_at_whole_day(my_predbat):
    """
    A GivEnergy EMS wired up by hand (GivTCP or GE Local) names the EMS's discharge slot 1 as idle_start_time/idle_end_time.

    That slot has to span the whole day or the plant cannot discharge outside it. Older versions wrote it as an idle
    window, so ems_discharge_slot_reset() puts it back to 00:00-23:59 and adjust_idle_time() never writes a window there.
    """
    failed = False
    print("Test: test_ems_discharge_slot_kept_at_whole_day")
    saved_args = copy.deepcopy(my_predbat.args)
    had_raw = hasattr(my_predbat, "args_from_apps_yaml")
    saved_raw = copy.deepcopy(getattr(my_predbat, "args_from_apps_yaml", None))
    saved_now = my_predbat.now_utc
    items = my_predbat.ha_interface.dummy_items
    saved_items = dict(items)
    start_id, end_id = "select.givtcp_ems_discharge_start_time_slot_1", "select.givtcp_ems_discharge_end_time_slot_1"

    def build(start, end, inverter_type="GEE", entities=(start_id, end_id), inverter_id=0):
        """An inverter whose apps.yaml names these entities as its idle window, holding these times."""
        apps_yaml = {"idle_start_time": [entities[0]] * 2, "idle_end_time": [entities[1]] * 2, "inverter_type": [inverter_type] * 2}
        my_predbat.args.update(copy.deepcopy(apps_yaml))
        my_predbat.args["givtcp_rest"] = None
        my_predbat.args_from_apps_yaml = copy.deepcopy(apps_yaml)
        items[entities[0]], items[entities[1]] = start, end
        inv = Inverter(my_predbat, inverter_id, quiet=True)
        inv.sleep = lambda seconds: None
        return inv

    def check(case, expected, entities=(start_id, end_id)):
        """Report a mismatch in what the EMS slot holds."""
        got = (items[entities[0]], items[entities[1]])
        if got != expected:
            print("ERROR: test_ems_discharge_slot_kept_at_whole_day: {}: the slot should be {} got {}".format(case, expected, got))
            return True
        return False

    whole_day = ("00:00:00", "23:59:00")
    try:
        # Whatever an older version left behind is put back, for the second inverter sharing the EMS as well
        for inverter_id in (0, 1):
            for start, end in (("00:00:00", "00:00:00"), ("12:00:00", "16:00:00"), ("00:00:00", "16:00:00")):
                build(start, end, inverter_id=inverter_id).ems_discharge_slot_reset()
                failed |= check("inverter {} left at {}-{}".format(inverter_id, start, end), whole_day)

        # The binding survives the refresh every plan cycle makes, and a rebuild of the object
        inv = build("00:00:00", "00:00:00")
        inv.refresh_config()
        inv = Inverter(my_predbat, 0, quiet=True)
        inv.refresh_config()
        inv.ems_discharge_slot_reset()
        failed |= check("after a refresh and a rebuild", whole_day)

        # Already the whole day, in either time format: nothing is written
        for start, end in (whole_day, ("00:00", "23:59")):
            inv = build(start, end)
            writes = inv.count_register_writes
            inv.ems_discharge_slot_reset()
            failed |= check("already {}-{}".format(start, end), (start, end))
            if inv.count_register_writes != writes:
                print("ERROR: test_ems_discharge_slot_kept_at_whole_day: a slot already at {}-{} should not be written".format(start, end))
                failed = True

        # A slot that cannot be read is left alone until it can
        for unreadable in ("unavailable", "unknown", None):
            build(unreadable, unreadable).ems_discharge_slot_reset()
            failed |= check("unreadable ({})".format(unreadable), (unreadable, unreadable))

        # GE Local gives time entities rather than selects
        times = ("time.ems_discharge_slot_1_start", "time.ems_discharge_slot_1_end")
        build("12:00:00", "16:00:00", entities=times).ems_discharge_slot_reset()
        failed |= check("time entities", whole_day, entities=times)

        # A planned export no longer writes an idle window over it
        inv = build(*whole_day)
        inv.adjust_idle_time(charge_start="00:00:00", charge_end="00:00:00", discharge_start="16:00:00", discharge_end="19:00:00")
        failed |= check("export planned", whole_day)

        # A write that does not land takes up to 100 seconds to give up, so it is not repeated every plan cycle: it is held
        # off for an hour, doubling to a day, for every inverter sharing the EMS
        start_time = my_predbat.now_utc
        inv, other = build("00:00:00", "16:00:00"), build("00:00:00", "16:00:00", inverter_id=1)
        attempts = []
        for each in (inv, other):
            each.write_and_poll_option = lambda name, entity_id, value: attempts.append(entity_id)
        expected_attempts = 0
        due = 0
        for hold in (1, 2, 4, 8, 16, 24, 24):
            for hours, landed in ((due, True), (due + hold - 0.1, False)):
                my_predbat.now_utc = start_time + timedelta(hours=hours)
                expected_attempts += 1 if landed else 0
                inv.ems_discharge_slot_reset()
                other.ems_discharge_slot_reset()
                if attempts != [end_id] * expected_attempts:
                    print("ERROR: test_ems_discharge_slot_kept_at_whole_day: {} hours in there should have been {} attempts got {}".format(hours, expected_attempts, attempts))
                    failed = True
            due += hold

        # The hold is in every debug dump, so it has to read back or the dump that reports the failure cannot be replayed
        stream = io.StringIO()
        dump_debug_yaml({"ems_discharge_slot_hold": my_predbat.ems_discharge_slot_hold}, stream)
        try:
            replayed = yaml.load(stream.getvalue(), Loader=DEBUG_YAML_LOADER)["ems_discharge_slot_hold"]
        except yaml.YAMLError as exc:
            replayed = "unreadable: {}".format(exc)
        if not my_predbat.ems_discharge_slot_hold or replayed != my_predbat.ems_discharge_slot_hold:
            print("ERROR: test_ems_discharge_slot_kept_at_whole_day: the hold should read back from a debug dump as {} got {}".format(my_predbat.ems_discharge_slot_hold, replayed))
            failed = True

        # Once the slot reads as the whole day the hold is dropped, so a later change is put back at once
        my_predbat.now_utc = start_time + timedelta(hours=due - 0.1)
        items[end_id] = "23:59:00"
        inv.ems_discharge_slot_reset()
        items[end_id] = "16:00:00"
        inv = build("00:00:00", "16:00:00")
        inv.ems_discharge_slot_reset()
        failed |= check("changed again after recovering", whole_day)
        my_predbat.now_utc = start_time

        # Only an EMS is treated this way: any other type still gets Predbat's own dummies, and its entities are not touched
        inv = build("12:00:00", "16:00:00", inverter_type="GE")
        inv.ems_discharge_slot_reset()
        failed |= check("not an EMS", ("12:00:00", "16:00:00"))
        if my_predbat.args["idle_start_time"][0] != "sensor.{}_GE_0_idle_start_time".format(my_predbat.prefix):
            print("ERROR: test_ems_discharge_slot_kept_at_whole_day: a GE inverter should have a dummy idle_start_time, got {}".format(my_predbat.args["idle_start_time"][0]))
            failed = True

        # An EMS with no idle entities in apps.yaml (GE Cloud) keeps its dummies, which are no EMS slot to reset
        my_predbat.args["inverter_type"] = ["GEE"]
        my_predbat.args.pop("idle_start_time")
        my_predbat.args.pop("idle_end_time")
        my_predbat.args_from_apps_yaml = {}
        inv = Inverter(my_predbat, 0, quiet=True)
        inv.ems_discharge_slot_reset()
        dummies = tuple("sensor.{}_GEE_0_{}".format(my_predbat.prefix, arg) for arg in ("idle_start_time", "idle_end_time"))
        for arg, dummy in zip(("idle_start_time", "idle_end_time"), dummies):
            if my_predbat.args[arg][0] != dummy or my_predbat.get_state_wrapper(dummy) != "00:00:00":
                print("ERROR: test_ems_discharge_slot_kept_at_whole_day: with nothing in apps.yaml {} should stay the dummy at 00:00:00, got {} at {}".format(arg, my_predbat.args[arg][0], my_predbat.get_state_wrapper(dummy)))
                failed = True
    finally:
        my_predbat.now_utc = saved_now
        my_predbat.ems_discharge_slot_hold = {}
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        if had_raw:
            my_predbat.args_from_apps_yaml = saved_raw
        elif hasattr(my_predbat, "args_from_apps_yaml"):
            del my_predbat.args_from_apps_yaml
        items.clear()
        items.update(saved_items)
    return failed


def test_support_feedin_first_is_opt_in():
    """
    support_feedin_first says the inverter's Freeze Export really is a "Feed-in First" mode (load,
    then export, then battery), so PV past the export limit charges the battery instead of being
    clipped. Only types whose component actually selects such a mode may opt in - the Fox hardware,
    plus the four clouds that switch work mode for the freeze: SolisCloud ("Feed-in priority",
    solis.py), SolaxCloud ("feedin", solax.py), SunsynkCloud and DeyeCloud (Selling First,
    sunsynk.py/deye.py) - and Solis FB00 over Modbus, which selects Feed-in priority on its Energy
    Storage Control Switch (inverter.py adjust_export_immediate). Every other type must default off, because modelling recapture on an
    inverter that merely disables charging invents energy that never reaches the battery.
    """
    failed = False
    expect_feedin_first = {"FoxESS", "FoxCloud", "SolisCloud", "GS_fb00", "SolaxCloud", "SunsynkCloud", "DeyeCloud"}

    for inverter_type in expect_feedin_first:
        if INVERTER_DEF[inverter_type].get("support_feedin_first", False) is not True:
            print("ERROR: {} support_feedin_first should be True, got {}".format(inverter_type, INVERTER_DEF[inverter_type].get("support_feedin_first", False)))
            failed = True

    for inverter_type, definition in INVERTER_DEF.items():
        if inverter_type in expect_feedin_first:
            continue
        if definition.get("support_feedin_first", False):
            print("ERROR: {} declares support_feedin_first - only inverters with a genuine Feed-in First freeze mode may opt in".format(inverter_type))
            failed = True

    # The Inverter object reads it through .get(), so a type that never mentions the key at all must
    # still end up with a usable False rather than a KeyError.
    missing = [inverter_type for inverter_type, definition in INVERTER_DEF.items() if "support_feedin_first" not in definition]
    if not missing:
        print("ERROR: every inverter type declares support_feedin_first - the .get() default in inverter.py is no longer covered")
        failed = True
    return failed


def _rest_client(inv, dummy_rest=None):
    """A REST client bound to this inverter, as GivTCPComponent builds one for itself.

    Inverter no longer owns a GivTCPRest - the component does, and publishes what it reads as
    entities - so the tests that exercise the client's own methods construct one instead of
    reaching through the inverter for it. inv.rest_data, which these tests set directly, is still
    the snapshot the client reads. dummy_rest is optional: the read-only helpers need no transport.
    """
    if dummy_rest is None:
        return GivTCPRest(inv.base, inv)

    async def post_command(url, json):
        """The client's POST coroutine, answered by the dummy."""
        return dummy_rest.dummy_rest_postCommand(url, json)

    async def get_data(url):
        """The client's GET coroutine, answered by the dummy."""
        return dummy_rest.dummy_rest_getData(url)

    async def sleep(seconds):
        """Take the client's waits between retries on the inverter's sleep(), which these tests replace and count."""
        inv.sleep(seconds)

    client = GivTCPRest(inv.base, inv, rest_postCommand=post_command, rest_getData=get_data)
    client.sleep = sleep
    return client


def dummy_sleep(seconds):
    """
    Dummy sleep function
    """
    pass


class DummyRestAPI:
    def __init__(self):
        self.commands = []
        self.rest_data = {}
        self.queued_rest = []

    def queue_rest_data(self, data):
        # print("Queue rest data {}".format(data))
        self.queued_rest.append(copy.deepcopy(data))

    def clear_queue(self):
        self.queued_rest = []

    def dummy_rest_postCommand(self, url, json):
        """
        Dummy rest post command
        """
        # print("Dummy rest post command {} {}".format(url, json))
        self.commands.append([url, json])

    def dummy_rest_getData(self, url):
        if url == "dummy/runAll":
            if self.queued_rest:
                self.rest_data = self.queued_rest.pop(0)
            # print("Dummy rest get data {} returns {}".format(url, self.rest_data))
            return self.rest_data
        elif url == "dummy/readData":
            # print("Dummy rest get data {} returns {}".format(url, self.rest_data))
            return self.rest_data
        else:
            return None

    def get_commands(self):
        commands = self.commands
        self.commands = []
        return commands


def test_disable_charge_window(test_name, ha, inv, dummy_rest, prev_charge_start_time, prev_charge_end_time, prev_enable_charge, minutes_now, has_charge_enable_time=True, has_inverter_time_button_press=False, expect_inverter_time_button_press=False):
    """
    Test the disable charge window function
    """
    failed = False
    print("Test: {} has_charge_enable_time={} has_inverter_time_button_press={} prev_enable_charge={}".format(test_name, has_charge_enable_time, has_inverter_time_button_press, prev_enable_charge))

    inv.rest_data = None
    inv.inv_time_button_press = has_inverter_time_button_press
    inv.inv_has_charge_enable_time = has_charge_enable_time
    # Each case here is an independent scenario, not a successive cycle of one - see the same reset
    # in test_adjust_charge_window(). disable_charge_window() shares the charge_window commit scope,
    # so without this the second scenario to request an identical disable is correctly suppressed as
    # a repeat and never presses.
    inv.last_committed.pop("charge_window", None)
    inv.commit_pending.pop("charge_window", None)
    ha.dummy_items["select.charge_start_time"] = prev_charge_start_time
    ha.dummy_items["select.charge_end_time"] = prev_charge_end_time
    ha.dummy_items["switch.scheduled_charge_enable"] = "on" if prev_enable_charge else "off"
    ha.dummy_items["switch.inverter_button"] = "off"

    inv.disable_charge_window()

    if not has_charge_enable_time and ha.get_state("select.charge_start_time") != "00:00:00":
        print("ERROR: Charge start time should be 00:00:00 got {}".format(ha.get_state("select.charge_start_time")))
        failed = True
    if not has_charge_enable_time and ha.get_state("select.charge_end_time") != "00:00:00":
        print("ERROR: Charge end time should be 00:00:00 got {}".format(ha.get_state("select.charge_end_time")))
        failed = True
    if ha.get_state("switch.scheduled_charge_enable") != "off":
        print("ERROR: Charge enable should be off got {}".format(ha.get_state("switch.scheduled_charge_enable")))
        failed = True
    if ha.get_state("switch.inverter_button") != ("on" if expect_inverter_time_button_press else "off"):
        print("ERROR: Inverter time button press should be {} got {}".format("on" if expect_inverter_time_button_press else "off", ha.get_state("switch.inverter_button")))
        failed = True

    # disable_charge_window now always writes via entity (write_and_poll_switch/write_and_poll_option),
    # regardless of whether REST is configured - there's no REST-specific branch left to exercise
    # separately here (unlike pause_mode/inverter_mode/discharge_target, which remain REST-only).
    return failed


def test_adjust_charge_window(
    test_name,
    ha,
    inv,
    dummy_rest,
    prev_charge_start_time,
    prev_charge_end_time,
    prev_enable_charge,
    charge_start_time,
    charge_end_time,
    minutes_now,
    short=False,
    has_inverter_time_button_press=False,
    expect_inverter_time_button_press=False,
    expect_charge_start_time_minutes=None,
    expect_charge_end_time_minutes=None,
):
    """
    test:
        inv.adjust_charge_window(self, charge_start_time, charge_end_time, minutes_now):
    """
    failed = False
    print("Test: {}".format(test_name))

    inv.rest_data = None
    inv.inv_time_button_press = has_inverter_time_button_press
    # Each case here is an independent scenario, not a successive cycle of one, so clear the
    # commit-once memory the way the inverter's other state is reset - otherwise two cases with
    # identical before/after state (5 and 6 below) look like a repeat cycle and the second is
    # correctly suppressed (#4712).
    inv.last_committed.pop("charge_window", None)
    inv.commit_pending.pop("charge_window", None)
    ha.dummy_items["select.charge_start_time"] = prev_charge_start_time[:5] if short else prev_charge_start_time
    ha.dummy_items["select.charge_end_time"] = prev_charge_end_time[:5] if short else prev_charge_end_time
    ha.dummy_items["switch.scheduled_charge_enable"] = "on" if prev_enable_charge else "off"
    ha.dummy_items["switch.inverter_button"] = "off"
    charge_start_time_tm = datetime.strptime(charge_start_time, "%H:%M:%S")
    charge_end_time_tm = datetime.strptime(charge_end_time, "%H:%M:%S")

    inv.adjust_charge_window(charge_start_time_tm, charge_end_time_tm, minutes_now)

    if short:
        expect_charge_start_time = charge_start_time[:5]
        expect_charge_end_time = charge_end_time[:5]
    else:
        expect_charge_start_time = charge_start_time
        expect_charge_end_time = charge_end_time

    if ha.get_state("select.charge_start_time") != expect_charge_start_time:
        print("ERROR: Charge start time should be {} got {}".format(expect_charge_start_time, ha.get_state("select.charge_start_time")))
        failed = True
    if ha.get_state("select.charge_end_time") != expect_charge_end_time:
        print("ERROR: Charge end time should be {} got {}".format(expect_charge_end_time, ha.get_state("select.charge_end_time")))
        failed = True
    if ha.get_state("switch.scheduled_charge_enable") != "on":
        print("ERROR: Charge enable should be on got {}".format(ha.get_state("switch.scheduled_charge_enable")))
        failed = True
    if ha.get_state("switch.inverter_button") != ("on" if expect_inverter_time_button_press else "off"):
        print("ERROR: Inverter time button press should be {} got {}".format("on" if expect_inverter_time_button_press else "off", ha.get_state("switch.inverter_button")))
        failed = True

    # Verify charge_start_time_minutes and charge_end_time_minutes if expected values provided
    if expect_charge_start_time_minutes is not None:
        if inv.charge_start_time_minutes != expect_charge_start_time_minutes:
            print("ERROR: charge_start_time_minutes should be {} got {}".format(expect_charge_start_time_minutes, inv.charge_start_time_minutes))
            failed = True
    if expect_charge_end_time_minutes is not None:
        if inv.charge_end_time_minutes != expect_charge_end_time_minutes:
            print("ERROR: charge_end_time_minutes should be {} got {}".format(expect_charge_end_time_minutes, inv.charge_end_time_minutes))
            failed = True

    # adjust_charge_window now always writes via entity (write_and_poll_option/write_and_poll_switch),
    # regardless of whether REST is configured - there's no REST-specific branch left to exercise
    # separately here (unlike pause_mode/inverter_mode/discharge_target, which remain REST-only).
    return failed


def test_adjust_reserve(test_name, ha, inv, dummy_rest, prev_reserve, reserve, expect_reserve=None, reserve_min=4, reserve_max=100, reserve_percent=None):
    """
    Test
       inv.adjust_reserve(self, reserve):
    """
    failed = False
    if expect_reserve is None:
        expect_reserve = reserve

    # reserve_percent simulates the current planning floor (may differ from reserve_min for
    # inverters where inv_has_reserve_soc is False, e.g. SolisCloud where the sensor can be "stuck" high)
    if reserve_percent is None:
        reserve_percent = reserve_min
    inv.reserve_percent = reserve_percent
    inv.reserve_min = reserve_min
    inv.reserve_max = reserve_max

    print("Test: {}".format(test_name))

    # Non-REST Mode
    inv.rest_data = None
    ha.dummy_items["number.reserve"] = prev_reserve
    inv.adjust_reserve(reserve)
    if ha.get_state("number.reserve") != expect_reserve:
        print("ERROR: Reserve should be {} got {}".format(expect_reserve, ha.get_state("number.reserve")))
        failed = True

    # adjust_reserve now always writes via entity (write_and_poll_value), regardless of whether
    # REST is configured - there's no REST-specific branch left to exercise separately here
    # (unlike pause_mode/inverter_mode/discharge_target, which remain REST-only).

    return failed


def test_adjust_reserve_device_bounds(test_name, ha, inv, prev_reserve, reserve, device_min, device_max, expect_reserve, reserve_min=4, reserve_max=100):
    """
    Test
       inv.adjust_reserve(self, reserve) clamps its target against a component-published register
       floor/ceiling (e.g. GE Cloud's "between:" validation rule surfaced onto the entity's min/max
       attributes), rather than asking for a value the device will silently clamp-and-confirm to
       something else forever (GH#4826)
    """
    failed = False
    inv.reserve_percent = reserve_min
    inv.reserve_min = reserve_min
    inv.reserve_max = reserve_max

    print("Test: {}".format(test_name))

    inv.rest_data = None
    ha.dummy_items["number.reserve"] = {"state": prev_reserve, "min": device_min, "max": device_max}
    inv.adjust_reserve(reserve)
    if ha.get_state("number.reserve") != expect_reserve:
        print("ERROR: Reserve should be {} got {}".format(expect_reserve, ha.get_state("number.reserve")))
        failed = True

    return failed


def test_battery_rate_max_source(test_name, my_predbat, ha, inverter_type, charge_rate_arg, charge_rate_max, battery_rate_max_arg, expect_rate_raw):
    """
    Test
       Inverter.__init__ picks the battery rate maximum from the right source for GE-family
       inverters.

    The charge_rate entity's max attribute stays authoritative when there is one. Percentage-rated
    models (the 3-phase units) have no absolute charge power register at all, so GECloud leaves
    charge_rate unset - there the correctly-fetched battery_rate_max must be used rather than the
    2600W fallback, which otherwise caps planning and every rate written back (GH#4908).
    """
    failed = False
    print("Test: {}".format(test_name))

    saved = {arg: my_predbat.args.get(arg, None) for arg in ("inverter_type", "charge_rate", "battery_rate_max")}
    try:
        my_predbat.args["inverter_type"] = [inverter_type]
        my_predbat.args["charge_rate"] = charge_rate_arg
        my_predbat.args["battery_rate_max"] = battery_rate_max_arg
        if charge_rate_arg:
            ha.dummy_items["number.charge_rate"] = {"state": 1100, "max": charge_rate_max}
        if battery_rate_max_arg:
            ha.dummy_items["sensor.battery_rate_max"] = 9984

        inv = Inverter(my_predbat, 0)
        if inv.battery_rate_max_raw != expect_rate_raw:
            print("ERROR: battery_rate_max_raw should be {} got {}".format(expect_rate_raw, inv.battery_rate_max_raw))
            failed = True
        # The planned charge/discharge/export rates are all clamped against the raw value, so a
        # wrong source shows up as a capped plan rather than just a cosmetic attribute
        if round(inv.battery_rate_max_charge * MINUTE_WATT) != expect_rate_raw:
            print("ERROR: battery_rate_max_charge should be {}W got {}W".format(expect_rate_raw, round(inv.battery_rate_max_charge * MINUTE_WATT)))
            failed = True
    finally:
        for arg, value in saved.items():
            if value is None:
                my_predbat.args.pop(arg, None)
            else:
                my_predbat.args[arg] = value
        ha.dummy_items["number.charge_rate"] = 1100
        ha.dummy_items.pop("sensor.battery_rate_max", None)

    return failed


def test_inverter_reserve_max_forms(my_predbat):
    """
    Test
       inverter_reserve_max and inverter_battery_rate_min are read both as one value for every inverter and as a
       per-inverter list, without warning, and a manual API override still applies as it did before.

    GH#5369: the validator wants one entry per inverter, but the reader took the whole list and failed
    the int conversion, logging "Return bad int value" every cycle and falling back to 100.
    """
    failed = False
    print("Test: test_inverter_reserve_max_forms")

    saved = {arg: copy.deepcopy(my_predbat.args.get(arg, None)) for arg in ("inverter_type", "inverter_reserve_max", "inverter_battery_rate_min", "num_inverters")}
    try:
        my_predbat.args["num_inverters"] = 2
        my_predbat.args["inverter_type"] = ["GE", "GE"]
        for case, value, expect in (("list", [97, 98], [97, 98]), ("single", 98, [98, 98]), ("unset", None, [100, 100])):
            if value is None:
                my_predbat.args.pop("inverter_reserve_max", None)
            else:
                my_predbat.args["inverter_reserve_max"] = value
            for inverter_id in (0, 1):
                logged = []
                saved_log = my_predbat.log
                my_predbat.log = lambda message, *args, **kwargs: logged.append(message)
                try:
                    inv = Inverter(my_predbat, inverter_id)
                finally:
                    my_predbat.log = saved_log
                if inv.reserve_max != expect[inverter_id]:
                    print("ERROR: test_inverter_reserve_max_forms: {}: inverter {} reserve_max should be {} got {}".format(case, inverter_id, expect[inverter_id], inv.reserve_max))
                    failed = True
                warned = [message for message in logged if "inverter_reserve_max is incorrectly setup" in message]
                if warned:
                    print("ERROR: test_inverter_reserve_max_forms: {}: inverter {} should not warn, got {}".format(case, inverter_id, warned))
                    failed = True
        # inverter_battery_rate_min takes the same two forms, in watts
        for case, value, expect in (("rate_min list", [200, 100], [200, 100]), ("rate_min single", 200, [200, 200]), ("rate_min unset", None, [0, 0])):
            if value is None:
                my_predbat.args.pop("inverter_battery_rate_min", None)
            else:
                my_predbat.args["inverter_battery_rate_min"] = value
            for inverter_id in (0, 1):
                # A single value read per inverter id gave the right number but warned "incorrectly setup" every refresh
                logged = []
                saved_log = my_predbat.log
                my_predbat.log = lambda message, *args, **kwargs: logged.append(message)
                try:
                    inv = Inverter(my_predbat, inverter_id)
                finally:
                    my_predbat.log = saved_log
                rate_min_w = round(inv.battery_rate_min * MINUTE_WATT)
                if rate_min_w != expect[inverter_id]:
                    print("ERROR: test_inverter_reserve_max_forms: {}: inverter {} battery_rate_min should be {}W got {}W".format(case, inverter_id, expect[inverter_id], rate_min_w))
                    failed = True
                warned = [message for message in logged if "inverter_battery_rate_min is incorrectly setup" in message]
                if warned:
                    print("ERROR: test_inverter_reserve_max_forms: {}: inverter {} should not warn, got {}".format(case, inverter_id, warned))
                    failed = True
        # A manual API override with no index applies to every inverter, as docs/manual-api.md says, and one
        # with an index only to that inverter
        my_predbat.args["inverter_reserve_max"] = 98
        my_predbat.args["inverter_battery_rate_min"] = 200
        try:
            my_predbat.api_select("manual_api", "inverter_reserve_max=95")
            my_predbat.api_select("manual_api", "inverter_battery_rate_min(1)=500")
            my_predbat.manual_api = my_predbat.api_select_update("manual_api")
            for inverter_id, expect_reserve, expect_rate in ((0, 95, 200), (1, 95, 500)):
                inv = Inverter(my_predbat, inverter_id)
                rate_min_w = round(inv.battery_rate_min * MINUTE_WATT)
                if inv.reserve_max != expect_reserve or rate_min_w != expect_rate:
                    print("ERROR: test_inverter_reserve_max_forms: API override on inverter {} should give reserve_max {} and rate_min {}W, got {} and {}W".format(inverter_id, expect_reserve, expect_rate, inv.reserve_max, rate_min_w))
                    failed = True
        finally:
            my_predbat.api_select("manual_api", "off")
            my_predbat.manual_api = my_predbat.api_select_update("manual_api")
        # An item that is not single_value_ok still warns when a single value is read by index
        logged = []
        saved_log = my_predbat.log
        my_predbat.log = lambda message, *args, **kwargs: logged.append(message)
        try:
            my_predbat.resolve_arg("inverter_limit", 3600, index=1)
        finally:
            my_predbat.log = saved_log
        if not any("inverter_limit is incorrectly setup" in message for message in logged):
            print("ERROR: test_inverter_reserve_max_forms: a single inverter_limit read by index should still warn, got {}".format(logged))
            failed = True
    finally:
        for arg, value in saved.items():
            if value is None:
                my_predbat.args.pop(arg, None)
            else:
                my_predbat.args[arg] = value

    return failed


def test_solis_cloud_rate_limits(test_name, my_predbat, ha, user_limits, expect_charge, expect_discharge, expect_export):
    """
    Test
       Inverter.__init__ plans each direction at its own limit with the SolisCloud automatic bindings.

    GH#4940: Solis automatic config binds battery_rate_max to the larger of the inverter's max charge
    and discharge power and inverter_limit_charge/_discharge to each one, so the reporter's battery
    (2647W charge, 5559W discharge) is no longer planned discharging at its charge limit. user_limits
    are apps.yaml values, which automatic config leaves in place of the bindings.
    """
    failed = False
    print("Test: {}".format(test_name))

    entities = {"sensor.solis_battery_rate_max": 5559, "number.solis_max_charge_power": 2647, "number.solis_max_discharge_power": 5559}
    bindings = {"battery_rate_max": "sensor.solis_battery_rate_max", "inverter_limit_charge": "number.solis_max_charge_power", "inverter_limit_discharge": "number.solis_max_discharge_power"}
    saved_args = ("inverter_type", "charge_rate", "battery_rate_max", "inverter_limit_charge", "inverter_limit_discharge", "inverter_limit_export", "inverter_limit_override")
    saved = {arg: my_predbat.args.get(arg, None) for arg in saved_args}
    try:
        for arg in saved_args:
            my_predbat.args.pop(arg, None)
        my_predbat.args["inverter_type"] = ["SolisCloud"]
        my_predbat.args.update(bindings)
        my_predbat.args.update(user_limits)
        ha.dummy_items.update(entities)

        inv = Inverter(my_predbat, 0)
        for label, value, expect in (("charge", inv.battery_rate_max_charge, expect_charge), ("discharge", inv.battery_rate_max_discharge, expect_discharge), ("export", inv.battery_rate_max_export, expect_export)):
            if round(value * MINUTE_WATT) != expect:
                print("ERROR: battery_rate_max_{} should be {}W got {}W".format(label, expect, round(value * MINUTE_WATT)))
                failed = True
    finally:
        for arg, value in saved.items():
            if value is None:
                my_predbat.args.pop(arg, None)
            else:
                my_predbat.args[arg] = value
        for entity_id in entities:
            ha.dummy_items.pop(entity_id, None)

    return failed


def test_reserve_model_device_bounds(test_name, my_predbat, ha, set_reserve_min, device_min, device_max, expect_reserve_percent, set_reserve_enable=True):
    """
    Test
       Inverter.__init__ models the reserve floor the component publishes for the register, not just
       set_reserve_min.

    adjust_reserve() already clamps the write to these bounds (GH#4826), so a plan built to a lower
    floor expects to use capacity the battery never releases (GH#4953).
    """
    failed = False
    print("Test: {}".format(test_name))

    saved_reserve_min = my_predbat.get_arg("set_reserve_min")
    saved_reserve_enable = my_predbat.set_reserve_enable
    saved_reserve_item = ha.dummy_items["number.reserve"]
    try:
        my_predbat.expose_config("set_reserve_min", set_reserve_min)
        my_predbat.set_reserve_enable = set_reserve_enable
        ha.dummy_items["number.reserve"] = {"state": 4.0, "min": device_min, "max": device_max}

        inv = Inverter(my_predbat, 0)
        if inv.reserve_percent != expect_reserve_percent:
            print("ERROR: reserve_percent should be {} got {}".format(expect_reserve_percent, inv.reserve_percent))
            failed = True
        # reserve is what the plan actually treats as the bottom of the battery
        expect_reserve_kwh = round(inv.soc_max * expect_reserve_percent / 100.0, 3)
        if inv.reserve != expect_reserve_kwh:
            print("ERROR: reserve should be {}kWh got {}kWh".format(expect_reserve_kwh, inv.reserve))
            failed = True
    finally:
        my_predbat.expose_config("set_reserve_min", saved_reserve_min)
        my_predbat.set_reserve_enable = saved_reserve_enable
        ha.dummy_items["number.reserve"] = saved_reserve_item

    return failed


def test_reserve_literal_value(test_name, my_predbat, ha, inverter_type, reserve_arg, expect_reserve_percent, expect_reserve_percent_current, set_reserve_enable=True):
    """
    Test
       Inverter.__init__ accepts a hard-wired reserve percentage, not only an entity id.

    templates/huawei.yaml and templates/sofar.yaml both ship a literal reserve, since those
    inverters expose no reserve register to bind to. Reading the register bounds off that literal as
    though it were an entity raised TypeError inside __init__ and failed inverter creation outright,
    so no plan could be computed at all (GH#5003).
    """
    failed = False
    print("Test: {}".format(test_name))

    # Inverter.__init__ replaces args with dummy entities for whatever the type has no register for,
    # so the whole dict is snapshotted rather than the reserve entries alone - the shared fixture is
    # reused by every later test in this module
    saved_args = copy.deepcopy(my_predbat.args)
    saved_reserve_enable = my_predbat.set_reserve_enable
    saved_reserve_item = ha.dummy_items["number.reserve"]
    try:
        my_predbat.args["inverter_type"] = [inverter_type]
        my_predbat.args["reserve"] = reserve_arg
        my_predbat.set_reserve_enable = set_reserve_enable
        # Pin the entity too, so the entity case is not left reading whatever an earlier test wrote
        ha.dummy_items["number.reserve"] = {"state": 4.0, "min": None, "max": None}

        inv = Inverter(my_predbat, 0)
        if inv.reserve_percent != expect_reserve_percent:
            print("ERROR: reserve_percent should be {} got {}".format(expect_reserve_percent, inv.reserve_percent))
            failed = True
        # The configured literal is what the inverter is taken to currently be set to
        if inv.reserve_percent_current != expect_reserve_percent_current:
            print("ERROR: reserve_percent_current should be {} got {}".format(expect_reserve_percent_current, inv.reserve_percent_current))
            failed = True
        # reserve is what the plan treats as the bottom of the battery
        expect_reserve_kwh = round(inv.soc_max * expect_reserve_percent / 100.0, 3)
        if inv.reserve != expect_reserve_kwh:
            print("ERROR: reserve should be {}kWh got {}kWh".format(expect_reserve_kwh, inv.reserve))
            failed = True
        # A literal carries no min/max attributes, so there are no device bounds to honour. Types
        # with no reserve register have had the arg replaced by a dummy entity during __init__, so
        # only assert this where the literal survived.
        if not is_entity_id(my_predbat.args["reserve"][0]) and inv.reserve_device_bounds() != (None, None):
            print("ERROR: reserve_device_bounds should be (None, None) for a literal, got {}".format(inv.reserve_device_bounds()))
            failed = True
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        my_predbat.set_reserve_enable = saved_reserve_enable
        ha.dummy_items["number.reserve"] = saved_reserve_item

    return failed


def test_reserve_dummy_percent(test_name, my_predbat, ha, stale_state=None):
    """
    Test
       Inverter.__init__ seeds the dummy reserve entity of a type with no reserve register in percent.

    It was seeded with the kWh reserve while labelled %, and the next refresh read that back as
    reserve_percent_current - the value balance_inverters() checks a peer's SoC against (#5850).
    battery_min_soc is set low because its floor on that read otherwise hides the kWh number, and
    stale_state pre-loads an existing kWh-seeded dummy, which create_entity() alone never overwrites;
    reserve_percent_current must be the corrected value in the same pass that corrects it.
    """
    failed = False
    print("Test: {}".format(test_name))

    saved_args = copy.deepcopy(my_predbat.args)
    saved_reserve_min = my_predbat.get_arg("set_reserve_min")
    saved_items = dict(ha.dummy_items)
    entity_id = "sensor.{}_HU_0_reserve".format(my_predbat.prefix)
    try:
        my_predbat.args["inverter_type"] = ["HU"]
        my_predbat.args["battery_min_soc"] = 3
        my_predbat.expose_config("set_reserve_min", 50)
        ha.dummy_items.pop(entity_id, None)
        if stale_state is not None:
            ha.dummy_items[entity_id] = {"state": stale_state, "unit_of_measurement": "%"}

        inv = Inverter(my_predbat, 0)
        # The pass that corrects a stale dummy reports the corrected value too, not the stale one a cycle late.
        # A fresh dummy is never rewritten, so its construction pass still reports the arg it replaced (GH#5003)
        if stale_state is not None and inv.reserve_percent_current != 50:
            print("ERROR: reserve_percent_current should be 50 on construction got {}".format(inv.reserve_percent_current))
            failed = True
        inv.refresh_config()
        if inv.reserve_percent != 50:
            print("ERROR: reserve_percent should be 50 got {}".format(inv.reserve_percent))
            failed = True
        if my_predbat.args["reserve"][0] != entity_id:
            print("ERROR: reserve should be the dummy {} got {}".format(entity_id, my_predbat.args["reserve"][0]))
            failed = True
        state = ha.get_state(entity_id)
        unit = ha.get_state(entity_id, attribute="unit_of_measurement")
        if state != 50 or unit != "%":
            print("ERROR: dummy reserve should be 50 % got {} {} (reserve is {}kWh)".format(state, unit, inv.reserve))
            failed = True
        if inv.reserve_percent_current != 50:
            print("ERROR: reserve_percent_current should be 50 got {}".format(inv.reserve_percent_current))
            failed = True
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        my_predbat.expose_config("set_reserve_min", saved_reserve_min)
        ha.dummy_items.clear()
        ha.dummy_items.update(saved_items)

    return failed


def test_reserve_min_published_floor(test_name, my_predbat, ha):
    """
    Test
       refresh_config() publishes the reserve floor as set_reserve_min's min, following it up and back down.

    The entity used to carry the config item's static min of 0, so a UI driven by its attributes
    accepted a value under battery_min_soc that the raise in refresh_config() reverted a cycle later
    (GH#5995). The min must follow the floor down again without moving the value, fall back to the
    declared 0 with no floor bound, and fold in the reserve register's own minimum.
    """
    failed = False
    print("Test: {}".format(test_name))

    snapshot = _snapshot_fixture(my_predbat)
    item = my_predbat.config_index["set_reserve_min"]
    saved_value = item.get("value", None)
    saved_min = item["min"]
    entity = item["entity"]

    def check(stage, expect_min, expect_value):
        """Check the published min and value, and the item min the web slider reads"""
        published_min = ha.get_state(entity, attribute="min")
        published_value = ha.get_state(entity)
        if published_min != expect_min or item["min"] != expect_min or published_value != expect_value:
            print("ERROR: {}: {}: expected min {} value {}, published min {} value {}, item min {}".format(test_name, stage, expect_min, expect_value, published_min, published_value, item["min"]))
            return True
        return False

    try:
        my_predbat.args["inverter_type"] = ["GE"]
        my_predbat.args["reserve"] = ["number.reserve"]
        ha.dummy_items["number.reserve"] = 4.0
        my_predbat.args["battery_min_soc"] = 15
        my_predbat.expose_config("set_reserve_min", 12)

        inv = Inverter(my_predbat, 0)
        inv.refresh_config()
        failed |= check("floor raised", 15, 15)

        # The plant's cut-off is lowered: the min follows, the value stays where it was
        my_predbat.args["battery_min_soc"] = 10
        inv.refresh_config()
        failed |= check("floor lowered", 10, 15)

        # No floor bound at all: back to the declared min
        del my_predbat.args["battery_min_soc"]
        inv.refresh_config()
        failed |= check("no floor", 0, 15)

        # The reserve register's own minimum is a floor too
        ha.dummy_items["number.reserve"] = {"state": 20.0, "min": 20, "max": 100}
        inv.refresh_config()
        failed |= check("register floor", 20, 15)
    finally:
        _restore_fixture(my_predbat, snapshot)
        item["min"] = saved_min
        item.pop("declared_min", None)
        my_predbat.expose_config("set_reserve_min", saved_value, force_ha=True)

    return failed


def test_battery_min_soc_is_reserve_entity(test_name, my_predbat, ha):
    """
    Test
       refresh_config() ignores a battery_min_soc that names the inverter's own reserve entity.

    That entity reads back whatever Predbat last wrote to the reserve, and a hold writes the current
    SoC there, so the one-way raise of set_reserve_min ratcheted the floor up with every hold - 8% to
    97% over one overnight charge (GH#4013). The value and the published min must stay put, with a
    warning, while a separate battery_min_soc entity still raises the floor as before.
    """
    failed = False
    print("Test: {}".format(test_name))

    snapshot = _snapshot_fixture(my_predbat)
    item = my_predbat.config_index["set_reserve_min"]
    saved_value = item.get("value", None)
    saved_min = item["min"]
    entity = item["entity"]
    log_messages = []
    orig_log = my_predbat.log
    orig_status = my_predbat.current_status
    orig_had_errors = my_predbat.had_errors

    try:
        my_predbat.log = lambda msg, *args, **kwargs: log_messages.append(str(msg))
        my_predbat.args["inverter_type"] = ["GE"]
        my_predbat.args["reserve"] = ["number.reserve"]
        my_predbat.args["battery_min_soc"] = ["number.reserve"]
        # Home Assistant states are strings
        ha.dummy_items["number.reserve"] = "97"
        my_predbat.expose_config("set_reserve_min", 8)

        # Construction runs refresh_config() once, so this is the second cycle: one warning, then Info
        inv = Inverter(my_predbat, 0)
        inv.refresh_config()
        value = ha.get_state(entity)
        warned = [msg for msg in log_messages if msg.startswith("Warn: Inverter 0 battery_min_soc") and "number.reserve" in msg]
        if not my_predbat.had_errors:
            print("ERROR: {}: expected the warning on the status sensor too (had_errors)".format(test_name))
            failed = True
        noted = [msg for msg in log_messages if msg.startswith("Info:") and "battery_min_soc" in msg and "number.reserve" in msg]
        # With no floor the published min falls back to the item's declared min, not the reserve's 97
        declared_min = item.get("declared_min", saved_min)
        if value != 8 or inv.reserve_min != 8 or item["min"] != declared_min:
            print("ERROR: {}: same entity: expected set_reserve_min 8 and min {}, got value {} reserve_min {} min {}".format(test_name, declared_min, value, inv.reserve_min, item["min"]))
            failed = True
        if len(warned) != 1 or len(noted) != 1:
            print("ERROR: {}: expected one warning then one Info naming the shared entity, got {} and {}".format(test_name, warned, noted))
            failed = True

        # Another inverter's reserve reads back that inverter's holds just the same
        my_predbat.args["num_inverters"] = 2
        my_predbat.args["reserve"] = ["number.reserve_other", "number.Reserve"]
        inv.refresh_config()
        if inv.reserve_min != 8:
            print("ERROR: {}: other inverter's reserve: expected set_reserve_min 8, got {}".format(test_name, inv.reserve_min))
            failed = True

        # Fixed numbers are not entities, so equal literals (huawei.yaml ships 12 for both) are a real floor
        my_predbat.args["reserve"] = [12]
        my_predbat.args["battery_min_soc"] = [12]
        del log_messages[:]
        inv.refresh_config()
        if inv.reserve_min != 12 or any("is a reserve entity" in msg for msg in log_messages):
            print("ERROR: {}: equal literals: expected set_reserve_min raised to 12 with no warning, got {}".format(test_name, inv.reserve_min))
            failed = True
        my_predbat.args["reserve"] = ["number.reserve"]
        my_predbat.expose_config("set_reserve_min", 8)

        # A reserve entry past num_inverters is never written, so it is a real floor: the older Growatt
        # Solar Assistant templates list a second reserve entity for one inverter and point battery_min_soc at it
        my_predbat.args["num_inverters"] = 1
        my_predbat.args["reserve"] = ["number.load_first_stop", "number.grid_first_stop"]
        my_predbat.args["battery_min_soc"] = ["number.grid_first_stop"]
        ha.dummy_items["number.grid_first_stop"] = "10"
        del log_messages[:]
        inv.refresh_config()
        if inv.reserve_min != 10 or any("is a reserve entity" in msg for msg in log_messages):
            print("ERROR: {}: unused reserve entry: expected set_reserve_min raised to 10 with no warning, got {}".format(test_name, inv.reserve_min))
            failed = True
        my_predbat.args["reserve"] = ["number.reserve"]
        my_predbat.expose_config("set_reserve_min", 8)

        # A battery_min_soc entity of its own is still a floor that raises set_reserve_min
        # An unavailable one falls back to the default as before, rather than raising
        my_predbat.args["battery_min_soc"] = ["number.min_soc"]
        ha.dummy_items["number.min_soc"] = "unavailable"
        inv.refresh_config()
        value = ha.get_state(entity)
        if value != 8 or inv.reserve_min != 8:
            print("ERROR: {}: unavailable entity: expected set_reserve_min 8, got value {} reserve_min {}".format(test_name, value, inv.reserve_min))
            failed = True

        ha.dummy_items["number.min_soc"] = "15"
        inv.refresh_config()
        value = ha.get_state(entity)
        if value != 15 or inv.reserve_min != 15:
            print("ERROR: {}: separate entity: expected set_reserve_min raised to 15, got value {} reserve_min {}".format(test_name, value, inv.reserve_min))
            failed = True
    finally:
        my_predbat.log = orig_log
        my_predbat.current_status = orig_status
        my_predbat.had_errors = orig_had_errors
        ha.dummy_items.pop("number.min_soc", None)
        _restore_fixture(my_predbat, snapshot)
        item["min"] = saved_min
        item.pop("declared_min", None)
        my_predbat.expose_config("set_reserve_min", saved_value, force_ha=True)

    return failed


def test_write_and_poll_non_entity(test_name, my_predbat, inv):
    """
    Test
       write_and_poll_switch/value/option refuse a control that is not an entity id, with a warning.

    apps.yaml settings may hold a fixed value rather than an entity id - the huawei and sofar
    templates ship one for reserve - and every write path split it as though it were an entity id,
    raising out of the middle of plan execution. A fixed value means Predbat cannot set that
    control, which is a warning about a control it does not own, not a crash (GH#5003).
    """
    failed = False
    print("**** Running Test: {} ****".format(test_name))

    log_messages = []
    orig_log = my_predbat.log
    orig_status = my_predbat.current_status
    orig_had_errors = my_predbat.had_errors
    writes = (
        ("write_and_poll_switch", lambda entity_id: inv.write_and_poll_switch("reserve", entity_id, True)),
        ("write_and_poll_value", lambda entity_id: inv.write_and_poll_value("reserve", entity_id, 12)),
        ("write_and_poll_option", lambda entity_id: inv.write_and_poll_option("reserve", entity_id, "Eco")),
    )
    try:
        my_predbat.log = lambda msg, *args, **kwargs: log_messages.append(str(msg))
        # A literal percentage, a float, a bool, and the missing/empty cases that already warned
        for entity_id in (12, 12.5, True, None, ""):
            for caller, write in writes:
                del log_messages[:]
                try:
                    result = write(entity_id)
                except Exception as error:
                    print("ERROR: {} raised {} for non-entity {}".format(caller, error, repr(entity_id)))
                    failed = True
                    continue
                if result is not False:
                    print("ERROR: {} should refuse non-entity {}, returned {}".format(caller, repr(entity_id), result))
                    failed = True
                if not any(("Warn" in message) and (caller in message) for message in log_messages):
                    print("ERROR: {} did not warn for non-entity {}, logged {}".format(caller, repr(entity_id), log_messages))
                    failed = True
    finally:
        my_predbat.log = orig_log
        my_predbat.current_status = orig_status
        my_predbat.had_errors = orig_had_errors

    return failed


def test_state_wrapper_non_entity(test_name, my_predbat):
    """
    Test
       get_state_wrapper/set_state_wrapper warn on a fixed value instead of indexing into it.

    This is the read half of the same problem: reserve_device_bounds() fetches reserve with
    indirect=False and looks up its min/max attributes, so a template's hard-wired percentage
    reached "$" in 12 and raised TypeError out of Inverter.__init__, leaving Predbat unable to
    create the inverter or compute any plan at all (GH#5003).
    """
    failed = False
    print("**** Running Test: {} ****".format(test_name))

    log_messages = []
    orig_log = my_predbat.log
    try:
        my_predbat.log = lambda msg, *args, **kwargs: log_messages.append(str(msg))
        for entity_id in (12, 12.5, True):
            del log_messages[:]
            try:
                state = my_predbat.get_state_wrapper(entity_id, default=99)
            except Exception as error:
                print("ERROR: get_state_wrapper raised {} for non-entity {}".format(error, repr(entity_id)))
                failed = True
                continue
            if state != 99:
                print("ERROR: get_state_wrapper should return the default for non-entity {}, got {}".format(repr(entity_id), state))
                failed = True
            if not any(("Warn" in message) and ("get_state_wrapper" in message) for message in log_messages):
                print("ERROR: get_state_wrapper did not warn for non-entity {}, logged {}".format(repr(entity_id), log_messages))
                failed = True

            del log_messages[:]
            try:
                written = my_predbat.set_state_wrapper(entity_id, 12)
            except Exception as error:
                print("ERROR: set_state_wrapper raised {} for non-entity {}".format(error, repr(entity_id)))
                failed = True
                continue
            if written is not False:
                print("ERROR: set_state_wrapper should refuse non-entity {}, returned {}".format(repr(entity_id), written))
                failed = True
            if not any(("Warn" in message) and ("set_state_wrapper" in message) for message in log_messages):
                print("ERROR: set_state_wrapper did not warn for non-entity {}, logged {}".format(repr(entity_id), log_messages))
                failed = True

        # An entity id is still read as one, and no entity id at all is still the "every state" call
        del log_messages[:]
        my_predbat.set_state_wrapper("number.non_entity_probe", 7)
        if my_predbat.get_state_wrapper("number.non_entity_probe", default=99) != 7:
            print("ERROR: an entity id should still be read and written, got {}".format(my_predbat.get_state_wrapper("number.non_entity_probe", default=99)))
            failed = True
        if my_predbat.get_state_wrapper() is None:
            print("ERROR: get_state_wrapper() with no entity should still return every state")
            failed = True
        if any("Warn" in message for message in log_messages):
            print("ERROR: unexpected warning for a real entity id, logged {}".format(log_messages))
            failed = True
    finally:
        my_predbat.log = orig_log

    return failed


def test_adjust_force_export(test_name, ha, inv, dummy_rest, prev_start, prev_end, prev_force_export, prev_discharge_target, new_start, new_end, new_force_export, has_inv_time_button_press=False, expect_inv_time_button_press=False):
    """
    Test
       inv.adjust_reserve(self, reserve):
    """
    failed = False

    print("Test: {} - non-REST".format(test_name))

    if new_start is None:
        new_start = prev_start
    if new_end is None:
        new_end = prev_end

    prev_mode = "Timed Export" if prev_force_export else "Eco"
    new_mode = "Timed Export" if new_force_export else "Eco"
    prev_force_export = "on" if prev_force_export else "off"
    export_schedule_discharge = "on" if new_force_export else "off"

    # Non-REST Mode
    inv.rest_data = None
    inv.reserve_precent = 4
    inv.inv_has_charge_enable_time = False
    inv.ge_inverter_mode = True
    inv.rest_v3 = True
    inv.inv_time_button_press = has_inv_time_button_press

    if inv.ge_inverter_mode and not new_force_export:
        expect_start = prev_start
        expect_end = prev_end
    else:
        expect_start = new_start
        expect_end = new_end

    new_discharge_target = inv.reserve_precent if new_force_export else prev_discharge_target

    ha.dummy_items["select.discharge_start_time"] = prev_start
    ha.dummy_items["select.discharge_end_time"] = prev_end
    ha.dummy_items["sensor.predbat_GE_0_scheduled_discharge_enable"] = prev_force_export
    ha.dummy_items["number.discharge_target_soc"] = prev_discharge_target
    ha.dummy_items["select.inverter_mode"] = prev_mode
    ha.dummy_items["switch.inverter_button"] = "off"

    new_start_timestamp = datetime.strptime(new_start, "%H:%M:%S")
    new_end_timestamp = datetime.strptime(new_end, "%H:%M:%S")
    inv.adjust_force_export(new_force_export, new_start_timestamp, new_end_timestamp)

    if ha.get_state("sensor.predbat_GE_0_scheduled_discharge_enable") != export_schedule_discharge:
        print("ERROR: scheduled discharge enable should be {} got {}".format(export_schedule_discharge, ha.get_state("sensor.predbat_GE_0_scheduled_discharge_enable")))
        failed = True
    if ha.get_state("select.discharge_start_time") != expect_start:
        print("ERROR: Discharge start time should be {} got {}".format(new_start, ha.get_state("select.discharge_start_time")))
        failed = True
    if ha.get_state("select.discharge_end_time") != expect_end:
        print("ERROR: Discharge end time should be {} got {}".format(new_end, ha.get_state("select.discharge_end_time")))
        failed = True
    if ha.get_state("number.discharge_target_soc") != new_discharge_target:
        print("ERROR: Discharge target soc should be {} got {}".format(new_discharge_target, ha.get_state("number.discharge_target_soc")))
        failed = True
    if ha.get_state("select.inverter_mode") != new_mode:
        print("ERROR: Inverter mode should be {} got {}".format(new_mode, ha.get_state("select.inverter_mode")))
        failed = True
    if ha.get_state("switch.inverter_button") != ("on" if expect_inv_time_button_press else "off"):
        print("ERROR: Inverter button press should be {} got {}".format("on" if expect_inv_time_button_press else "off", ha.get_state("switch.inverter_button")))
        failed = True

    print("Test: {} - REST".format(test_name))
    # REST Mode
    inv.rest_api = "dummy"
    inv.reserve_precent = 4
    inv.inv_has_charge_enable_time = False

    inv.rest_data = {}
    inv.rest_data["Control"] = {}
    inv.rest_data["Control"]["Enable_Discharge_Schedule"] = prev_force_export
    inv.rest_data["Control"]["Mode"] = prev_mode
    inv.rest_data["Timeslots"] = {}
    inv.rest_data["Timeslots"]["Discharge_start_time_slot_1"] = prev_start
    inv.rest_data["Timeslots"]["Discharge_end_time_slot_1"] = prev_end
    inv.rest_data["raw"] = {}
    inv.rest_data["raw"]["invertor"] = {}
    inv.rest_data["raw"]["invertor"]["discharge_target_soc_1"] = prev_discharge_target

    dummy_rest.clear_queue()
    dummy1 = copy.deepcopy(inv.rest_data)

    dummy1["raw"]["invertor"]["discharge_target_soc_1"] = inv.reserve_precent if new_force_export else prev_discharge_target

    # Discharge start/end time, the inverter mode and the discharge target are all written via
    # entities now, not REST, so this phase issues no REST commands at all. Reset the two entities
    # first so it asserts its own writes rather than inheriting what the non-REST phase left.
    ha.set_state("select.inverter_mode", prev_mode)
    ha.set_state("number.discharge_target_soc", prev_discharge_target)

    dummy1["Timeslots"]["Discharge_start_time_slot_1"] = new_start
    dummy1["Timeslots"]["Discharge_end_time_slot_1"] = new_end

    dummy1["Control"]["Mode"] = new_mode
    dummy1["Control"]["Enable_Discharge_Schedule"] = export_schedule_discharge
    # No queue_rest_data for the mode change: it is an entity write now, so nothing consumes a
    # queued REST read-back and an entry left here would leak into the next test's runAll

    dummy_rest.rest_data = copy.deepcopy(dummy1)

    new_start_timestamp = datetime.strptime(new_start, "%H:%M:%S")
    new_end_timestamp = datetime.strptime(new_end, "%H:%M:%S")

    print("Inv prev mode {} new mode {}".format(prev_mode, new_mode))
    print(dummy_rest.rest_data)
    print(inv.rest_data)
    inv.adjust_force_export(new_force_export, new_start_timestamp, new_end_timestamp)

    rest_command = dummy_rest.get_commands()
    if json.dumps([]) != json.dumps(rest_command):
        print("ERROR: Rest command should be [] got {}".format(rest_command))
        failed = True

    # The mode and discharge target writes now land on entities even for a REST inverter
    if ha.get_state("select.inverter_mode") != new_mode:
        print("ERROR: REST inverter mode should be written via the entity as {} got {}".format(new_mode, ha.get_state("select.inverter_mode")))
        failed = True
    if ha.get_state("number.discharge_target_soc") != new_discharge_target:
        print("ERROR: REST discharge target should be written via the entity as {} got {}".format(new_discharge_target, ha.get_state("number.discharge_target_soc")))
        failed = True

    return failed


def test_adjust_charge_rate(test_name, ha, inv, dummy_rest, prev_rate, rate, expect_rate=None, discharge=False):
    """
    Test the adjust_inverter_mode function
    """
    failed = False
    if expect_rate is None:
        expect_rate = rate

    print("Test: {} prev_rate {} rate {} expect_rate {}".format(test_name, prev_rate, rate, expect_rate))

    # Non-REST Mode
    inv.rest_data = None
    inv.rest_api = None
    entity = "number.discharge_rate" if discharge else "number.charge_rate"
    entity_percent = "number.discharge_rate_percent" if discharge else "number.charge_rate_percent"
    expect_percent = int(expect_rate * 100 / inv.battery_rate_max_raw)
    ha.dummy_items[entity] = prev_rate
    ha.dummy_items[entity_percent] = int(prev_rate * 100 / inv.battery_rate_max_raw)
    if discharge:
        inv.adjust_discharge_rate(rate)
    else:
        inv.adjust_charge_rate(rate)
    if ha.get_state(entity) != expect_rate:
        print("ERROR: Inverter rate should be {} got {}".format(expect_rate, ha.get_state(entity)))
        failed = True
    if ha.get_state(entity_percent) != expect_percent:
        print("ERROR: Inverter rate percent should be {} got {} - rate {} max_rate_raw {}".format(expect_percent, ha.get_state(entity_percent), rate, inv.battery_rate_max_raw))
        failed = True

    # adjust_charge_rate/adjust_discharge_rate now always write via entity (write_and_poll_value),
    # regardless of whether REST is configured - there's no REST-specific branch left to exercise
    # separately here (unlike pause_mode/inverter_mode/discharge_target, which remain REST-only).

    return failed


def test_rate_write_quantised(test_name, ha, inv, prev_rate, rate, expect_writes, expect_rate, discharge=False, rate_max=None):
    """
    A rate the inverter stores coarsely must verify from its quantised read-back, not be re-written (#5324).

    The inverter is modelled as GivEnergy holds the rate - a whole percent of nominal battery capacity,
    rounded down. rate_max is the rate ceiling, defaulting to the request as an inverter_limit_charge override caps it.
    """
    failed = False
    print("Test: {} prev_rate {} rate {} expect_writes {} expect_rate {}".format(test_name, prev_rate, rate, expect_writes, expect_rate))
    inv.rest_data = None
    inv.rest_api = None
    entity = "number.discharge_rate" if discharge else "number.charge_rate"
    max_attr = "battery_rate_max_discharge" if discharge else "battery_rate_max_charge"
    percent_arg = "discharge_rate_percent" if discharge else "charge_rate_percent"
    saved = (inv.inv_rate_step_percent_of_capacity, inv.nominal_capacity, getattr(inv, max_attr))
    # GivTCP configures the rate in watts only - with a percent entity too, the current rate is read from that instead
    saved_percent = inv.base.args.pop(percent_arg, None)
    capacity_wh = 13410
    writes = []
    call_service = ha.call_service

    def quantising_call_service(service, **kwargs):
        """Store a rate write as the inverter would hold it."""
        if service == "number/set_value" and kwargs.get("entity_id") == entity:
            writes.append(kwargs.get("value"))
            kwargs["value"] = int(int(float(kwargs["value"]) * 100 / capacity_wh) * capacity_wh / 100)
        return call_service(service, **kwargs)

    try:
        inv.inv_rate_step_percent_of_capacity = 1
        inv.nominal_capacity = capacity_wh / 1000
        setattr(inv, max_attr, (rate if rate_max is None else rate_max) / MINUTE_WATT)
        ha.call_service = quantising_call_service
        ha.dummy_items[entity] = prev_rate
        if discharge:
            inv.adjust_discharge_rate(rate)
        else:
            inv.adjust_charge_rate(rate)
    finally:
        ha.call_service = call_service
        if saved_percent is not None:
            inv.base.args[percent_arg] = saved_percent
        inv.inv_rate_step_percent_of_capacity, inv.nominal_capacity, _ = saved
        setattr(inv, max_attr, saved[2])

    if len(writes) != expect_writes:
        print("ERROR: {} expected {} write(s) got {}: {}".format(test_name, expect_writes, len(writes), writes))
        failed = True
    if float(ha.get_state(entity)) != expect_rate:
        print("ERROR: {} expected rate {} got {}".format(test_name, expect_rate, ha.get_state(entity)))
        failed = True
    return failed


def test_create_missing_arg_does_not_fill_sibling_entries(test_name, my_predbat):
    """
    create_missing_arg() pads every OTHER inverter's slot with None, not the default (#5359 follow-up).

    When the key is entirely missing from args, create_missing_arg() used to fill all four slots
    with the same default value, and only the caller's own index was then overwritten with its
    dummy entity. On a mixed fleet where inverter 0 triggers this (e.g. inv_output_charge_control
    != "power") before inverter 1 is even constructed, inverter 1's slot ended up holding a bare
    number rather than None - which the per-entry "is this inverter's entry set" check added for
    #5359 then misreads as a configured entity, since a truthy value is indistinguishable from one.

    The padding applies to every arg create_missing_arg() builds, not just the rates, so every arg
    that constructing inverter 0 turned into a list is checked.
    """
    failed = False
    print(f"**** Running Test: {test_name} ****")

    saved_args = copy.deepcopy(my_predbat.args)
    try:
        my_predbat.args["num_inverters"] = 2
        # GS (Solis) drives charge rate via current rather than power and has no target SoC, so
        # constructing inverter 0 takes several create_missing_arg() branches, charge_rate among them
        my_predbat.args["inverter_type"] = ["GS", "GS"]
        my_predbat.args.pop("charge_rate", None)
        my_predbat.args.pop("charge_rate_percent", None)
        before = {key: value for key, value in my_predbat.args.items() if isinstance(value, list)}

        inv0 = Inverter(my_predbat, 0, quiet=True)
        if inv0.inv_output_charge_control == "power":
            print("ERROR: {} test assumes a non-power charge control to exercise create_missing_arg('charge_rate', ...)".format(test_name))
            return 1

        created = sorted(key for key, value in my_predbat.args.items() if isinstance(value, list) and key not in before)
        if "charge_rate" not in created:
            print("ERROR: {} expected charge_rate to be created as a per-inverter list, created {}".format(test_name, created))
            failed = True
        for key in created:
            siblings = my_predbat.args[key][1:]
            if any(slot is not None for slot in siblings):
                print("ERROR: {} expected {}'s sibling slots to stay None until those inverters are constructed, got {}".format(test_name, key, siblings))
                failed = True

        # The consequence: a percent-only inverter 1 beside it must see its own charge_rate entry as unbound,
        # not take inverter 0's leftover default number for a watts entity and write to it
        my_predbat.args["inverter_type"] = ["GS", "GEC"]
        my_predbat.args["charge_rate_percent"] = [None, "number.rate_percent"]
        inv1 = Inverter(my_predbat, 1, quiet=True)
        if inv1.rate_controls("charge_rate") != (False, True):
            print("ERROR: {} expected inverter 1 to use only its percent control, got {}".format(test_name, inv1.rate_controls("charge_rate")))
            failed = True
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)

    return 1 if failed else 0


def test_create_missing_arg_keeps_inverter_0_single_value(test_name, my_predbat):
    """
    A single (non-list) apps.yaml value is inverter 0's, and must survive another inverter creating its dummy.

    On a mixed fleet where inverter 0 has the control and inverter 1 does not, inverter 1's
    create_missing_arg() turned the single value into a fresh list and threw it away, so inverter 0
    lost its own entity: it read the literal default (100%) instead of its real target SoC, and every
    write to it failed with "not an entity id" (or, padded with None, "No entity_id").
    """
    failed = False
    print(f"**** Running Test: {test_name} ****")

    saved_args = copy.deepcopy(my_predbat.args)
    saved_apps_yaml = getattr(my_predbat, "args_from_apps_yaml", None)
    dummy_items = my_predbat.ha_interface.dummy_items
    saved_entity = dummy_items.get("number.inv0_charge_limit")
    try:
        my_predbat.args["num_inverters"] = 2
        # GE has a target SoC control, GS does not, so only inverter 1 builds a charge_limit dummy
        my_predbat.args["inverter_type"] = ["GE", "GS"]
        my_predbat.args["charge_limit"] = "number.inv0_charge_limit"
        my_predbat.args_from_apps_yaml = copy.deepcopy(my_predbat.args)
        dummy_items["number.inv0_charge_limit"] = 55

        inv0 = Inverter(my_predbat, 0, quiet=True)
        Inverter(my_predbat, 1, quiet=True)

        expected = ["number.inv0_charge_limit", "sensor.{}_GS_1_charge_limit".format(my_predbat.prefix), None, None]
        if my_predbat.args["charge_limit"] != expected:
            print("ERROR: {} expected charge_limit {} got {}".format(test_name, expected, my_predbat.args["charge_limit"]))
            failed = True
        current = my_predbat.get_arg("charge_limit", index=0, default=100.0)
        if current != 55:
            print("ERROR: {} expected inverter 0 to read its own charge limit 55 got {}".format(test_name, current))
            failed = True
        if inv0.user_configured_entity("charge_limit") != "number.inv0_charge_limit":
            print("ERROR: {} expected inverter 0's apps.yaml entity to still count as configured, got {}".format(test_name, inv0.user_configured_entity("charge_limit")))
            failed = True
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        my_predbat.args_from_apps_yaml = saved_apps_yaml
        if saved_entity is None:
            dummy_items.pop("number.inv0_charge_limit", None)
        else:
            dummy_items["number.inv0_charge_limit"] = saved_entity

    return 1 if failed else 0


def test_custom_inverter_def_drops_rate_step(test_name, my_predbat, ha):
    """
    A custom inverter type is built from a copy of the GE row, but must not inherit GivEnergy's rate step (#5324).

    Building an Inverter writes args (soc_max_nominal, battery_scaling_last_known) and publishes entities on
    the shared fixture, so both are restored whole afterwards rather than just the args this test sets (#5079).
    """
    failed = False
    print("Test: {}".format(test_name))
    saved_args = copy.deepcopy(my_predbat.args)
    saved_items = copy.deepcopy(ha.dummy_items)
    try:
        my_predbat.args["inverter_type"] = ["CUSTOM5324"]
        my_predbat.args["inverter"] = {"name": "Custom", "has_rest_api": False}
        inv = Inverter(my_predbat, 0, quiet=True)
        if inv.inv_rate_step_percent_of_capacity != 0:
            print("ERROR: {} custom inverter inherited rate step {}".format(test_name, inv.inv_rate_step_percent_of_capacity))
            failed = True
        if INVERTER_DEF["GE"].get("rate_step_percent_of_capacity") != 1:
            print("ERROR: {} GE row lost its rate step".format(test_name))
            failed = True
    finally:
        INVERTER_DEF.pop("CUSTOM5324", None)
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        ha.dummy_items.clear()
        ha.dummy_items.update(saved_items)
    return failed


def test_discharge_window_service_write_delay(test_name, my_predbat, ha):
    """
    The settle sleep after an export window rewrite comes from discharge_window_service_write_delay, default 30 (#4180).

    Each case builds a custom inverter type from its own inverter: block, then asks adjust_inverter_mode for the mode
    already on the inverter, so the only sleep left is the settle sleep. The custom row is dropped between cases,
    because INVERTER_DEF keeps every key an earlier inverter: block wrote into it.
    """
    failed = False
    print("Test: {}".format(test_name))
    saved_args = copy.deepcopy(my_predbat.args)
    saved_items = copy.deepcopy(ha.dummy_items)
    unset = object()
    # (inverter: value, expected sleeps after a window rewrite)
    cases = [(unset, [30]), (5, [5]), ("2.5", [2.5]), (0, []), (-10, []), ("soon", [30])]
    try:
        for value, expect_sleeps in cases:
            INVERTER_DEF.pop("CUSTOM4180", None)
            definition = {"name": "Custom", "has_rest_api": False}
            if value is not unset:
                definition["discharge_window_service_write_delay"] = value
            my_predbat.args["inverter_type"] = ["CUSTOM4180"]
            my_predbat.args["inverter"] = definition
            my_predbat.args["inverter_mode"] = "select.inverter_mode"
            ha.dummy_items["select.inverter_mode"] = "Timed Export"
            inv = Inverter(my_predbat, 0, quiet=True)
            inv.rest_data = None
            sleep_calls = []
            inv.sleep = sleep_calls.append

            inv.adjust_inverter_mode(True, changed_start_end=True)
            if sleep_calls != expect_sleeps:
                print("ERROR: {} delay {} expected sleeps {} after a window rewrite got {}".format(test_name, "unset" if value is unset else repr(value), expect_sleeps, sleep_calls))
                failed = True

            sleep_calls.clear()
            inv.adjust_inverter_mode(True, changed_start_end=False)
            if sleep_calls:
                print("ERROR: {} delay {} expected no sleep without a window rewrite got {}".format(test_name, "unset" if value is unset else repr(value), sleep_calls))
                failed = True
    finally:
        INVERTER_DEF.pop("CUSTOM4180", None)
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        ha.dummy_items.clear()
        ha.dummy_items.update(saved_items)
    return failed


def test_rate_control_is_per_inverter(test_name, my_predbat, ha):
    """
    An inverter reads and writes its rate through the control its own entry is bound to, whichever settings exist
    for the fleet: a GE Cloud fleet mixing a unit with a power register and a 3-phase one with only the percentage
    binds each setting for one inverter and leaves it empty for the other (#5359). It also means the 3-phase unit's
    percentage entity is bound, so its grid_charge_only mark is seen in a mixed fleet (#5082).

    Building an Inverter writes args and publishes entities on the shared fixture, so both are restored whole (#5079).
    """
    failed = False
    print("Test: {}".format(test_name))
    saved_args = copy.deepcopy(my_predbat.args)
    saved_items = copy.deepcopy(ha.dummy_items)
    try:
        my_predbat.args["inverter_type"] = ["GEC"]
        # this inverter's entry in each setting, the rate it should read, the entities a new rate is written to
        for watts_entity, percent_entity, expect_read, expect_writes in (
            ("number.rate_watts", None, 1500, ["number.rate_watts"]),
            (None, "number.rate_percent", 1300, ["number.rate_percent"]),
            ("number.rate_watts", "number.rate_percent", 1300, ["number.rate_watts", "number.rate_percent"]),
        ):
            for rate_arg, read_rate, adjust_rate in (("charge_rate", "get_current_charge_rate", "adjust_charge_rate"), ("discharge_rate", "get_current_discharge_rate", "adjust_discharge_rate")):
                for name in ("charge_rate", "charge_rate_percent", "discharge_rate", "discharge_rate_percent"):
                    my_predbat.args.pop(name, None)
                # Both settings exist for the fleet; only this inverter's entries differ
                my_predbat.args[rate_arg] = [watts_entity]
                my_predbat.args[rate_arg + "_percent"] = [percent_entity]
                ha.dummy_items["number.rate_watts"] = 1500
                ha.dummy_items["number.rate_percent"] = {"state": 50, "unit_of_measurement": "%", "grid_charge_only": True}
                inv = Inverter(my_predbat, 0, quiet=True)
                inv.battery_rate_max_raw = 2600
                inv.battery_rate_max_charge = inv.battery_rate_max_discharge = 2600 / MINUTE_WATT
                got = getattr(inv, read_rate)()
                if got != expect_read:
                    print("ERROR: {} {} watts {} percent {} expected to read {} got {}".format(test_name, rate_arg, watts_entity, percent_entity, expect_read, got))
                    failed = True
                written = []
                call_service = ha.call_service

                def recording_call_service(service, **kwargs):
                    """Record which entity a rate write went to."""
                    if service == "number/set_value":
                        written.append(kwargs.get("entity_id"))
                    return call_service(service, **kwargs)

                ha.call_service = recording_call_service
                try:
                    getattr(inv, adjust_rate)(0)
                finally:
                    ha.call_service = call_service
                if sorted(set(written)) != sorted(expect_writes):
                    print("ERROR: {} {} watts {} percent {} expected writes to {} got {}".format(test_name, rate_arg, watts_entity, percent_entity, expect_writes, written))
                    failed = True
                # The mark on the percentage charge rate is seen whenever this inverter is bound to it
                if rate_arg == "charge_rate" and inv.inv_support_discharge_freeze is not (percent_entity is None):
                    print("ERROR: {} watts {} percent {} Freeze Export support is {}".format(test_name, watts_entity, percent_entity, inv.inv_support_discharge_freeze))
                    failed = True
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        ha.dummy_items.clear()
        ha.dummy_items.update(saved_items)
    return failed


def test_grid_charge_only_disables_discharge_freeze(test_name, my_predbat, ha):
    """
    A charge rate entity marked grid_charge_only turns Freeze Export support off for that inverter: the GivEnergy
    3-phase units have no pause register and their charge rate only limits grid charging, so a zero rate leaves
    solar filling the battery (#5082). The hub marks its charge_rate entity, GE Cloud its percentage one.

    Building an Inverter writes args and publishes entities on the shared fixture, so both are restored whole (#5079).
    """
    failed = False
    print("Test: {}".format(test_name))
    saved_args = copy.deepcopy(my_predbat.args)
    saved_items = copy.deepcopy(ha.dummy_items)
    try:
        # inverter type, the arg the rate entity is bound to, the entity, expected Freeze Export support
        for inverter_type, rate_arg, entity, expect in (
            ("GWMQTT", "charge_rate", {"state": 1100, "grid_charge_only": True}, False),
            ("GWMQTT", "charge_rate", {"state": 1100, "grid_charge_only": "true"}, False),
            ("GWMQTT", "charge_rate", {"state": 1100, "grid_charge_only": False}, True),
            ("GWMQTT", "charge_rate", {"state": 1100, "step_percent_of_capacity": 1}, True),
            ("GWMQTT", "charge_rate", 1100, True),
            ("GEC", "charge_rate_percent", {"state": 100, "grid_charge_only": True}, False),
            ("GEC", "charge_rate_percent", {"state": 100, "unit_of_measurement": "%"}, True),
            ("GEC", "charge_rate", {"state": 1100, "max": 6000}, True),
        ):
            my_predbat.args.pop("charge_rate", None)
            my_predbat.args.pop("charge_rate_percent", None)
            my_predbat.args[rate_arg] = "number.rate_under_test"
            my_predbat.args["inverter_type"] = [inverter_type]
            ha.dummy_items["number.rate_under_test"] = entity
            inv = Inverter(my_predbat, 0, quiet=True)
            if inv.inv_support_discharge_freeze is not expect:
                print("ERROR: {} type {} {} {} expected Freeze Export support {} got {}".format(test_name, inverter_type, rate_arg, entity, expect, inv.inv_support_discharge_freeze))
                failed = True
        for inverter_type in ("GWMQTT", "GEC"):
            if INVERTER_DEF[inverter_type]["support_discharge_freeze"] is not True:
                print("ERROR: {} the {} row must keep Freeze Export, only a marked inverter loses it".format(test_name, inverter_type))
                failed = True
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        ha.dummy_items.clear()
        ha.dummy_items.update(saved_items)
    return failed


def test_hub_midnight_capability_from_entity(test_name, my_predbat, ha):
    """Read a device's can_span_midnight restriction per inverter and refresh, preserving other profiles."""
    failed = False
    print("Test: {}".format(test_name))
    saved_args = copy.deepcopy(my_predbat.args)
    saved_items = copy.deepcopy(ha.dummy_items)
    orig_log = my_predbat.log
    try:
        my_predbat.args["charge_start_time"] = ["select.ems_start", "select.other_start"]
        my_predbat.args["inverter_type"] = ["GWMQTT", "GWMQTT"]
        ha.dummy_items["select.ems_start"] = {"state": "00:00:00", "can_span_midnight": False}
        ha.dummy_items["select.other_start"] = {"state": "00:00:00"}
        first = Inverter(my_predbat, 0, quiet=True)
        second = Inverter(my_predbat, 1, quiet=True)
        if first.inv_can_span_midnight or not second.inv_can_span_midnight or not INVERTER_DEF["GWMQTT"]["can_span_midnight"]:
            print("ERROR: {} the EMS capability must not affect another inverter or the GWMQTT profile".format(test_name))
            failed = True
        for value, expect in [(None, True), (False, False), (True, True), ("false", True), (0, True)]:
            ha.dummy_items["select.ems_start"] = {"state": "00:00:00", "can_span_midnight": value}
            first.refresh_config(quiet=True)
            if first.inv_can_span_midnight is not expect:
                print("ERROR: {} capability {} expected {} got {}".format(test_name, value, expect, first.inv_can_span_midnight))
                failed = True
        my_predbat.args["inverter_type"] = ["GEE", "GWMQTT"]
        ha.dummy_items["select.ems_start"] = {"state": "00:00:00", "can_span_midnight": True}
        first.refresh_config(quiet=True)
        if first.inv_can_span_midnight:
            print("ERROR: {} an entity must not loosen the direct EMS profile".format(test_name))
            failed = True
        # Any inverter type can be restricted, not only a Hub device
        my_predbat.args["inverter_type"] = ["GE", "GWMQTT"]
        for value, expect in [(None, True), (False, False), (True, True)]:
            ha.dummy_items["select.ems_start"] = {"state": "00:00:00", "can_span_midnight": value}
            first.refresh_config(quiet=True)
            if first.inv_can_span_midnight is not expect:
                print("ERROR: {} GE capability {} expected {} got {}".format(test_name, value, expect, first.inv_can_span_midnight))
                failed = True
        if not INVERTER_DEF["GE"]["can_span_midnight"]:
            print("ERROR: {} an entity must not change the shared GE profile".format(test_name))
            failed = True
        # A fixed time (as the Sofar templates use) has no attributes, and must not warn every refresh
        my_predbat.args["charge_start_time"] = ["00:00:00", "select.other_start"]
        log_messages = []
        my_predbat.log = lambda msg, *args, **kwargs: log_messages.append(str(msg))
        first.refresh_config(quiet=True)
        my_predbat.log = orig_log
        if not first.inv_can_span_midnight or any("fixed value" in message for message in log_messages):
            print("ERROR: {} a fixed charge start time should be skipped quietly, logged {}".format(test_name, log_messages))
            failed = True
    finally:
        my_predbat.log = orig_log
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        ha.dummy_items.clear()
        ha.dummy_items.update(saved_items)
    return failed


def test_rate_step_from_charge_rate_entity(test_name, my_predbat, ha):
    """
    The charge_rate entity's step_percent_of_capacity attribute sets the rate step per inverter, for a type that
    covers more than one brand - the hub is GWMQTT whatever it drives and marks only its GivEnergy inverters (#5324).

    Building an Inverter writes args and publishes entities on the shared fixture, so both are restored whole (#5079).
    """
    failed = False
    print("Test: {}".format(test_name))
    saved_args = copy.deepcopy(my_predbat.args)
    saved_items = copy.deepcopy(ha.dummy_items)
    try:
        my_predbat.args["charge_rate"] = "number.charge_rate"
        # inverter type, charge_rate entity, expected step - an attribute that is absent, blank or not a percentage leaves the row's value
        for inverter_type, entity, expect in (
            ("GWMQTT", {"state": 1100, "step_percent_of_capacity": 1}, 1),
            ("GWMQTT", {"state": 1100, "max": 6000}, 0),
            ("GWMQTT", 1100, 0),
            ("GWMQTT", {"state": 1100, "step_percent_of_capacity": 150}, 0),
            ("GWMQTT", {"state": 1100, "step_percent_of_capacity": "bad"}, 0),
            ("GE", {"state": 1100, "max": 6000}, 1),
        ):
            my_predbat.args["inverter_type"] = [inverter_type]
            ha.dummy_items["number.charge_rate"] = entity
            inv = Inverter(my_predbat, 0, quiet=True)
            if inv.inv_rate_step_percent_of_capacity != expect:
                print("ERROR: {} type {} charge_rate {} expected rate step {} got {}".format(test_name, inverter_type, entity, expect, inv.inv_rate_step_percent_of_capacity))
                failed = True
        if "rate_step_percent_of_capacity" in INVERTER_DEF["GWMQTT"]:
            print("ERROR: {} the GWMQTT row must not carry a rate step, it covers every brand the hub drives".format(test_name))
            failed = True
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        ha.dummy_items.clear()
        ha.dummy_items.update(saved_items)
    return failed


def test_rate_tolerances(test_name, inv):
    """
    A rate read-back gets 5% of the rate ceiling either side, widened below to one step only where the inverter declares one (#5324).
    """
    failed = False
    print("Test: {}".format(test_name))
    saved = (inv.inv_rate_step_percent_of_capacity, inv.nominal_capacity)
    try:
        for step_percent, capacity, rate_max_watts, expect in ((0, 13.41, 1300, (65, None)), (1, 13.41, 1300, (65, 135.1)), (1, 13.41, 4000, (200, 200)), (1, 0, 1300, (65, None))):
            inv.inv_rate_step_percent_of_capacity = step_percent
            inv.nominal_capacity = capacity
            got = inv.rate_tolerances(rate_max_watts / MINUTE_WATT)
            if abs(got[0] - expect[0]) > 0.01 or (got[1] is None) != (expect[1] is None) or (got[1] is not None and abs(got[1] - expect[1]) > 0.01):
                print("ERROR: {} step {}% capacity {}kWh rate {}W expected tolerances {} got {}".format(test_name, step_percent, capacity, rate_max_watts, expect, got))
                failed = True
        # value, target, fuzzy, fuzzy_below, expect - fuzzy_below only ever widens a read SHORT of target
        for value, target, fuzzy, fuzzy_below, expect in ((1206, 1300, 65, 135.1, True), (1206, 1300, 65, None, False), (134, 0, 130, 135.1, False), (1365, 1300, 65, 135.1, True), (1366, 1300, 65, 135.1, False)):
            if within_fuzzy(value, target, fuzzy, fuzzy_below) != expect:
                print("ERROR: {} within_fuzzy({}, {}, {}, {}) expected {}".format(test_name, value, target, fuzzy, fuzzy_below, expect))
                failed = True
    finally:
        inv.inv_rate_step_percent_of_capacity, inv.nominal_capacity = saved
    return failed


def test_export_cap_rounds_current_down(ha, inv):
    """A capped write must clear the deadband and round current down instead of up."""
    ha.dummy_items["number.discharge_rate"] = 255
    ha.dummy_items["number.timed_discharge_current"] = 5.1
    percent_arg = inv.base.args.pop("discharge_rate_percent", None)
    try:
        applied = inv.adjust_discharge_rate(248, strict_limit=True)
    finally:
        if percent_arg is not None:
            inv.base.args["discharge_rate_percent"] = percent_arg
    if not applied or ha.get_state("number.discharge_rate") != 248 or ha.get_state("number.timed_discharge_current") != 4.9:
        print("ERROR: Expected the 248 W discharge cap to be written as 4.9 A")
        return True
    return False


def test_export_cap_rate_step(test_name, ha, inv, prev_rate, rate, inverter_capacity_wh, rounding, expect_applied, expect_writes, expect_rate, stuck=False, nominal_capacity=15.67):
    """
    A strict export cap on an inverter that holds its rate as a whole percent of capacity (#6688).

    The cap is written as the step at or below it, and any read-back up to the cap confirms, so the
    export is no longer stopped every cycle; a read-back over the cap still fails. The inverter rounds
    the percent itself, to the nearest (as in the #6688 report) or down (#5324), against its own
    capacity, which can differ from Predbat's nominal_capacity. stuck models an inverter that ignores the write.
    """
    failed = False
    print("Test: {}".format(test_name))
    entity = "number.discharge_rate"
    saved = (inv.inv_rate_step_percent_of_capacity, inv.nominal_capacity, inv.battery_rate_max_discharge, inv.inv_output_charge_control, inv.rest_data, inv.rest_api)
    saved_percent = inv.base.args.pop("discharge_rate_percent", None)
    saved_rate = ha.dummy_items.get(entity)
    writes = []
    applied = None
    held = None
    call_service = ha.call_service

    def quantising_call_service(service, **kwargs):
        """Store a rate write as the inverter would hold it."""
        if service == "number/set_value" and kwargs.get("entity_id") == entity:
            writes.append(kwargs.get("value"))
            if stuck:
                return None
            percent = float(kwargs["value"]) * 100 / inverter_capacity_wh
            percent = int(percent + 0.5) if rounding == "nearest" else int(percent)
            kwargs["value"] = int(percent * inverter_capacity_wh / 100)
        return call_service(service, **kwargs)

    try:
        inv.rest_data = None
        inv.rest_api = None
        inv.inv_rate_step_percent_of_capacity = 1
        inv.nominal_capacity = nominal_capacity
        inv.battery_rate_max_discharge = 3000 / MINUTE_WATT
        inv.inv_output_charge_control = "power"
        ha.call_service = quantising_call_service
        ha.dummy_items[entity] = prev_rate
        applied = inv.adjust_discharge_rate(rate, strict_limit=True)
        held = float(ha.get_state(entity))
    finally:
        ha.call_service = call_service
        if saved_percent is not None:
            inv.base.args["discharge_rate_percent"] = saved_percent
        inv.inv_rate_step_percent_of_capacity, inv.nominal_capacity, inv.battery_rate_max_discharge, inv.inv_output_charge_control, inv.rest_data, inv.rest_api = saved
        if saved_rate is None:
            ha.dummy_items.pop(entity, None)
        else:
            ha.dummy_items[entity] = saved_rate

    if bool(applied) != expect_applied:
        print("ERROR: {} expected applied {} got {}".format(test_name, expect_applied, applied))
        failed = True
    if len(writes) != expect_writes:
        print("ERROR: {} expected {} write(s) got {}: {}".format(test_name, expect_writes, len(writes), writes))
        failed = True
    if held != expect_rate:
        print("ERROR: {} expected rate {} got {}".format(test_name, expect_rate, held))
        failed = True
    return failed


def test_limit_export_rate(test_name, inv):
    """
    limit_export_rate() turns an export cap below the smallest rate the inverter can hold into 0 (stop the export), one case per arm.
    """
    failed = False
    print("Test: {}".format(test_name))
    arg_names = ("discharge_rate", "discharge_rate_percent")
    saved_args = {name: inv.base.args[name] for name in arg_names if name in inv.base.args}
    attr_names = ("inv_output_charge_control", "battery_rate_min", "battery_rate_max_raw", "inv_rate_step_percent_of_capacity", "nominal_capacity", "battery_voltage", "inv_current_dp")
    saved_attrs = {name: getattr(inv, name) for name in attr_names}

    def configure(rate_entity=None, percent_entity=None, control="power", rate_min_w=0, step_percent=0, capacity=0, voltage=0):
        """Bind only the given rate controls and set the inverter's limits for one case."""
        for name in arg_names:
            inv.base.args.pop(name, None)
        if rate_entity:
            inv.base.args["discharge_rate"] = rate_entity
        if percent_entity:
            inv.base.args["discharge_rate_percent"] = percent_entity
        inv.inv_output_charge_control = control
        inv.battery_rate_min = rate_min_w / MINUTE_WATT
        inv.battery_rate_max_raw = 6300
        inv.inv_rate_step_percent_of_capacity = step_percent
        inv.nominal_capacity = capacity
        inv.battery_voltage = voltage
        inv.inv_current_dp = 1

    # (case, configure kwargs, [(cap watts, expected)])
    cases = (
        # Nothing to write a rate to: the cap cannot be applied, so the export must stop
        ("no_rate_control", dict(control="none"), [(3000, 0)]),
        # Below battery_rate_min
        ("rate_min", dict(rate_entity="number.discharge_rate", rate_min_w=500), [(499, 0), (500, 500)]),
        # A watts register with no other limit still needs at least 1 W
        ("one_watt", dict(rate_entity="number.discharge_rate"), [(0, 0), (1, 1)]),
        # A percent register cannot hold less than 1% of battery_rate_max_raw (63 W of 6300 W)
        ("percent_step", dict(percent_entity="number.discharge_rate_percent"), [(62, 0), (63, 63)]),
        # A rate stored as a whole percent of capacity (GivEnergy): 1% of 13.41 kWh is 134.1 W
        ("capacity_step", dict(rate_entity="number.discharge_rate", step_percent=1, capacity=13.41), [(134, 0), (135, 135)]),
        # Current control: one 0.1 A step at 50 V is 5 W
        ("current_step", dict(rate_entity="number.discharge_rate", control="current", voltage=50.0), [(4, 0), (5, 5)]),
        # Current control without a battery voltage cannot convert the cap at all
        ("current_no_voltage", dict(rate_entity="number.discharge_rate", control="current", voltage=0), [(3000, 0)]),
    )
    try:
        for case, kwargs, checks in cases:
            configure(**kwargs)
            for watts, expect in checks:
                got = inv.limit_export_rate(watts)
                if got != expect:
                    print("ERROR: {} {} cap {}W expected {}W got {}W".format(test_name, case, watts, expect, got))
                    failed = True
    finally:
        for name in arg_names:
            inv.base.args.pop(name, None)
        inv.base.args.update(saved_args)
        for name, value in saved_attrs.items():
            setattr(inv, name, value)
    return failed


def test_current_reasserted_on_unchanged_rate(test_name, ha, inv, prev_current, rate, discharge=False):
    """
    Test that timed_charge_current / timed_discharge_current is re-asserted on every call to
    adjust_charge_rate()/adjust_discharge_rate(), even when the rate itself is unchanged between
    calls - regression test for #4415. The register can be reset externally (observed on Solis
    GS_fb00); before this fix the write was only attempted when the rate itself changed, so an
    external reset between rate changes was never corrected.
    """
    failed = False
    inv.rest_data = None
    inv.rest_api = None
    inv.inv_output_charge_control = "current"
    inv.battery_voltage = 50.0
    inv.inv_current_dp = 1

    entity = "number.timed_discharge_current" if discharge else "number.timed_charge_current"
    expect_current = round(rate / inv.battery_voltage, 1)

    # First call establishes the rate and writes the current register correctly
    if discharge:
        inv.adjust_discharge_rate(rate)
    else:
        inv.adjust_charge_rate(rate)

    if ha.get_state(entity) != expect_current:
        print("ERROR: {} expected initial current {} got {}".format(test_name, expect_current, ha.get_state(entity)))
        failed = True

    # Simulate something external (firmware reset, etc.) resetting the register between cycles
    ha.dummy_items[entity] = prev_current

    # Second call with the SAME rate - before the fix this would be a no-op, since the write was
    # gated behind "did the rate change" rather than the current register's own live state
    if discharge:
        inv.adjust_discharge_rate(rate)
    else:
        inv.adjust_charge_rate(rate)

    if ha.get_state(entity) != expect_current:
        print("ERROR: {} expected current re-asserted to {} after external reset, got {}".format(test_name, expect_current, ha.get_state(entity)))
        failed = True

    return failed


def test_adjust_inverter_mode(test_name, ha, inv, dummy_rest, prev_mode, mode, expect_mode=None):
    """
    Test the adjust_inverter_mode function
    """
    failed = False
    if expect_mode is None:
        expect_mode = mode

    print("Test: {}".format(test_name))

    # Non-REST Mode
    inv.rest_data = None
    ha.dummy_items["select.inverter_mode"] = prev_mode
    inv.adjust_inverter_mode(True if mode == "Timed Export" else False)
    if ha.get_state("select.inverter_mode") != expect_mode:
        print("ERROR: Inverter mode should be {} got {}".format(expect_mode, ha.get_state("select.inverter_mode")))
        failed = True

    # REST Mode - the mode is written via the entity now (published by GivTCPComponent), so a REST
    # inverter issues no setBatteryMode command and lands on the same entity as the path above
    inv.rest_api = "dummy"
    inv.rest_data = {}
    inv.rest_data["Control"] = {}
    inv.rest_data["Control"]["Mode"] = prev_mode
    dummy_rest.rest_data = copy.deepcopy(inv.rest_data)
    dummy_rest.rest_data["Control"]["Mode"] = expect_mode
    ha.dummy_items["select.inverter_mode"] = prev_mode

    inv.adjust_inverter_mode(True if mode == "Timed Export" else False)
    rest_command = dummy_rest.get_commands()
    if json.dumps([]) != json.dumps(rest_command):
        print("ERROR: Rest command should be [] got {}".format(rest_command))
        failed = True
    if ha.get_state("select.inverter_mode") != expect_mode:
        print("ERROR: REST inverter mode should be written via the entity as {} got {}".format(expect_mode, ha.get_state("select.inverter_mode")))
        failed = True

    return failed


def test_adjust_ge_eco_toggle(test_name, ha, inv, prev_eco_state, force_export, expect_eco_state=None):
    """
    Test adjust_inverter_mode with inv_has_ge_eco_toggle=True (e.g. GivEnergy Cloud / GEC inverter type).

    The eco toggle is a switch entity. When force_export=True the switch is turned off (eco disabled),
    when force_export=False the switch is turned on (eco enabled).
    """
    failed = False
    if expect_eco_state is None:
        expect_eco_state = "off" if force_export else "on"

    print("Test: {} prev_eco={} force_export={} expect_eco={}".format(test_name, prev_eco_state, force_export, expect_eco_state))

    # Save original state so we can restore after the test
    orig_has_ge_eco_toggle = inv.inv_has_ge_eco_toggle
    orig_has_ge_inverter_mode = inv.inv_has_ge_inverter_mode
    orig_inverter_mode_arg = inv.base.args.get("inverter_mode")

    # Configure inverter for GEC-style eco toggle
    inv.inv_has_ge_eco_toggle = True
    inv.inv_has_ge_inverter_mode = False
    inv.rest_data = None
    inv.rest_api = None

    # Point inverter_mode arg at a switch entity (the eco toggle)
    inv.base.args["inverter_mode"] = "switch.enable_eco_mode"
    ha.dummy_items["switch.enable_eco_mode"] = prev_eco_state

    inv.adjust_inverter_mode(force_export)

    actual_state = ha.get_state("switch.enable_eco_mode")
    if actual_state != expect_eco_state:
        print("ERROR: ECO toggle switch should be '{}' got '{}'".format(expect_eco_state, actual_state))
        failed = True

    # Restore original inverter state
    inv.inv_has_ge_eco_toggle = orig_has_ge_eco_toggle
    inv.inv_has_ge_inverter_mode = orig_has_ge_inverter_mode
    inv.base.args["inverter_mode"] = orig_inverter_mode_arg

    return failed


def test_adjust_ge_eco_toggle_warns_once(ha, inv):
    """
    An eco toggle that cannot be written is warned about once, not every cycle (#4909).

    A mode select bound in place of the enable_eco_mode switch has no turn_on service, so writing it would
    retry an invalid call; an inverter_mode that is not configured at all has nothing to write. Both are
    skipped with a single warning, which is said again only once the problem changes or has been fixed and
    comes back. An empty entry in a configured inverter_mode is deliberate - GE Cloud leaves one for a
    3-phase inverter, which has no eco mode, and for one that exports at full power in eco mode (#6005) -
    so it is skipped without a warning.
    """
    failed = False
    print("Test: eco_toggle_warns_once")

    # refresh_config() below re-derives the inverter's whole state, so all of it is put back afterwards
    orig_inv_state = dict(inv.__dict__)
    orig_args = {key: (list(value) if isinstance(value, list) else value) for key, value in inv.base.args.items()}
    orig_log = inv.base.log
    orig_record_status = inv.base.record_status
    orig_dummy_items = dict(ha.dummy_items)

    inv.inv_has_ge_eco_toggle = True
    inv.inv_has_ge_inverter_mode = False
    inv.eco_toggle_warned = None
    inv.rest_data = None
    inv.rest_api = None
    log_messages = []
    status_errors = []
    sleeps = []
    inv.base.log = lambda msg, *args, **kwargs: log_messages.append(str(msg))
    inv.log = lambda msg, *args, **kwargs: log_messages.append(str(msg))
    inv.base.record_status = lambda msg, had_errors=False, **kwargs: status_errors.append(str(msg)) if had_errors else None
    inv.sleep = lambda seconds: sleeps.append(seconds)
    # Every switch write is recorded, so a refused binding can be shown never to reach one
    switch_writes = []
    real_write_and_poll_switch = inv.write_and_poll_switch

    def recording_write_and_poll_switch(name, entity_id, new_value):
        """Record the write, then carry it out."""
        switch_writes.append(entity_id)
        return real_write_and_poll_switch(name, entity_id, new_value)

    inv.write_and_poll_switch = recording_write_and_poll_switch

    def warnings(text):
        """How many warnings so far mention text."""
        return sum(1 for msg in log_messages if msg.startswith("Warn:") and text in msg)

    try:
        # No switch at all: one warning across several cycles, in both directions
        # A cycle's refresh_config() runs between the calls, as execute does, and must not reset the warning
        inv.base.args.pop("inverter_mode", None)
        for force_export in [False, False, True, False]:
            inv.adjust_inverter_mode(force_export)
            inv.refresh_config(quiet=True)
            inv.inv_has_ge_eco_toggle = True
            inv.inv_has_ge_inverter_mode = False
            inv.rest_data = None
            inv.rest_api = None
            inv.base.args.pop("inverter_mode", None)
        if warnings("No entity_id for ECO Toggle") != 1:
            print("ERROR: expected one missing-switch warning over four cycles, got {}: {}".format(warnings("No entity_id for ECO Toggle"), log_messages))
            failed = True
        if any("current mode is" in msg for msg in log_messages):
            print("ERROR: a missing eco toggle should not log a mode change every cycle: {}".format(log_messages))
            failed = True
        if status_errors:
            print("ERROR: a missing inverter_mode should only be logged, not be a status error: {}".format(status_errors))
            failed = True
        # Nothing can be written, so the window-change sleep that waits for the write to settle is skipped too
        inv.adjust_inverter_mode(True, changed_start_end=True)
        if sleeps:
            print("ERROR: adjust_inverter_mode slept {} with no eco toggle to write".format(sleeps))
            failed = True

        # An empty entry in a configured inverter_mode, as GE Cloud leaves it, in each form it can take: skipped
        # with no warning, no status error, no sleep and no write
        for empty in [None, "", [None], ["switch.other_inverter_eco", None]]:
            warnings_before = sum(1 for msg in log_messages if msg.startswith("Warn:"))
            errors_before = len(status_errors)
            del sleeps[:]
            # Forget the missing-config warning above, so a warning here would be seen rather than deduplicated
            inv.eco_toggle_warned = None
            inv.base.args["inverter_mode"] = empty
            inv.id = 1 if isinstance(empty, list) and len(empty) > 1 else 0
            for force_export in [True, False]:
                inv.adjust_inverter_mode(force_export, changed_start_end=True)
            inv.id = orig_inv_state["id"]
            if sum(1 for msg in log_messages if msg.startswith("Warn:")) != warnings_before or len(status_errors) != errors_before or sleeps:
                print("ERROR: an empty inverter_mode entry {} should be skipped quietly: logs {} status {} sleeps {}".format(empty, log_messages[-3:], status_errors[errors_before:], sleeps))
                failed = True
            if any("current mode is" in msg for msg in log_messages):
                print("ERROR: an empty inverter_mode entry {} should not log a mode change: {}".format(empty, log_messages))
                failed = True

        # A mode select bound in its place: a new problem, so warned once, and never written
        inv.base.args["inverter_mode"] = "select.givtcp_mode"
        ha.dummy_items["select.givtcp_mode"] = "Export (Paused)"
        for force_export in [False, True, False]:
            inv.adjust_inverter_mode(force_export)
        if warnings("is not a switch") != 1:
            print("ERROR: expected one not-a-switch warning over three cycles, got {}: {}".format(warnings("is not a switch"), log_messages))
            failed = True
        if ha.get_state("select.givtcp_mode") != "Export (Paused)":
            print("ERROR: the select should not have been written, now {}".format(ha.get_state("select.givtcp_mode")))
            failed = True
        # A wrong entity is a configuration error, so the status keeps showing it every cycle
        if len(status_errors) != 3:
            print("ERROR: expected a status error on each of three cycles with a select bound, got {}".format(status_errors))
            failed = True

        # A fixed value is reported as one, not as an entity of the wrong kind, and is a status error too
        errors_before = len(status_errors)
        inv.base.args["inverter_mode"] = "Eco"
        inv.adjust_inverter_mode(False)
        if warnings("is the fixed value Eco") != 1 or len(status_errors) != errors_before + 1:
            print("ERROR: expected a fixed-value warning and status error for inverter_mode Eco: {} {}".format(log_messages, status_errors))
            failed = True

        # YAML "inverter_mode: off" arrives as False - a fixed value too, not a missing entity
        errors_before = len(status_errors)
        inv.base.args["inverter_mode"] = False
        inv.adjust_inverter_mode(True)
        if warnings("is the fixed value False") != 1 or len(status_errors) != errors_before + 1:
            print("ERROR: expected a fixed-value warning and status error for inverter_mode False: {} {}".format(log_messages, status_errors))
            failed = True

        # An integration's sensor is not a switch either: refused rather than overwritten with set_state
        errors_before = len(status_errors)
        inv.base.args["inverter_mode"] = "sensor.givtcp_mode"
        ha.dummy_items["sensor.givtcp_mode"] = "Eco"
        inv.adjust_inverter_mode(True)
        if ha.get_state("sensor.givtcp_mode") != "Eco" or warnings("sensor.givtcp_mode is not a switch") != 1 or len(status_errors) != errors_before + 1:
            print("ERROR: a sensor bound as the eco toggle should be refused with a status error, not written: state {} logs {}".format(ha.get_state("sensor.givtcp_mode"), log_messages))
            failed = True

        # None of the refused bindings - missing, select, fixed values, sensor - got as far as a write
        if switch_writes:
            print("ERROR: a refused eco toggle binding was written: {}".format(switch_writes))
            failed = True

        # An input_boolean standing in for the switch is written like one, with no warning or status error
        warnings_before = sum(1 for msg in log_messages if msg.startswith("Warn:"))
        errors_before = len(status_errors)
        inv.base.args["inverter_mode"] = "input_boolean.eco_mode"
        ha.dummy_items["input_boolean.eco_mode"] = "on"
        inv.adjust_inverter_mode(True)
        if ha.get_state("input_boolean.eco_mode") != "off":
            print("ERROR: an input_boolean eco toggle should have been turned off for export, got {}".format(ha.get_state("input_boolean.eco_mode")))
            failed = True
        if sum(1 for msg in log_messages if msg.startswith("Warn:")) != warnings_before or len(status_errors) != errors_before:
            print("ERROR: a working input_boolean eco toggle should raise no warning or status error: {} {}".format(log_messages[-3:], status_errors[errors_before:]))
            failed = True

        # A select fixed with a working toggle and then bound again is warned about again
        inv.base.args["inverter_mode"] = "select.givtcp_mode"
        inv.adjust_inverter_mode(False)
        if warnings("select.givtcp_mode is not a switch") != 2:
            print("ERROR: a select coming back after a working toggle should be warned about again, got {}".format(warnings("select.givtcp_mode is not a switch")))
            failed = True

        # Missing, then fixed with a real switch, then missing again: the fix resets the warning, so the same
        # problem coming back is said again
        inv.base.args.pop("inverter_mode", None)
        inv.adjust_inverter_mode(False)
        missing_warnings = warnings("No entity_id for ECO Toggle")
        inv.base.args["inverter_mode"] = "switch.enable_eco_mode"
        ha.dummy_items["switch.enable_eco_mode"] = "off"
        inv.adjust_inverter_mode(False)
        if ha.get_state("switch.enable_eco_mode") != "on":
            print("ERROR: the eco switch should have been turned on, got {}".format(ha.get_state("switch.enable_eco_mode")))
            failed = True
        # A working switch still waits for a moved export window to settle before writing
        del sleeps[:]
        errors_before = len(status_errors)
        inv.adjust_inverter_mode(True, changed_start_end=True)
        if len(status_errors) != errors_before:
            print("ERROR: a working eco switch should raise no status error: {}".format(status_errors[errors_before:]))
            failed = True
        if sleeps.count(30) != 1 or ha.get_state("switch.enable_eco_mode") != "off":
            print("ERROR: a working eco switch should sleep 30s on a window change then write, slept {} state {}".format(sleeps, ha.get_state("switch.enable_eco_mode")))
            failed = True
        inv.base.args.pop("inverter_mode", None)
        inv.adjust_inverter_mode(False)
        if warnings("No entity_id for ECO Toggle") != missing_warnings + 1:
            print("ERROR: a missing switch after a working one should be warned about again, got {} then {}".format(missing_warnings, warnings("No entity_id for ECO Toggle")))
            failed = True
    except Exception:
        import traceback

        print("ERROR: the eco toggle test raised:")
        traceback.print_exc()
        failed = True
    finally:
        inv.__dict__.clear()
        inv.__dict__.update(orig_inv_state)
        inv.base.args.clear()
        inv.base.args.update(orig_args)
        inv.base.log = orig_log
        inv.base.record_status = orig_record_status
        ha.dummy_items.clear()
        ha.dummy_items.update(orig_dummy_items)

    return failed


def test_adjust_ge_eco_toggle_missing_entity(test_name, inv, force_export, inverter_mode_arg, expect_warning):
    """
    Test GE eco-toggle adjust_inverter_mode when inverter_mode entity is missing.

    inverter_mode_arg:
      - "unset": remove inverter_mode from args (expect warning)
      - None: inverter_mode set but empty for this inverter, as GE Cloud leaves a 3-phase unit or one that
        exports at full power in eco mode (expect no warning)
    """
    failed = False
    print("Test: {} force_export={}".format(test_name, force_export))

    orig_has_ge_eco_toggle = inv.inv_has_ge_eco_toggle
    orig_has_ge_inverter_mode = inv.inv_has_ge_inverter_mode
    orig_has_inverter_mode_arg = "inverter_mode" in inv.base.args
    orig_inverter_mode_arg = inv.base.args.get("inverter_mode")

    inv.inv_has_ge_eco_toggle = True
    inv.inv_has_ge_inverter_mode = False
    inv.eco_toggle_warned = None
    inv.rest_data = None
    inv.rest_api = None
    if inverter_mode_arg == "unset":
        inv.base.args.pop("inverter_mode", None)
    else:
        inv.base.args["inverter_mode"] = inverter_mode_arg
    log_messages = []
    orig_log = inv.base.log
    orig_inv_log = inv.log
    inv.base.log = lambda msg, *args, **kwargs: log_messages.append(str(msg))
    inv.log = lambda msg, *args, **kwargs: log_messages.append(str(msg))

    try:
        inv.adjust_inverter_mode(force_export)
    except Exception as exc:
        print("ERROR: adjust_inverter_mode should not raise when inverter_mode entity is missing, got {}".format(exc))
        failed = True

    inv.inv_has_ge_eco_toggle = orig_has_ge_eco_toggle
    inv.inv_has_ge_inverter_mode = orig_has_ge_inverter_mode
    inv.eco_toggle_warned = None
    inv.base.log = orig_log
    inv.log = orig_inv_log
    if orig_has_inverter_mode_arg:
        inv.base.args["inverter_mode"] = orig_inverter_mode_arg
    else:
        inv.base.args.pop("inverter_mode", None)
    warning_found = any("No entity_id for ECO Toggle" in msg for msg in log_messages)
    if warning_found != expect_warning:
        print("ERROR: expected warning {} got {}".format(expect_warning, warning_found))
        failed = True

    return failed


def test_adjust_pause_mode_writes_the_window(test_name, ha, inv):
    """
    Test adjust_pause_mode's mainline write path: a GivTCP-spelled mode select plus start/end time
    registers.

    The pause_charge side is asked for, so the mode is written in the GivTCP spelling (PauseCharge,
    not the GE-cloud "Pause Charge" the cloud branch would use), and because this inverter type keeps
    time registers the window is written too: the start register to the full-day default 00:00:00 and
    the end register to 23:59:00. The notify line is only sent with set_inverter_notify on, which is
    turned on for the test and put back afterwards.
    """
    failed = False
    print("Test: {} ".format(test_name))

    # Save everything the test moves so the run order cannot leak it into a later test
    orig_has_pause = inv.inv_has_timed_pause
    orig_args = {}
    for name in ("pause_mode", "pause_start_time", "pause_end_time"):
        if name in inv.base.args:
            orig_args[name] = inv.base.args[name]
    had_notify = hasattr(inv.base, "set_inverter_notify")
    orig_notify = getattr(inv.base, "set_inverter_notify", None)
    entities = ("select.pause_mode", "select.pause_start_time", "select.pause_end_time")
    orig_states = {entity: ha.dummy_items[entity] for entity in entities if entity in ha.dummy_items}

    try:
        inv.inv_has_timed_pause = True
        inv.base.args["pause_mode"] = "select.pause_mode"
        inv.base.args["pause_start_time"] = "select.pause_start_time"
        inv.base.args["pause_end_time"] = "select.pause_end_time"
        ha.dummy_items["select.pause_mode"] = "Disabled"
        ha.dummy_items["select.pause_start_time"] = "01:00:00"
        ha.dummy_items["select.pause_end_time"] = "02:00:00"
        inv.base.set_inverter_notify = True

        inv.adjust_pause_mode(pause_charge=True, pause_discharge=False)

        if ha.get_state("select.pause_mode") != "PauseCharge":
            print("ERROR: pause_mode should hold the GivTCP spelling PauseCharge, got {}".format(ha.get_state("select.pause_mode")))
            failed = True
        if ha.get_state("select.pause_start_time") != "00:00:00":
            print("ERROR: pause_start_time should be written to the full-day default 00:00:00, got {}".format(ha.get_state("select.pause_start_time")))
            failed = True
        if ha.get_state("select.pause_end_time") != "23:59:00":
            print("ERROR: pause_end_time should be written to the full-day default 23:59:00, got {}".format(ha.get_state("select.pause_end_time")))
            failed = True
    finally:
        inv.inv_has_timed_pause = orig_has_pause
        for name in ("pause_mode", "pause_start_time", "pause_end_time"):
            if name in orig_args:
                inv.base.args[name] = orig_args[name]
            else:
                inv.base.args.pop(name, None)
        if had_notify:
            inv.base.set_inverter_notify = orig_notify
        else:
            del inv.base.set_inverter_notify
        for entity, state in orig_states.items():
            ha.dummy_items[entity] = state
        for entity in ("select.pause_start_time", "select.pause_end_time"):
            if entity not in orig_states:
                ha.dummy_items.pop(entity, None)

    return failed


def test_adjust_pause_mode_gives_up_without_entities(test_name, ha, inv):
    """
    Test adjust_pause_mode's graceful give-up: every configured pause entity reads back None.

    The function's own comment says not all inverters have these options, so it must degrade to a
    named warning rather than raise or write to entities that are not there. All three states missing
    is the worst case: the mode read empties entity_mode, the start and end reads each log their Note
    and empty themselves, and the mode check then gives up - writing nothing at all.
    """
    failed = False
    print("Test: {} ".format(test_name))

    # Save everything the test moves so the run order cannot leak it into a later test
    orig_has_pause = inv.inv_has_timed_pause
    orig_args = {}
    for name in ("pause_mode", "pause_start_time", "pause_end_time"):
        if name in inv.base.args:
            orig_args[name] = inv.base.args[name]
    orig_log = inv.base.log
    orig_inv_log = inv.log
    orig_mode_state = ha.dummy_items.get("select.pause_mode")
    had_mode_state = "select.pause_mode" in ha.dummy_items
    log_messages = []

    try:
        inv.inv_has_timed_pause = True
        inv.base.args["pause_mode"] = "select.pause_mode_gone"
        inv.base.args["pause_start_time"] = "select.pause_start_gone"
        inv.base.args["pause_end_time"] = "select.pause_end_gone"
        inv.base.log = lambda msg, *args, **kwargs: log_messages.append(str(msg))
        inv.log = lambda msg, *args, **kwargs: log_messages.append(str(msg))

        inv.adjust_pause_mode(pause_charge=True, pause_discharge=True)

        gone = ("select.pause_mode_gone", "select.pause_start_gone", "select.pause_end_gone")
        for entity in gone:
            if entity in ha.dummy_items:
                print("ERROR: a give-up wrote to the missing entity {}".format(entity))
                failed = True
        if had_mode_state and ha.get_state("select.pause_mode") != orig_mode_state:
            print("ERROR: the give-up changed the pause_mode state")
            failed = True
        if sum(1 for msg in log_messages if "does not have pause_mode entity configured correctly" in msg) != 1:
            print("ERROR: the give-up should warn exactly once, got {}".format(log_messages))
            failed = True
        if sum(1 for msg in log_messages if "does not have pause_start_time entity" in msg) != 1:
            print("ERROR: the missing start entity should be noted once, got {}".format(log_messages))
            failed = True
        if sum(1 for msg in log_messages if "does not have pause_end_time entity" in msg) != 1:
            print("ERROR: the missing end entity should be noted once, got {}".format(log_messages))
            failed = True
    finally:
        inv.inv_has_timed_pause = orig_has_pause
        for name in ("pause_mode", "pause_start_time", "pause_end_time"):
            if name in orig_args:
                inv.base.args[name] = orig_args[name]
            else:
                inv.base.args.pop(name, None)
        inv.base.log = orig_log
        inv.log = orig_inv_log

    return failed


def test_fox_no_predbat_inverter_mode_control(test_name, my_predbat):
    """
    Test neither Fox type routes its work mode through Predbat's inverter_mode control

    Fox's work mode is set per-slot inside the scheduler fox.py writes (Cloud, see
    apply_battery_schedule - including the Feed-in First slot for a freeze export) or by the
    charge/discharge/freeze service templates in templates/fox.yaml (modbus). Neither path wants
    Predbat writing the mode as well, so Fox takes the same route as every other non-GE inverter:
    a dummy inverter_mode entity that nothing reads and no service call behind it.

    FoxCloud used to be the sole inverter type declaring the has_fox_inverter_mode flag, which
    bought it a special case in adjust_inverter_mode pinning the work mode to SelfUse every cycle -
    fighting the scheduler and stopping Feed-in First ever being selected (#5022). The flag has
    been removed along with that branch; this test is what keeps a mode write from coming back.
    """
    failed = False
    print("Test: {}".format(test_name))

    saved_type = my_predbat.args.get("inverter_type")
    saved_has_mode = "inverter_mode" in my_predbat.args
    saved_mode = my_predbat.args.get("inverter_mode")
    try:
        my_predbat.args["inverter_type"] = ["FoxCloud"]
        my_predbat.args.pop("inverter_mode", None)

        inv = Inverter(my_predbat, 0, quiet=True)

        services = []
        orig_call = my_predbat.call_service_wrapper
        my_predbat.call_service_wrapper = lambda service, **kwargs: services.append(service) or orig_call(service, **kwargs)
        try:
            inv.adjust_inverter_mode(False)
            inv.adjust_inverter_mode(True)
        finally:
            my_predbat.call_service_wrapper = orig_call

        # The mode must never leave Predbat - a real write would fight the scheduler
        if services:
            print("ERROR: FoxCloud adjust_inverter_mode should reach no inverter, got service calls {}".format(services))
            failed = True
    finally:
        if saved_type is None:
            my_predbat.args.pop("inverter_type", None)
        else:
            my_predbat.args["inverter_type"] = saved_type
        if saved_has_mode:
            my_predbat.args["inverter_mode"] = saved_mode
        else:
            my_predbat.args.pop("inverter_mode", None)

    return failed


def test_reading_interval_from_poll_setting(test_name, my_predbat):
    """
    Test refresh_config() takes a GE Cloud inverter's reading interval from the running GE Cloud component (#6471)

    The control-failure monitor waits max(5 minutes, interval + 1 minute) for these inverters. The interval used to be
    parsed from ge_cloud_status_poll_minutes a second time, by rules that disagreed with the component's (5.5 became 5
    while GE Cloud polled every 15), so the monitor could judge a command on readings taken before it and report false
    control failures. Each case gives the component the interval its own parser picks for the setting, and the
    inverter must report that same interval whatever args say.
    """
    failed = False
    print("Test: {}".format(test_name))

    class FakeGECloud:
        """Just the poll interval of a running GECloudDirect"""

        def __init__(self, minutes):
            self.status_poll_seconds = status_poll_seconds_from(minutes, lambda message: None)

    class FakeComponents:
        """A component registry holding at most a gecloud component"""

        def __init__(self, gecloud):
            self.gecloud = gecloud

        def get_component(self, name):
            """The named component, or None when it is not running"""
            return self.gecloud if name == "gecloud" else None

    snapshot = _snapshot_fixture(my_predbat)
    saved_components = my_predbat.components
    # (inverter type, poll setting the component started with, setting now in args, expected interval in seconds)
    cases = [
        ("GEC", None, None, 5 * 60),
        ("GEC", 30, 30, 30 * 60),
        ("GEC", "30", "30", 30 * 60),
        ("GEE", 5, 5, 5 * 60),
        # Values the component rounds up to an allowed interval: the inverter must not read them its own way
        ("GEC", 20, 20, 30 * 60),
        ("GEC", 5.5, 5.5, 10 * 60),
        # Changed in args after the component started: the component still polls at its old interval
        ("GEC", 30, 5, 30 * 60),
        ("GE", 30, 30, None),
    ]
    try:
        for inverter_type, started_with, poll, expected in cases:
            my_predbat.components = FakeComponents(FakeGECloud(started_with))
            my_predbat.args["inverter_type"] = [inverter_type]
            if poll is None:
                my_predbat.args.pop("ge_cloud_status_poll_minutes", None)
            else:
                my_predbat.args["ge_cloud_status_poll_minutes"] = poll
            inv = Inverter(my_predbat, 0, quiet=True)
            if inv.inv_reading_interval_s != expected:
                print("ERROR: {} started with {!r}, args {!r}: inv_reading_interval_s should be {}, got {}".format(inverter_type, started_with, poll, expected, inv.inv_reading_interval_s))
                failed = True

        # What counts is where the battery power is read from: an EMS that GivTCP drives is read every minute, whatever GE
        # Cloud polls at beside it. Any other sensor may be fed by GE Cloud, so it keeps the interval
        my_predbat.components = FakeComponents(FakeGECloud(30))
        my_predbat.args["inverter_type"] = ["GEE"]
        for entity, expected in (("sensor.predbat_givtcp_0_battery_power", None), ("sensor.predbat_gecloud_em1_battery_power", 30 * 60), ("sensor.my_battery_power", 30 * 60), (0, 30 * 60)):
            my_predbat.args["battery_power"] = [entity]
            inv = Inverter(my_predbat, 0, quiet=True)
            if inv.inv_reading_interval_s != expected:
                print("ERROR: battery_power {}: inv_reading_interval_s should be {}, got {}".format(entity, expected, inv.inv_reading_interval_s))
                failed = True
        my_predbat.args.pop("battery_power", None)

        # GE Cloud not running yet: the default interval
        my_predbat.components = FakeComponents(None)
        my_predbat.args["inverter_type"] = ["GEC"]
        my_predbat.args["ge_cloud_status_poll_minutes"] = 30
        inv = Inverter(my_predbat, 0, quiet=True)
        if inv.inv_reading_interval_s != 5 * 60:
            print("ERROR: GE Cloud not running: inv_reading_interval_s should be the 5-minute default, got {}".format(inv.inv_reading_interval_s))
            failed = True

        # A persisted inverter follows the component once it is running, and drops the interval when its type changes
        my_predbat.components = FakeComponents(FakeGECloud(30))
        inv.refresh_config()
        if inv.inv_reading_interval_s != 30 * 60:
            print("ERROR: refresh_config should follow the running component's interval, got {}".format(inv.inv_reading_interval_s))
            failed = True
        # A restart leaves no component for a few seconds: the interval last seen is kept, not the default
        my_predbat.components = FakeComponents(None)
        inv.refresh_config()
        if inv.inv_reading_interval_s != 30 * 60:
            print("ERROR: a component restart should keep the last interval, got {}".format(inv.inv_reading_interval_s))
            failed = True
        my_predbat.args["inverter_type"] = ["GE"]
        inv.refresh_config()
        if inv.inv_reading_interval_s is not None:
            print("ERROR: a GEC inverter changed to GE should drop its reading interval, got {}".format(inv.inv_reading_interval_s))
            failed = True
    finally:
        my_predbat.components = saved_components
        _restore_fixture(my_predbat, snapshot)

    return failed


def test_adjust_battery_target(test_name, ha, inv, dummy_rest, prev_soc, soc, isCharging, isExporting, expect_soc=None, has_inv_time_button_press=False, expect_button_press=False):
    """
    Test the adjust_battery_target function
    """
    failed = False
    if expect_soc is None:
        expect_soc = soc

    print("Test: {}".format(test_name))

    # Non-REST Mode
    inv.rest_data = None
    inv.inv_time_button_press = has_inv_time_button_press
    ha.dummy_items["number.charge_limit"] = prev_soc
    ha.dummy_items["switch.inverter_button"] = "off"
    inv.adjust_battery_target(soc, isCharging=isCharging, isExporting=isExporting)
    if ha.get_state("number.charge_limit") != expect_soc:
        print("ERROR: Charge limit should be {} got {}".format(expect_soc, ha.get_state("number.charge_limit")))
        failed = True

    # Check button was pressed if expected (for Fox inverters)
    button_state = ha.get_state("switch.inverter_button")
    expected_button_state = "on" if expect_button_press else "off"
    if button_state != expected_button_state:
        print("ERROR: Button state should be {} got {}".format(expected_button_state, button_state))
        failed = True

    # adjust_battery_target now always writes charge_limit via entity (write_and_poll_value),
    # regardless of whether REST is configured - there's no REST-specific branch left to exercise
    # separately here (unlike pause_mode/inverter_mode/discharge_target, which remain REST-only).

    return failed


def test_adjust_battery_target_charge_limit_enable(test_name, my_predbat, ha, inv, prev_soc, soc, expect_soc, expect_enable_written):
    """
    Test that adjust_battery_target writes the charge_limit_enable switch when charge_limit_enable is in args.
    """
    failed = False
    print("Test: {}".format(test_name))

    inv.rest_data = None
    inv.inv_time_button_press = False
    ha.dummy_items["number.charge_limit"] = prev_soc
    ha.dummy_items["switch.charge_limit_enable"] = "off"
    my_predbat.args["charge_limit_enable"] = "switch.charge_limit_enable"

    inv.adjust_battery_target(soc, isCharging=True, isExporting=False)

    actual_soc = ha.get_state("number.charge_limit")
    if actual_soc != expect_soc:
        print("ERROR: {}: charge_limit should be {} got {}".format(test_name, expect_soc, actual_soc))
        failed = True

    enable_state = ha.get_state("switch.charge_limit_enable")
    expected_enable_state = "on" if expect_enable_written else "off"
    if enable_state != expected_enable_state:
        print("ERROR: {}: charge_limit_enable should be {} got {}".format(test_name, expected_enable_state, enable_state))
        failed = True

    # Clean up so remaining tests are not affected
    del my_predbat.args["charge_limit_enable"]

    return failed


def test_rest_enable_charge_target(test_name, ha, inv, dummy_rest, enable, expect_commands, queued_rest_states=None, initial_state=None):
    """
    Test rest_enableChargeTarget: verifies the correct REST command is issued and the retry logic works.

    initial_state: the Enable_Charge_Target value already in inv.rest_data before the call.
                   Defaults to the opposite of enable so the guard fires.
    queued_rest_states: list of Enable_Charge_Target values to return on successive runAll calls.
    When None, the dummy_rest.rest_data is pre-set to the expected state so it passes on the first try.
    """
    failed = False
    print("Test: {}".format(test_name))

    inv.rest_api = "dummy"
    inv.rest_data = {}
    inv.rest_data["Control"] = {}
    # Start with the opposite state by default so the guard always fires
    if initial_state is None:
        initial_state = "disable" if enable else "enable"
    inv.rest_data["Control"]["Enable_Charge_Target"] = initial_state

    if queued_rest_states is not None:
        for state in queued_rest_states:
            data = {"Control": {"Enable_Charge_Target": state}}
            dummy_rest.queue_rest_data(data)
    else:
        dummy_rest.rest_data = {"Control": {"Enable_Charge_Target": "enable" if enable else "disable"}}

    run_async(_rest_client(inv, dummy_rest).enable_charge_target(enable))

    rest_commands = dummy_rest.get_commands()
    if json.dumps(expect_commands) != json.dumps(rest_commands):
        print("ERROR: {}: rest commands should be {} got {}".format(test_name, expect_commands, rest_commands))
        failed = True

    dummy_rest.clear_queue()
    return failed


def test_inverter_self_test(test_name, my_predbat):
    """
    Test the inverter self test function.
    """
    failed = 0

    print("**** Running Test: {} ****".format(test_name))
    # Call self test - doesn't really check much as such except the code isn't dead
    dummy_rest = DummyRestAPI()
    my_predbat.args["givtcp_rest"] = "dummy"

    dummy_rest.rest_data = {}
    dummy_rest.rest_data["Control"] = {}
    dummy_rest.rest_data["Control"]["Target_SOC"] = 99
    dummy_rest.rest_data["Control"]["Mode"] = "Eco"
    dummy_rest.rest_data["Control"]["Battery_Power_Reserve"] = 4.0
    dummy_rest.rest_data["Control"]["Battery_Charge_Rate"] = 1100
    dummy_rest.rest_data["Control"]["Battery_Discharge_Rate"] = 1500
    dummy_rest.rest_data["Control"]["Enable_Charge_Schedule"] = "enable"
    dummy_rest.rest_data["Control"]["Enable_Discharge_Schedule"] = "enable"
    dummy_rest.rest_data["Timeslots"] = {}
    dummy_rest.rest_data["Timeslots"]["Charge_start_time_slot_1"] = "00:30:00"
    dummy_rest.rest_data["Timeslots"]["Charge_end_time_slot_1"] = "22:00:00"
    dummy_rest.rest_data["Timeslots"]["Discharge_start_time_slot_1"] = "01:00:00"
    dummy_rest.rest_data["Timeslots"]["Discharge_end_time_slot_1"] = "02:30:00"
    dummy_rest.rest_data["Power"] = {}
    dummy_rest.rest_data["Power"]["Power"] = {}
    dummy_rest.rest_data["Power"]["Power"]["SOC_kWh"] = 1.0
    dummy_rest.rest_data["Power"]["Power"]["Battery_Power"] = 100
    dummy_rest.rest_data["Power"]["Power"]["PV_Power"] = 200
    dummy_rest.rest_data["Power"]["Power"]["Load_Power"] = 300

    inv = Inverter(my_predbat, 0)
    inv.sleep = dummy_sleep
    inv.self_test(my_predbat.minutes_now)
    rest = dummy_rest.get_commands()

    # Battery target/rate/reserve/charge & discharge window/schedule-enable, and now the inverter
    # mode too, all write via entities regardless of REST config, so the self test issues no direct
    # REST commands at all. The remaining direct-REST users (battery/capacity discovery, the #4517
    # discharge-target model check) are reads or are not exercised here - see the "REST exceptions"
    # note in inverter.py's Inverter.__init__.
    expected = []
    if json.dumps(expected) != json.dumps(rest):
        print("ERROR: Self test should be {} got {}".format(expected, rest))
        failed = True
    return failed


def test_inverter_update(
    test_name,
    my_predbat,
    dummy_items,
    expect_charge_start_time,
    expect_charge_end_time,
    expect_charge_enable,
    expect_discharge_start_time,
    expect_discharge_end_time,
    expect_discharge_enable,
    expect_battery_power,
    expect_pv_power,
    expect_load_power,
    expect_soc_kwh,
    soc_percent=False,
    expect_battery_capacity=10.0,
    has_charge_enable_time=True,
    has_discharge_enable_time=True,
):
    failed = False
    print("**** Running Test: {} ****".format(test_name))

    midnight = datetime.strptime("00:00:00", "%H:%M:%S")
    charge_start_time_minutes = (datetime.strptime(expect_charge_start_time, "%H:%M:%S") - midnight).total_seconds() / 60
    charge_end_time_minutes = (datetime.strptime(expect_charge_end_time, "%H:%M:%S") - midnight).total_seconds() / 60
    discharge_start_time_minutes = (datetime.strptime(expect_discharge_start_time, "%H:%M:%S") - midnight).total_seconds() / 60
    discharge_end_time_minutes = (datetime.strptime(expect_discharge_end_time, "%H:%M:%S") - midnight).total_seconds() / 60

    if charge_end_time_minutes < charge_start_time_minutes:
        if charge_end_time_minutes < my_predbat.minutes_now:
            charge_end_time_minutes += 60 * 24
        else:
            charge_start_time_minutes -= 60 * 24

    if discharge_end_time_minutes < discharge_start_time_minutes:
        if discharge_end_time_minutes < my_predbat.minutes_now:
            discharge_end_time_minutes += 60 * 24
        else:
            discharge_start_time_minutes -= 60 * 24

    my_predbat.args["givtcp_rest"] = None
    inv = Inverter(my_predbat, 0)
    inv.sleep = dummy_sleep

    inv.charge_start_time_minutes = -1
    inv.charge_end_time_minutes = -1
    inv.charge_enable_time = False
    inv.discharge_start_time_minutes = -1
    inv.discharge_end_time_minutes = -1
    inv.discharge_enable_time = False
    inv.battery_power = 0
    inv.pv_power = 0
    inv.load_power = 0
    inv.soc_kw = 0
    inv.inv_has_charge_enable_time = has_charge_enable_time
    inv.inv_has_discharge_enable_time = has_discharge_enable_time

    print("Test: Update Inverter")

    dummy_items["select.charge_start_time"] = expect_charge_start_time
    dummy_items["select.charge_end_time"] = expect_charge_end_time
    dummy_items["select.discharge_start_time"] = expect_discharge_start_time
    dummy_items["select.discharge_end_time"] = expect_discharge_end_time
    dummy_items["sensor.battery_power"] = expect_battery_power
    dummy_items["sensor.pv_power"] = expect_pv_power
    dummy_items["sensor.load_power"] = expect_load_power
    dummy_items["switch.scheduled_charge_enable"] = "on" if expect_charge_enable else "off"
    dummy_items["switch.scheduled_discharge_enable"] = "on" if expect_discharge_enable else "off"
    dummy_items["number.discharge_target_soc"] = 4
    dummy_items["sensor.battery_capacity"] = expect_battery_capacity
    dummy_items["sensor.predbat_GE_0_scheduled_discharge_enable"] = "on" if expect_discharge_enable else "off"
    dummy_items["switch.inverter_button"] = "off"
    print("sensor.predbat_GE_0_scheduled_discharge_enable = {}".format(dummy_items["sensor.predbat_GE_0_scheduled_discharge_enable"]))
    if not has_discharge_enable_time:
        dummy_items["switch.scheduled_discharge_enable"] = "n/a"

    if soc_percent:
        dummy_items["sensor.soc_kw"] = -1
        dummy_items["sensor.soc_percent"] = calc_percent_limit(expect_soc_kwh, expect_battery_capacity)
        if "soc_kw" in my_predbat.args:
            del my_predbat.args["soc_kw"]
        my_predbat.args["soc_percent"] = "sensor.soc_percent"
    else:
        dummy_items["sensor.soc_kw"] = expect_soc_kwh
        dummy_items["sensor.soc_percent"] = -1
        my_predbat.args["soc_kw"] = "sensor.soc_kw"
        if "soc_percent" in my_predbat.args:
            del my_predbat.args["soc_percent"]

    inv.update_status(my_predbat.minutes_now)
    if not has_charge_enable_time:
        if charge_start_time_minutes == charge_end_time_minutes:
            expect_charge_enable = False
        else:
            expect_charge_enable = True

    if not has_discharge_enable_time:
        if discharge_start_time_minutes == discharge_end_time_minutes:
            expect_discharge_enable = False
        else:
            expect_discharge_enable = True
        print("Set expect_discharge_enable to {}".format(expect_discharge_enable))

    if not expect_charge_enable:
        charge_start_time_minutes = 0
        charge_end_time_minutes = 0

    if charge_end_time_minutes < my_predbat.minutes_now:
        charge_start_time_minutes += 24 * 60
        charge_end_time_minutes += 24 * 60
    if discharge_end_time_minutes < my_predbat.minutes_now:
        discharge_start_time_minutes += 24 * 60
        discharge_end_time_minutes += 24 * 60

    if inv.charge_start_time_minutes != charge_start_time_minutes:
        print("ERROR: Charge start time should be {} got {} ({})".format(charge_start_time_minutes, inv.charge_start_time_minutes, dummy_items["select.charge_start_time"]))
        failed = True
    if inv.charge_end_time_minutes != charge_end_time_minutes:
        print("ERROR: Charge end time should be {} got {}".format(charge_end_time_minutes, inv.charge_end_time_minutes))
        failed = True
    if inv.charge_enable_time != expect_charge_enable:
        print("ERROR: Charge enable should be {} got {}".format(expect_charge_enable, inv.charge_enable_time))
        failed = True
    if inv.discharge_start_time_minutes != discharge_start_time_minutes:
        print("ERROR: Discharge start time should be {} got {}".format(discharge_start_time_minutes, inv.discharge_start_time_minutes))
        failed = True
    if inv.discharge_end_time_minutes != discharge_end_time_minutes:
        print("ERROR: Discharge end time should be {} got {}".format(discharge_end_time_minutes, inv.discharge_end_time_minutes))
        failed = True
    if inv.discharge_enable_time != expect_discharge_enable:
        print("ERROR: Discharge enable should be {} got {}".format(expect_discharge_enable, inv.discharge_enable_time))
        failed = True
    if inv.battery_power != expect_battery_power:
        print("ERROR: Battery power should be {} got {}".format(expect_battery_power, inv.battery_power))
        failed = True
    if inv.pv_power != expect_pv_power:
        print("ERROR: PV power should be {} got {}".format(expect_pv_power, inv.pv_power))
        failed = True
    if inv.load_power != expect_load_power:
        print("ERROR: Load power should be {} got {}".format(expect_load_power, inv.load_power))
        failed = True
    if inv.soc_kw != expect_soc_kwh:
        print("ERROR: SOC kWh should be {} got {}".format(expect_soc_kwh, inv.soc_kw))
        failed = True

    # REST Mode

    dummy_rest = DummyRestAPI()
    my_predbat.args["givtcp_rest"] = "dummy"

    dummy_rest.rest_data = {}
    dummy_rest.rest_data["Control"] = {}
    dummy_rest.rest_data["Control"]["Target_SOC"] = 99
    dummy_rest.rest_data["Control"]["Mode"] = "Eco"
    dummy_rest.rest_data["Control"]["Battery_Power_Reserve"] = 4.0
    dummy_rest.rest_data["Control"]["Battery_Charge_Rate"] = 1100
    dummy_rest.rest_data["Control"]["Battery_Discharge_Rate"] = 1500
    dummy_rest.rest_data["Control"]["Enable_Charge_Schedule"] = "enable" if expect_charge_enable else "disable"
    dummy_rest.rest_data["Control"]["Enable_Discharge_Schedule"] = "enable" if expect_discharge_enable else "disable"
    dummy_rest.rest_data["Timeslots"] = {}
    dummy_rest.rest_data["Timeslots"]["Charge_start_time_slot_1"] = expect_charge_start_time
    dummy_rest.rest_data["Timeslots"]["Charge_end_time_slot_1"] = expect_charge_end_time
    dummy_rest.rest_data["Timeslots"]["Discharge_start_time_slot_1"] = expect_discharge_start_time
    dummy_rest.rest_data["Timeslots"]["Discharge_end_time_slot_1"] = expect_discharge_end_time
    dummy_rest.rest_data["Power"] = {}
    dummy_rest.rest_data["Power"]["Power"] = {}
    dummy_rest.rest_data["Power"]["Power"]["SOC_kWh"] = expect_soc_kwh
    dummy_rest.rest_data["Power"]["Power"]["Battery_Power"] = expect_battery_power
    dummy_rest.rest_data["Power"]["Power"]["PV_Power"] = expect_pv_power
    dummy_rest.rest_data["Power"]["Power"]["Load_Power"] = expect_load_power
    # Calculate Grid_Power from energy balance: Grid = Load - PV - Battery
    dummy_rest.rest_data["Power"]["Power"]["Grid_Power"] = expect_load_power - expect_pv_power - expect_battery_power
    dummy_rest.rest_data["Invertor_Details"] = {}
    dummy_rest.rest_data["Invertor_Details"]["Battery_Capacity_kWh"] = expect_battery_capacity
    dummy_rest.rest_data["raw"] = {}
    dummy_rest.rest_data["raw"]["invertor"] = {}
    dummy_rest.rest_data["raw"]["invertor"]["discharge_target_soc_1"] = 4
    # sensor.soc_kw is deliberately left as whatever the entity-mode block above set it to:
    # update_status() now reads SoC/power/window state from entities even when REST is configured
    # (only battery/capacity discovery in __init__ still comes from REST), so it must match here too.
    dummy_items["sensor.battery_capacity"] = -1

    inv = Inverter(my_predbat, 0)
    inv.sleep = dummy_sleep

    print("Test: Update Inverter - REST")
    inv.update_status(my_predbat.minutes_now)

    if inv.charge_start_time_minutes != charge_start_time_minutes:
        print("ERROR: Charge start time should be {} got {} ({})".format(charge_start_time_minutes, inv.charge_start_time_minutes, dummy_items["select.charge_start_time"]))
        failed = True
    if inv.charge_end_time_minutes != charge_end_time_minutes:
        print("ERROR: Charge end time should be {} got {}".format(charge_end_time_minutes, inv.charge_end_time_minutes))
        failed = True
    if inv.charge_enable_time != expect_charge_enable:
        print("ERROR: Charge enable should be {} got {}".format(expect_charge_enable, inv.charge_enable_time))
        failed = True
    if inv.discharge_start_time_minutes != discharge_start_time_minutes:
        print("ERROR: Discharge start time should be {} got {}".format(discharge_start_time_minutes, inv.discharge_start_time_minutes))
        failed = True
    if inv.discharge_end_time_minutes != discharge_end_time_minutes:
        print("ERROR: Discharge end time should be {} got {}".format(discharge_end_time_minutes, inv.discharge_end_time_minutes))
        failed = True
    if inv.discharge_enable_time != expect_discharge_enable:
        print("ERROR: Discharge enable should be {} got {}".format(expect_discharge_enable, inv.discharge_enable_time))
        failed = True
    if inv.battery_power != expect_battery_power:
        print("ERROR: Battery power should be {} got {}".format(expect_battery_power, inv.battery_power))
        failed = True
    if inv.pv_power != expect_pv_power:
        print("ERROR: PV power should be {} got {}".format(expect_pv_power, inv.pv_power))
        failed = True
    if inv.load_power != expect_load_power:
        print("ERROR: Load power should be {} got {}".format(expect_load_power, inv.load_power))
        failed = True
    if inv.soc_kw != expect_soc_kwh:
        print("ERROR: SOC kWh should be {} got {}".format(expect_soc_kwh, inv.soc_kw))
        failed = True
    if inv.soc_max != expect_battery_capacity:
        print("ERROR: SOC Max should be {} got {}".format(expect_battery_capacity, inv.soc_max))
        failed = True

    my_predbat.args["soc_kw"] = "sensor.soc_kw"

    return failed


def test_auto_restart(test_name, my_predbat, ha, inv, dummy_items, service, expected, active=False, set_system_notify=None, expect_notify=False):
    print("**** Running Test: {} ****".format(test_name))
    failed = 0
    prev_service_store_enable = ha.service_store_enable
    ha.service_store_enable = True
    ha.service_store = []
    my_predbat.restart_active = active

    my_predbat.args["auto_restart"] = service

    # Set notification config if specified
    if set_system_notify is not None:
        my_predbat.expose_config("set_system_notify", set_system_notify, quiet=True)

    failed = 1 if not active else 0
    try:
        inv.auto_restart("Crashed")
    except Exception as e:
        failed = 0
        if str(e) != "Auto-restart triggered":
            print("ERROR: Auto-restart should be triggered got {}".format(e))
            failed = 1

    result = ha.get_service_store()

    # Check for notification if expected
    notify_found = False
    for call in result:
        if call[0].startswith("notify"):
            notify_found = True
            break

    if expect_notify and not notify_found:
        print("ERROR: Expected notification but none was sent")
        failed = 1
    elif not expect_notify and notify_found:
        print("ERROR: Did not expect notification but one was sent")
        failed = 1

    # Filter out notifications when checking expected service calls
    result_filtered = [call for call in result if not call[0].startswith("notify")]

    if json.dumps(expected) != json.dumps(result_filtered):
        print("ERROR: Auto-restart service should be {} got {}".format(expected, result_filtered))
        failed = 1
    ha.service_store_enable = prev_service_store_enable
    return failed


def test_call_adjust_charge_immediate(test_name, my_predbat, ha, inv, dummy_items, soc, repeat=False, freeze=False, clear=False, stop_discharge=False, charge_start_time="00:00:00", charge_end_time="23:55:00", no_freeze=False):
    """
    Tests;
        def adjust_charge_immediate(self, target_soc, freeze=False)
    """
    failed = False
    ha.service_store_enable = True
    if clear:
        ha.service_store = []
        # Also drop the charge-domain dedup memory so this call is judged fresh rather than against
        # whatever the previous sub-test happened to send - mirrors the discharge-domain reset in
        # test_call_adjust_export_immediate(), and is needed now the freeze fallback collapses onto
        # the same charge_stop call other sub-tests make (batpred#4424/#4432).
        my_predbat.last_service_hash.pop(inv.service_hash_key("charge"), None)

    print("**** Running Test: {} ****".format(test_name))

    my_predbat.args["charge_start_service"] = "charge_start"
    my_predbat.args["charge_stop_service"] = "charge_stop"
    if not no_freeze:
        my_predbat.args["charge_freeze_service"] = "charge_freeze"
    else:
        my_predbat.args["charge_freeze_service"] = None
    my_predbat.args["discharge_start_service"] = "discharge_start"
    my_predbat.args["discharge_stop_service"] = "discharge_stop"
    my_predbat.args["discharge_freeze_service"] = "discharge_freeze"
    my_predbat.args["charge_rate"] = "number.charge_rate"
    my_predbat.args["device_id"] = "DID0"
    if "charge_rate_percent" in my_predbat.args:
        del my_predbat.args["charge_rate_percent"]

    dummy_items["select.charge_start_time"] = charge_start_time
    dummy_items["select.charge_end_time"] = charge_end_time
    dummy_items["number.charge_rate"] = 1101

    power = 1101

    inv.adjust_charge_immediate(soc, freeze=freeze)
    result = ha.get_service_store()
    expected = []

    if repeat:
        pass
    elif freeze:
        if stop_discharge:
            expected.append(["discharge_stop", {"device_id": "DID0"}])
        if no_freeze:
            # An explicit freeze with no charge_freeze_service configured must fall back to a plain
            # charge stop, never a real charge_start_service (batpred#4424/#4432)
            expected.append(["charge_stop", {"device_id": "DID0"}])
        else:
            expected.append(["charge_freeze", {"device_id": "DID0", "target_soc": int(soc), "power": power}])
    elif soc == inv.soc_percent:
        if stop_discharge:
            expected.append(["discharge_stop", {"device_id": "DID0"}])
        # Reaching the target without an explicit freeze request keeps its existing behaviour
        expected.append(["charge_freeze" if not no_freeze else "charge_start", {"device_id": "DID0", "target_soc": int(soc), "power": power}])
    elif soc > 0 and (inv.has_target_soc or soc > inv.soc_percent):
        if stop_discharge:
            expected.append(["discharge_stop", {"device_id": "DID0"}])
        expected.append(["charge_start", {"device_id": "DID0", "target_soc": int(soc), "power": power}])
    else:
        expected.append(["charge_stop", {"device_id": "DID0"}])
    if json.dumps(expected) != json.dumps(result):
        print("ERROR: Adjust charge immediate - charge service should be {} got {}".format(expected, result))
        failed = True

    ha.service_store_enable = False
    return failed


def test_charge_target_overshoot_hold(my_predbat, ha, inv, dummy_items):
    """
    An overshot software charge target should hold, preserving native targets and stop fallbacks.
    At a 100% target a rounded 100% SoC (99.5% reads 100) keeps charging rather than freezing (#6501).
    """
    failed = False
    original_args = dict(my_predbat.args)
    original_soc = inv.soc_percent
    original_native_target = inv.inv_has_target_soc
    original_solis_control = inv.inv_has_solis_energy_control
    original_rate = dummy_items["number.charge_rate"]
    # name, native target SoC, soc_percent, target, explicit freeze, freeze service configured, expected service
    cases = [
        ("software_overshoot", False, 22, 20, False, True, "charge_freeze"),
        ("software_overshoot_without_freeze", False, 22, 20, False, False, "charge_stop"),
        ("native_overshoot", True, 22, 20, False, True, "charge_start"),
        ("native_overshoot_without_freeze", True, 22, 20, False, False, "charge_start"),
        ("software_at_target", False, 22, 22, False, True, "charge_freeze"),
        ("software_at_target_without_freeze", False, 22, 22, False, False, "charge_start"),
        ("software_below_target", False, 22, 25, False, True, "charge_start"),
        ("explicit_freeze", False, 22, 20, True, True, "charge_freeze"),
        ("explicit_freeze_without_service", False, 22, 20, True, False, "charge_stop"),
        ("charge_ended", False, 22, 0, False, True, "charge_stop"),
        ("native_100_at_100", True, 100, 100, False, True, "charge_start"),
        ("software_100_at_100", False, 100, 100, False, True, "charge_start"),
        ("software_100_at_100_without_freeze", False, 100, 100, False, False, "charge_start"),
        ("explicit_freeze_at_100", False, 100, 100, True, True, "charge_freeze"),
        ("native_99_at_99", True, 99, 99, False, True, "charge_freeze"),
    ]
    try:
        my_predbat.args.update({"charge_start_service": "charge_start", "charge_stop_service": "charge_stop", "discharge_stop_service": "discharge_stop", "charge_rate": "number.charge_rate", "device_id": "DID0"})
        my_predbat.args.pop("charge_rate_percent", None)
        dummy_items["number.charge_rate"] = 1101
        inv.inv_has_solis_energy_control = False
        ha.service_store_enable = True
        for name, native_target, soc_percent, target, freeze, has_freeze, expected_service in cases:
            print("**** Running Test: charge_target_{} ****".format(name))
            inv.soc_percent = soc_percent
            inv.inv_has_target_soc = native_target
            my_predbat.args["charge_freeze_service"] = "charge_freeze" if has_freeze else None
            my_predbat.last_service_hash.pop(inv.service_hash_key("charge"), None)
            my_predbat.last_service_hash.pop(inv.service_hash_key("discharge"), None)
            ha.service_store = []
            inv.adjust_charge_immediate(target, freeze=freeze)
            expected = []
            if target > 0:
                expected.append(["discharge_stop", {"device_id": "DID0"}])
            data = {"device_id": "DID0"}
            if expected_service != "charge_stop":
                data.update({"target_soc": target, "power": 1101})
            expected.append([expected_service, data])
            result = ha.get_service_store()
            if result != expected:
                print("ERROR: charge target {} expected {} got {}".format(name, expected, result))
                failed = True
            # Repeating the same hold must not issue another mode or power command.
            ha.service_store = []
            inv.adjust_charge_immediate(target, freeze=freeze)
            result = ha.get_service_store()
            if result:
                print("ERROR: charge target {} repeated commands {}".format(name, result))
                failed = True

        # #6501: SoC crossing 99.5% (rounded 99 -> 100) at a 100% target must not switch the charge to a freeze
        my_predbat.args["charge_freeze_service"] = "charge_freeze"
        for native_target in [True, False]:
            print("**** Running Test: charge_target_100_rounding_crossing native={} ****".format(native_target))
            inv.inv_has_target_soc = native_target
            my_predbat.last_service_hash.pop(inv.service_hash_key("charge"), None)
            my_predbat.last_service_hash.pop(inv.service_hash_key("discharge"), None)
            inv.soc_percent = 99
            inv.adjust_charge_immediate(100)
            ha.service_store = []
            inv.soc_percent = 100
            inv.adjust_charge_immediate(100)
            result = ha.get_service_store()
            if result:
                print("ERROR: charge target 100 crossing native={} sent {}".format(native_target, result))
                failed = True
    finally:
        my_predbat.args = original_args
        inv.soc_percent = original_soc
        inv.inv_has_target_soc = original_native_target
        inv.inv_has_solis_energy_control = original_solis_control
        dummy_items["number.charge_rate"] = original_rate
        ha.service_store_enable = False
        my_predbat.last_service_hash.pop(inv.service_hash_key("charge"), None)
        my_predbat.last_service_hash.pop(inv.service_hash_key("discharge"), None)
    return failed


def test_call_adjust_export_immediate(test_name, my_predbat, ha, inv, dummy_items, soc, repeat=False, freeze=False, clear=False, charge_stop=False, discharge_start_time="00:00:00", discharge_end_time="23:55:00", no_freeze=False):
    """
    Tests;
        def adjust_export_immediate(self, target_soc, freeze=False)
    """
    failed = False
    ha.service_store_enable = True
    if clear:
        ha.service_store = []
        # Also drop discharge-domain dedup memory so this call is judged fresh rather than
        # against whatever the previous sub-test happened to send - needed now that several
        # target_soc values collapse onto the same discharge_stop call (batpred#4464 fix).
        my_predbat.last_service_hash.pop(inv.service_hash_key("discharge"), None)

    print("**** Running Test: {} ****".format(test_name))

    my_predbat.args["charge_start_service"] = "charge_start"
    my_predbat.args["charge_stop_service"] = "charge_stop"
    my_predbat.args["charge_freeze_service"] = "charge_freeze"
    my_predbat.args["discharge_start_service"] = "discharge_start"
    my_predbat.args["discharge_stop_service"] = "discharge_stop"
    if not no_freeze:
        my_predbat.args["discharge_freeze_service"] = "discharge_freeze"
    else:
        my_predbat.args["discharge_freeze_service"] = None
    my_predbat.args["device_id"] = "DID0"
    my_predbat.args["discharge_rate"] = "number.discharge_rate"
    if "discharge_rate_percent" in my_predbat.args:
        del my_predbat.args["discharge_rate_percent"]

    dummy_items["select.discharge_start_time"] = discharge_start_time
    dummy_items["select.discharge_end_time"] = discharge_end_time
    dummy_items["number.discharge_rate"] = 1802

    power = 1802

    inv.adjust_export_immediate(soc, freeze=freeze)
    result = ha.get_service_store()
    expected = []

    if repeat:
        pass
    elif freeze:
        if charge_stop:
            expected.append(["charge_stop", {"device_id": "DID0"}])
        if no_freeze:
            # An explicit freeze with no discharge_freeze_service configured must fall back to a
            # plain discharge stop, never a real discharge_start_service (batpred#4424/#4432)
            expected.append(["discharge_stop", {"device_id": "DID0"}])
        else:
            expected.append(["discharge_freeze", {"device_id": "DID0", "target_soc": int(soc), "power": power}])
    elif soc < inv.soc_percent:
        if charge_stop:
            expected.append(["charge_stop", {"device_id": "DID0"}])
        expected.append(["discharge_start", {"device_id": "DID0", "target_soc": int(soc), "power": power}])
    else:
        # soc >= inv.soc_percent (including exact equality - target reached, nothing left to
        # discharge, not a deliberate freeze - batpred#4464)
        if charge_stop:
            expected.append(["charge_stop", {"device_id": "DID0"}])
        else:
            expected.append(["discharge_stop", {"device_id": "DID0"}])
    if json.dumps(expected) != json.dumps(result):
        print("ERROR: Adjust export immediate - discharge service should be {} got {}".format(expected, result))
        failed = True

    ha.service_store_enable = False
    return failed


def test_press_and_poll_button_side_scoping(my_predbat, inv):
    """
    Tests;
        def press_and_poll_button(self, side="both")

    Covers GitHub issue #2328: with separate charge_update_button/discharge_update_button
    entities configured (rather than a single combined button), pressing one side must not also
    press the other - the reporter's log showed both buttons pressed together even when only one
    side had anything to update, and on hardware that counts button presses towards flash/EEPROM
    wear this doubles the unnecessary writes. Bypasses the real button-press-and-poll mechanism
    (its retry/timestamp-polling behaviour is a separate concern from the side-scoping this test
    checks) by recording which entity_id(s) press_and_poll_button() actually tries to press.
    """
    failed = False
    print("**** Running Test: press_and_poll_button_side_scoping ****")

    pressed = []

    def fake_press(entity_id):
        pressed.append(entity_id)
        return True

    # my_predbat/inv are shared across the whole test run - save everything this test touches so
    # it can be restored exactly, rather than leaking a changed/missing arg or method into later
    # tests (e.g. test_force_export_unchanged_times_HM_format relies on schedule_write_button
    # already being set from run_inverter_tests' own setup).
    unset = object()
    real_press_single_button_and_poll = inv._press_single_button_and_poll
    saved_args = {key: my_predbat.args.get(key, unset) for key in ("charge_update_button", "discharge_update_button", "charge_discharge_update_button", "schedule_write_button")}

    try:
        inv._press_single_button_and_poll = fake_press

        my_predbat.args["charge_update_button"] = "button.charge_update"
        my_predbat.args["discharge_update_button"] = "button.discharge_update"
        for key in ("charge_discharge_update_button", "schedule_write_button"):
            if key in my_predbat.args:
                del my_predbat.args[key]

        cases = [
            ("charge", ["button.charge_update"]),
            ("discharge", ["button.discharge_update"]),
            ("both", ["button.charge_update", "button.discharge_update"]),
        ]
        for side, expected in cases:
            pressed.clear()
            inv.press_and_poll_button(side=side)
            if sorted(pressed) != sorted(expected):
                print(f"ERROR: press_and_poll_button(side='{side}') pressed {pressed}, expected {expected}")
                failed = True
            else:
                print(f"  PASS: side='{side}' pressed only {pressed}")

        # Default (no side given) must still press both, for any caller that hasn't been updated
        pressed.clear()
        inv.press_and_poll_button()
        if sorted(pressed) != sorted(["button.charge_update", "button.discharge_update"]):
            print(f"ERROR: press_and_poll_button() with no side should press both, got {pressed}")
            failed = True
        else:
            print("  PASS: default side='both' pressed both")
    finally:
        inv._press_single_button_and_poll = real_press_single_button_and_poll
        for key, value in saved_args.items():
            if value is unset:
                my_predbat.args.pop(key, None)
            else:
                my_predbat.args[key] = value

    if not failed:
        print("PASS: All press_and_poll_button side scoping tests passed")

    return failed


def test_call_service_template(test_name, my_predbat, inv, service_name="test", domain="charge", data=None, extra_data=None, clear=True, repeat=False, service_template=None, expected_result=None, twice=True):
    """
    tests
        def call_service_template(self, service, data, domain="charge", extra_data={})
    """
    if extra_data is None:
        extra_data = {}
    if data is None:
        data = {}
    failed = False

    print("**** Running Test: {} ****".format(test_name))

    ha = my_predbat.ha_interface
    ha.service_store_enable = True
    service_call = service_name + "_service"

    if service_template:
        my_predbat.args[service_name] = service_template
    else:
        my_predbat.args[service_name] = service_call

    if clear:
        my_predbat.last_service_hash = {}

    inv.call_service_template(service_name, data, domain=domain, extra_data=extra_data)
    if repeat:
        expected = []
    else:
        expected = [[service_call, data]] if (expected_result is None) else expected_result

    result = ha.get_service_store()
    if json.dumps(expected) != json.dumps(result):
        print("ERROR: {} service should be {} got {} - 1".format(service_name, json.dumps(expected), json.dumps(result)))
        failed = True

    if twice:
        inv.call_service_template(service_name, data, domain=domain, extra_data=extra_data)
        expected = []
        result = ha.get_service_store()
        if json.dumps(expected) != json.dumps(result):
            print("ERROR: {} service should be {} got {} - 2".format(service_name, expected, result))
            failed = True

    ha.service_store_enable = False
    return failed


def test_call_service_template_retry(test_name, my_predbat, inv):
    """A service call the HA layer rejects must be retried next cycle, not deduplicated away (#4876).

    call_service_template() used to record the dedup hash before making the calls, and discard each
    call's result. A service that silently failed was therefore treated as done, and every later
    cycle with the same target logged "Skipped service ... as it was previously called" - so Predbat
    believed it had set a control it had not. In #4876 that left a Deye sitting in its idle program
    while predbat.status read Charging, until the identical call was re-sent by hand.

    Note this is about the service call being *accepted*, not about the inverter's state: reading a
    value back cannot settle it when the integration caches writes asynchronously.
    """
    failed = False
    print("**** Running Test: {} ****".format(test_name))

    ha = my_predbat.ha_interface
    ha.service_store_enable = True
    service_call = "retry_test_service"
    my_predbat.args["retry_test"] = service_call
    data = {"test": "data"}

    try:
        print("Test: a rejected call is retried on the next cycle")
        my_predbat.last_service_hash = {}
        ha.service_store_fail = {service_call}
        inv.call_service_template("retry_test", data, domain="charge")
        if not ha.get_service_store():
            print("ERROR: the first call was never dispatched")
            failed = True
        if inv.service_hash_key("charge") in my_predbat.last_service_hash:
            print("ERROR: a rejected call was recorded as done - the next cycle will skip it")
            failed = True
        inv.call_service_template("retry_test", data, domain="charge")
        if not ha.get_service_store():
            print("ERROR: the call was not retried after being rejected - this is the #4876 hang")
            failed = True

        print("Test: once accepted, an identical call is deduplicated as before")
        ha.service_store_fail = set()
        my_predbat.last_service_hash = {}
        inv.call_service_template("retry_test", data, domain="charge")
        if not ha.get_service_store():
            print("ERROR: the accepted call was never dispatched")
            failed = True
        inv.call_service_template("retry_test", data, domain="charge")
        if ha.get_service_store():
            print("ERROR: an accepted call was repeated - the dedup is meant to survive this fix")
            failed = True

        print("Test: a later rejection drops the earlier record rather than leaving it stale")
        ha.service_store_fail = {service_call}
        inv.call_service_template("retry_test", {"test": "other"}, domain="charge")
        if inv.service_hash_key("charge") in my_predbat.last_service_hash:
            print("ERROR: the hash from the previous accepted call survived a rejection")
            failed = True
    finally:
        ha.service_store_fail = set()
        # Drain anything this test dispatched, or the next test in the module sees it as its own.
        ha.get_service_store()
        ha.service_store_enable = False
        my_predbat.last_service_hash = {}

    return failed


def test_call_service_template_per_inverter(test_name, my_predbat, inv):
    """Each inverter's "previously called" record is its own, not shared with the other inverters (#5627).

    The record used to be kept per domain on the shared Predbat object, so each inverter was judged
    against whatever the previous inverter had just sent. Two inverters needing different calls
    overwrote each other's record and both were re-sent every cycle, and a stop already sent by one
    inverter made another inverter's identical stop be skipped, leaving it force charging.
    """
    failed = False
    print("**** Running Test: {} ****".format(test_name))

    ha = my_predbat.ha_interface
    ha.service_store_enable = True
    # A second inverter on the same Predbat; call_service_template() only reads its id, base and log
    inv1 = copy.copy(inv)
    inv1.id = 1
    saved_args = {key: my_predbat.args.get(key) for key in ["charge_start_service", "charge_freeze_service", "charge_stop_service"]}
    my_predbat.args.update({"charge_start_service": "charge_start", "charge_freeze_service": "charge_freeze", "charge_stop_service": "charge_stop"})
    data_start = {"device_id": "", "target_soc": 100, "power": 2500}
    data_freeze = {"device_id": "", "target_soc": 100, "power": 375}
    data_stop = {"device_id": ""}

    try:
        print("Test: inverters needing different calls are not re-sent every cycle")
        my_predbat.last_service_hash = {}
        ha.get_service_store()
        for cycle in range(3):
            inv.call_service_template("charge_start_service", data_start, domain="charge")
            inv1.call_service_template("charge_freeze_service", data_freeze, domain="charge")
            result = ha.get_service_store()
            expected = [["charge_start", data_start], ["charge_freeze", data_freeze]] if cycle == 0 else []
            if result != expected:
                print("ERROR: cycle {} expected {} got {}".format(cycle, expected, result))
                failed = True

        print("Test: a stop already sent by another inverter does not skip this inverter's stop")
        my_predbat.last_service_hash = {}
        ha.get_service_store()
        inv.call_service_template("charge_start_service", data_start, domain="charge")
        inv1.call_service_template("charge_stop_service", data_stop, domain="charge")
        ha.get_service_store()
        inv.call_service_template("charge_stop_service", data_stop, domain="charge")
        result = ha.get_service_store()
        if result != [["charge_stop", data_stop]]:
            print("ERROR: inverter 0's stop was not sent after inverter 1 stopped - it is left force charging, got {}".format(result))
            failed = True
        # Once sent, inverter 0's own repeat of the stop is still deduplicated
        inv.call_service_template("charge_stop_service", data_stop, domain="charge")
        result = ha.get_service_store()
        if result:
            print("ERROR: inverter 0's repeated stop was re-sent, got {}".format(result))
            failed = True
    finally:
        ha.get_service_store()
        ha.service_store_enable = False
        my_predbat.last_service_hash = {}
        for key, value in saved_args.items():
            if value is None:
                my_predbat.args.pop(key, None)
            else:
                my_predbat.args[key] = value

    return failed


def test_charge_window_none_illegal_time(test_name, my_predbat, dummy_items):
    """
    Test charge window handling when time is illegal (e.g., 'unknown')
    This should result in None after time_string_to_stamp and trigger safe defaults
    """
    failed = False
    print(f"**** Running Test: {test_name} ****")

    inv = Inverter(my_predbat, 0)
    inv.sleep = dummy_sleep
    inv.inv_has_charge_enable_time = True

    # Set illegal time value that will cause time_string_to_stamp to return None
    dummy_items["select.charge_start_time"] = "unknown"
    dummy_items["select.charge_end_time"] = "unknown"
    dummy_items["switch.scheduled_charge_enable"] = "on"

    inv.update_status(my_predbat.minutes_now)

    # Should set safe defaults
    if inv.charge_enable_time is not False:
        print(f"ERROR: {test_name} - charge_enable_time should be False, got {inv.charge_enable_time}")
        failed = True
    if inv.charge_start_time_minutes != my_predbat.forecast_minutes:
        print(f"ERROR: {test_name} - charge_start_time_minutes should be {my_predbat.forecast_minutes}, got {inv.charge_start_time_minutes}")
        failed = True
    if inv.charge_end_time_minutes != my_predbat.forecast_minutes:
        print(f"ERROR: {test_name} - charge_end_time_minutes should be {my_predbat.forecast_minutes}, got {inv.charge_end_time_minutes}")
        failed = True
    if inv.track_charge_start != "00:00:00":
        print(f"ERROR: {test_name} - track_charge_start should be '00:00:00', got {inv.track_charge_start}")
        failed = True
    if inv.track_charge_end != "00:00:00":
        print(f"ERROR: {test_name} - track_charge_end should be '00:00:00', got {inv.track_charge_end}")
        failed = True

    return failed


def test_battery_power_validity(test_name, my_predbat, dummy_items):
    """
    update_status() records whether battery_power was actually read: a number (or numeric string)
    is valid, an unavailable sensor or an unconfigured one is not - and both still read as 0W, as
    before, so nothing else that uses battery_power changes.
    """
    failed = False
    print(f"**** Running Test: {test_name} ****")

    saved_state = dummy_items.get("sensor.battery_power")
    saved_arg = my_predbat.args.get("battery_power")
    try:
        inv = Inverter(my_predbat, 0)
        inv.sleep = dummy_sleep
        if inv.battery_power_valid is not False or inv.requested_charge_w is not None or inv.requested_discharge_w is not None:
            print(f"ERROR: {test_name} - a new inverter should start with no valid power and no requested rates")
            failed = True

        for state, expect_power, expect_valid in ((1500.0, 1500.0, True), ("-750", -750.0, True), ("unavailable", 0.0, False), ("unknown", 0.0, False), (None, 0.0, False)):
            dummy_items["sensor.battery_power"] = state
            inv.update_status(my_predbat.minutes_now, quiet=True)
            if inv.battery_power != expect_power or inv.battery_power_valid is not expect_valid:
                print(f"ERROR: {test_name} - state {state!r}: battery_power {inv.battery_power} valid {inv.battery_power_valid}, expected {expect_power} {expect_valid}")
                failed = True

        dummy_items["sensor.battery_power"] = 1500.0
        my_predbat.args.pop("battery_power", None)
        inv.update_status(my_predbat.minutes_now, quiet=True)
        if inv.battery_power != 0.0 or inv.battery_power_valid is not False:
            print(f"ERROR: {test_name} - unconfigured battery_power: {inv.battery_power} valid {inv.battery_power_valid}, expected 0.0 False")
            failed = True
    finally:
        dummy_items["sensor.battery_power"] = saved_state
        if saved_arg is None:
            my_predbat.args.pop("battery_power", None)
        else:
            my_predbat.args["battery_power"] = saved_arg

    return failed


def test_charge_window_none_value(test_name, my_predbat, dummy_items):
    """
    Test charge window handling when value is None from get_arg returning None
    This happens when the entity exists but returns None
    """
    failed = False
    print(f"**** Running Test: {test_name} ****")

    inv = Inverter(my_predbat, 0)
    inv.sleep = dummy_sleep
    inv.inv_has_charge_enable_time = True
    inv.rest_api = None

    # Set entities to return None (entity exists but value is None)
    dummy_items["select.charge_start_time"] = None
    dummy_items["select.charge_end_time"] = None
    dummy_items["switch.scheduled_charge_enable"] = "on"

    inv.update_status(my_predbat.minutes_now)

    # Should set safe defaults
    if inv.charge_enable_time is not False:
        print(f"ERROR: {test_name} - charge_enable_time should be False, got {inv.charge_enable_time}")
        failed = True
    if inv.charge_start_time_minutes != my_predbat.forecast_minutes:
        print(f"ERROR: {test_name} - charge_start_time_minutes should be {my_predbat.forecast_minutes}, got {inv.charge_start_time_minutes}")
        failed = True
    if inv.charge_end_time_minutes != my_predbat.forecast_minutes:
        print(f"ERROR: {test_name} - charge_end_time_minutes should be {my_predbat.forecast_minutes}, got {inv.charge_end_time_minutes}")
        failed = True
    if inv.track_charge_start != "00:00:00":
        print(f"ERROR: {test_name} - track_charge_start should be '00:00:00', got {inv.track_charge_start}")
        failed = True
    if inv.track_charge_end != "00:00:00":
        print(f"ERROR: {test_name} - track_charge_end should be '00:00:00', got {inv.track_charge_end}")
        failed = True

    return failed


def test_charge_window_no_source_configured(test_name, my_predbat, dummy_items):
    """
    Test charge window handling when neither a REST API (givtcp_rest) nor a charge_start_time/
    charge_end_time config source is configured at all (issue #4179 / PR #4288 review). This is a
    permanent setup gap, not a transient one, so update_status() should raise a clear, informative
    ValueError (unlike the original bare `raise ValueError` with no message) rather than silently
    retrying forever on a config gap that will never close itself - maintainer call on #4288.
    """
    failed = False
    print(f"**** Running Test: {test_name} ****")

    inv = Inverter(my_predbat, 0)
    inv.sleep = dummy_sleep
    inv.inv_has_charge_enable_time = True
    inv.rest_api = None
    inv.rest_data = None

    # Remove charge_start_time/charge_end_time from config entirely, so neither the REST nor the
    # config-arg branch can produce a value
    original_charge_start_time = my_predbat.args.pop("charge_start_time", None)
    original_charge_end_time = my_predbat.args.pop("charge_end_time", None)
    dummy_items["switch.scheduled_charge_enable"] = "on"

    try:
        inv.update_status(my_predbat.minutes_now)
        print(f"ERROR: {test_name} - update_status should raise ValueError when no charge window source is configured at all")
        failed = True
    except ValueError as e:
        if "no source is configured" not in str(e):
            print(f"ERROR: {test_name} - ValueError message should explain the cause, got: {e}")
            failed = True
        if "Error: Inverter" not in my_predbat.current_status:
            print(f"ERROR: {test_name} - current_status should reflect the error, got: {my_predbat.current_status}")
            failed = True
    finally:
        # Restore config so this doesn't affect later tests
        if original_charge_start_time is not None:
            my_predbat.args["charge_start_time"] = original_charge_start_time
        if original_charge_end_time is not None:
            my_predbat.args["charge_end_time"] = original_charge_end_time

    return failed


def test_charge_window_rest_configured_but_no_data_yet(test_name, my_predbat, dummy_items):
    """
    Test charge window handling when a REST API (givtcp_rest) *is* configured but rest_data hasn't
    successfully returned anything yet this cycle (issue #4179's actual production trigger -
    GivEnergy cloud "no devices" or a fresh start before the first poll). Unlike the "nothing
    configured at all" case above, this is genuinely transient - the data source is legitimate, it
    just hasn't produced a value yet - so it should fall through to the same safe-defaults/
    retry-next-update handling as a configured-but-currently-unusable value, not raise.
    """
    failed = False
    print(f"**** Running Test: {test_name} ****")

    inv = Inverter(my_predbat, 0)
    inv.sleep = dummy_sleep
    inv.inv_has_charge_enable_time = True
    inv.rest_api = "http://givtcp:6345"
    inv.rest_data = None

    original_charge_start_time = my_predbat.args.pop("charge_start_time", None)
    original_charge_end_time = my_predbat.args.pop("charge_end_time", None)
    dummy_items["switch.scheduled_charge_enable"] = "on"

    try:
        inv.update_status(my_predbat.minutes_now)
    except ValueError as e:
        print(f"ERROR: {test_name} - update_status should not raise while a configured REST source just hasn't returned data yet, got ValueError({e})")
        failed = True
        if original_charge_start_time is not None:
            my_predbat.args["charge_start_time"] = original_charge_start_time
        if original_charge_end_time is not None:
            my_predbat.args["charge_end_time"] = original_charge_end_time
        return failed

    # Should set the same safe defaults as the "value is None" case
    if inv.charge_enable_time is not False:
        print(f"ERROR: {test_name} - charge_enable_time should be False, got {inv.charge_enable_time}")
        failed = True
    if inv.charge_start_time_minutes != my_predbat.forecast_minutes:
        print(f"ERROR: {test_name} - charge_start_time_minutes should be {my_predbat.forecast_minutes}, got {inv.charge_start_time_minutes}")
        failed = True
    if inv.charge_end_time_minutes != my_predbat.forecast_minutes:
        print(f"ERROR: {test_name} - charge_end_time_minutes should be {my_predbat.forecast_minutes}, got {inv.charge_end_time_minutes}")
        failed = True
    if inv.track_charge_start != "00:00:00":
        print(f"ERROR: {test_name} - track_charge_start should be '00:00:00', got {inv.track_charge_start}")
        failed = True
    if inv.track_charge_end != "00:00:00":
        print(f"ERROR: {test_name} - track_charge_end should be '00:00:00', got {inv.track_charge_end}")
        failed = True

    # Restore config for later tests
    if original_charge_start_time is not None:
        my_predbat.args["charge_start_time"] = original_charge_start_time
    if original_charge_end_time is not None:
        my_predbat.args["charge_end_time"] = original_charge_end_time

    return failed


def _activate_inverter_component(my_predbat, name):
    """Mark one inverter component active, as starting it for real would.

    inverter_source_active() asks the component registry, not apps.yaml, so a test that only
    sets the config key is describing a half-configured system: live, ge_cloud_direct being
    true is exactly what causes the gecloud component to be created. Returns a restore().
    """
    from components import Components

    original = my_predbat.components
    my_predbat.components = Components(my_predbat)
    my_predbat.components.components[name] = object()

    def restore():
        """Put back whatever registry the harness had."""
        my_predbat.components = original

    return restore


def test_charge_window_ge_cloud_configured_but_no_data_yet(test_name, my_predbat, dummy_items):
    """
    Test charge window handling when ge_cloud_direct is configured but the cloud hasn't returned
    usable data. This is the same transient case as the givtcp_rest test above, reached the other
    way round: ge_cloud_direct sets neither rest_api nor charge_start_time, because it
    auto-configures the charge window at runtime from whatever device the cloud reports. Gating the
    transient branch solely on rest_api therefore sent every cloud-backed instance whose fetch
    failed into the permanent-setup-gap branch and raised, killing the plan for something outside
    the user's apps.yaml entirely - observed live as HTTP 402 on a lapsed account, "no devices
    found" on a stale credential, and a 401 after the user revoked their API key.
    """
    failed = False
    print(f"**** Running Test: {test_name} ****")

    inv = Inverter(my_predbat, 0)
    inv.sleep = dummy_sleep
    inv.inv_has_charge_enable_time = True
    inv.rest_api = None
    inv.rest_data = None

    original_charge_start_time = my_predbat.args.pop("charge_start_time", None)
    original_charge_end_time = my_predbat.args.pop("charge_end_time", None)
    original_ge_cloud_direct = my_predbat.args.get("ge_cloud_direct", None)
    my_predbat.args["ge_cloud_direct"] = True
    restore_components = _activate_inverter_component(my_predbat, "gecloud")
    dummy_items["switch.scheduled_charge_enable"] = "on"

    def restore():
        """Restore the config this test mutated so later tests are unaffected."""
        restore_components()
        if original_charge_start_time is not None:
            my_predbat.args["charge_start_time"] = original_charge_start_time
        if original_charge_end_time is not None:
            my_predbat.args["charge_end_time"] = original_charge_end_time
        if original_ge_cloud_direct is None:
            my_predbat.args.pop("ge_cloud_direct", None)
        else:
            my_predbat.args["ge_cloud_direct"] = original_ge_cloud_direct

    try:
        inv.update_status(my_predbat.minutes_now)
    except ValueError as e:
        print(f"ERROR: {test_name} - update_status should not raise while a configured GE Cloud source just hasn't returned data yet, got ValueError({e})")
        restore()
        return True

    # Should set the same safe defaults as the REST case
    if inv.charge_enable_time is not False:
        print(f"ERROR: {test_name} - charge_enable_time should be False, got {inv.charge_enable_time}")
        failed = True
    if inv.charge_start_time_minutes != my_predbat.forecast_minutes:
        print(f"ERROR: {test_name} - charge_start_time_minutes should be {my_predbat.forecast_minutes}, got {inv.charge_start_time_minutes}")
        failed = True
    if inv.charge_end_time_minutes != my_predbat.forecast_minutes:
        print(f"ERROR: {test_name} - charge_end_time_minutes should be {my_predbat.forecast_minutes}, got {inv.charge_end_time_minutes}")
        failed = True

    # The retry warning is the message a user now actually sees for this failure, so it must name
    # the source rather than blaming apps.yaml - that misdirection is what made three separate live
    # incidents look identical. It names this inverter's own type ("GivEnergy"), not a fleet-wide
    # label: more than one inverter component can be active, and naming whichever was checked first
    # sends the user to look at credentials for hardware they may not own.
    if "GivEnergy" not in my_predbat.current_status:
        print(f"ERROR: {test_name} - status should name the inverter type as the source that returned no data, got: {my_predbat.current_status}")
        failed = True

    restore()
    return failed


def test_export_window_ge_cloud_configured_but_no_data_yet(test_name, my_predbat, dummy_items):
    """
    The export window must tolerate a configured-but-empty source exactly as the charge window does.

    The charge window gained that tolerance, but the export window a hundred lines below kept a bare
    `raise ValueError`. Both read from the same cloud fetch, so on a GE Cloud failure the charge
    window sets safe defaults and retries and then the export window kills the update loop on the
    very same cycle - the charge-side fix never gets a chance to take effect. Seen live: a GivEnergy
    instance logging "GE Cloud returned no data ... will retry next update" immediately followed by
    the export window raising, every cycle, for two weeks.

    The bare raise also carried no message, so predbat.status read "Error: Exception raised " with
    nothing after it, telling support nothing at all.
    """
    failed = False
    print(f"**** Running Test: {test_name} ****")

    inv = Inverter(my_predbat, 0)
    inv.sleep = dummy_sleep
    inv.inv_has_charge_enable_time = True
    inv.rest_api = None
    inv.rest_data = None

    # Drop both windows' args: ge_cloud_direct configures neither, so this is what a cloud-backed
    # instance actually looks like when the fetch has come back empty.
    original_charge_start_time = my_predbat.args.pop("charge_start_time", None)
    original_charge_end_time = my_predbat.args.pop("charge_end_time", None)
    original_discharge_start_time = my_predbat.args.pop("discharge_start_time", None)
    original_discharge_end_time = my_predbat.args.pop("discharge_end_time", None)
    original_ge_cloud_direct = my_predbat.args.get("ge_cloud_direct", None)
    my_predbat.args["ge_cloud_direct"] = True
    restore_components = _activate_inverter_component(my_predbat, "gecloud")
    dummy_items["switch.scheduled_charge_enable"] = "on"

    def restore():
        """Restore the config this test mutated so later tests are unaffected."""
        restore_components()
        if original_charge_start_time is not None:
            my_predbat.args["charge_start_time"] = original_charge_start_time
        if original_charge_end_time is not None:
            my_predbat.args["charge_end_time"] = original_charge_end_time
        if original_discharge_start_time is not None:
            my_predbat.args["discharge_start_time"] = original_discharge_start_time
        if original_discharge_end_time is not None:
            my_predbat.args["discharge_end_time"] = original_discharge_end_time
        if original_ge_cloud_direct is None:
            my_predbat.args.pop("ge_cloud_direct", None)
        else:
            my_predbat.args["ge_cloud_direct"] = original_ge_cloud_direct

    try:
        inv.update_status(my_predbat.minutes_now)
    except ValueError as e:
        print(f"ERROR: {test_name} - update_status should not raise while a configured GE Cloud source just hasn't returned data yet, got ValueError({e})")
        restore()
        return True

    # Same safe defaults the discharge_start-is-None path already sets
    if inv.discharge_enable_time is not False:
        print(f"ERROR: {test_name} - discharge_enable_time should be False, got {inv.discharge_enable_time}")
        failed = True
    # Inert, not merely disabled: 0 is midnight, which execute.py reads as "already started".
    if inv.discharge_start_time_minutes != my_predbat.forecast_minutes:
        print(f"ERROR: {test_name} - discharge_start_time_minutes should be {my_predbat.forecast_minutes} (inert), got {inv.discharge_start_time_minutes}")
        failed = True
    if inv.discharge_end_time_minutes != my_predbat.forecast_minutes:
        print(f"ERROR: {test_name} - discharge_end_time_minutes should be {my_predbat.forecast_minutes}, got {inv.discharge_end_time_minutes}")
        failed = True

    # The retry warning is what a user actually sees for this failure, so it must name the
    # inverter type rather than sending them to apps.yaml - the same misdirection the charge
    # window fixed, and the same reason it is the type and not a fleet-wide label.
    if "GivEnergy" not in my_predbat.current_status:
        print(f"ERROR: {test_name} - status should name the inverter type as the source that returned no data, got: {my_predbat.current_status}")
        failed = True

    restore()
    return failed


def test_short_per_inverter_list_gets_its_dummy_entity(test_name, my_predbat):
    """
    A per-inverter args list that stops short of this inverter is treated as missing for it.

    create_missing_arg() only replaced an arg that was absent or not a list, and every caller
    assigns into [self.id] immediately afterwards - so a list naming fewer inverters than
    num_inverters raised IndexError instead of getting its dummy entity. That is the normal shape
    of a mixed fleet now that a component configures the inverters it discovered and leaves the
    rest of the list alone (#5029): a GivTCP fleet of one alongside a hand-configured Solis at
    index 1 crashed Inverter construction at inverter.py's scheduled_charge_enable dummy, since
    GS reports no charge enable register of its own.
    """
    failed = False
    print(f"**** Running Test: {test_name} ****")

    # Constructing a non-GE inverter creates dummy entities for every register it lacks, and each
    # one writes into args - so the whole dict is snapshotted and put back rather than a named few.
    # This module shares one fixture across every test in it, and the keys this would otherwise
    # leave behind change what the later window tests read.
    saved_args = copy.deepcopy(my_predbat.args)
    try:
        my_predbat.args["num_inverters"] = 2
        my_predbat.args["inverter_type"] = ["GE", "GS"]
        # One entry, as a component that discovered a single inverter leaves it
        my_predbat.args["scheduled_charge_enable"] = ["switch.predbat_givtcp_0_scheduled_charge_enable"]
        # Named for both inverters so this test is about the short list above and not about
        # whatever an earlier test in this module left in the shared fixture's reserve
        my_predbat.args["reserve"] = ["number.reserve", "number.reserve"]

        try:
            Inverter(my_predbat, 1, quiet=True)
        except IndexError as e:
            print("ERROR: Inverter 1 raised IndexError on a list that stops short of it: {}".format(e))
            return 1

        enable = my_predbat.args["scheduled_charge_enable"]
        if len(enable) < 2:
            print("ERROR: expected scheduled_charge_enable to be extended to cover inverter 1, got {}".format(enable))
            failed = True
        elif enable[0] != "switch.predbat_givtcp_0_scheduled_charge_enable":
            print("ERROR: inverter 0's own entry was disturbed, got {}".format(enable[0]))
            failed = True
        elif enable[1] != "sensor.predbat_GS_1_scheduled_charge_enable":
            print("ERROR: expected inverter 1 to get its dummy entity, got {}".format(enable[1]))
            failed = True
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)

    return 1 if failed else 0


def test_window_warning_names_components_when_type_unset(test_name, my_predbat, dummy_items):
    """
    Issue #4990: a Solis Cloud comms failure must not be reported as a GivEnergy credential problem.

    On a Solis install it is automatic_config() that sets inverter_type - which only runs once
    discovery has succeeded. When the type used to default to GE, a SolisCloud outage at startup left
    the window-read warnings telling a Solis owner to "check the GivEnergy credentials". There is no
    default now: with the type unset the inverter is not built at all, and the error names the
    component it is waiting for rather than GivEnergy. An explicitly configured GE keeps the
    credentials wording: there the type is the user's own statement about their hardware.
    """
    from components import Components
    from tests.test_infra import FakeComponentTask, FakeInverterComponent

    failed = False
    print(f"**** Running Test: {test_name} ****")

    saved_args = {key: my_predbat.args.pop(key, None) for key in ("inverter_type", "charge_start_time", "charge_end_time", "discharge_start_time", "discharge_end_time")}
    original_components = my_predbat.components
    original_charge_enable = dummy_items.get("switch.scheduled_charge_enable", None)
    dummy_items["switch.scheduled_charge_enable"] = "on"

    def restore():
        """Restore the config and registry this test mutated so later tests are unaffected."""
        my_predbat.components = original_components
        if original_charge_enable is None:
            dummy_items.pop("switch.scheduled_charge_enable", None)
        else:
            dummy_items["switch.scheduled_charge_enable"] = original_charge_enable
        for key, value in saved_args.items():
            if value is None:
                my_predbat.args.pop(key, None)
            else:
                my_predbat.args[key] = value

    update_errors = []

    def run_update(component_name, component):
        """Register one inverter component, run a full update with no window data, return the statuses.

        Returns both warnings update_status() records per cycle, in order: the charge window
        first, then the export window. Each record_status overwrites current_status, so reading
        current_status after the run would see only the export half.
        """
        statuses = []
        original_record_status = my_predbat.record_status

        def recording_record_status(message, **kwargs):
            statuses.append(message)
            return original_record_status(message, **kwargs)

        my_predbat.record_status = recording_record_status
        try:
            my_predbat.components = Components(my_predbat)
            my_predbat.components.components[component_name] = component
            my_predbat.components.component_tasks[component_name] = FakeComponentTask()
            inv = Inverter(my_predbat, 0)
            inv.sleep = dummy_sleep
            inv.inv_has_charge_enable_time = True
            inv.rest_api = None
            inv.rest_data = None
            my_predbat.current_status = ""
            try:
                inv.update_status(my_predbat.minutes_now)
            except ValueError as e:
                # Caught here so one regression cannot abort the whole registry run - the same
                # handling the neighbouring window tests give this call.
                print(f"ERROR: {test_name} - update_status should not raise while a configured source just hasn't returned data, got ValueError({e})")
                update_errors.append(str(e))
        finally:
            my_predbat.record_status = original_record_status
        return statuses

    try:
        # Case 1: inverter_type absent, Solis component registered and erroring - the reported case.
        # The inverter is not built; the error waits for the Solis component rather than naming GivEnergy.
        my_predbat.components = Components(my_predbat)
        my_predbat.components.components["solis"] = FakeInverterComponent(errors=3, api_started=False, updated_recently=False)
        my_predbat.components.component_tasks["solis"] = FakeComponentTask()
        original_record_status = my_predbat.record_status
        my_predbat.record_status = lambda message, **kwargs: None
        try:
            Inverter(my_predbat, 0)
            print(f"ERROR: {test_name} - an inverter with no inverter_type should not be built")
            failed = True
        except ValueError as e:
            if "GivEnergy" in str(e):
                print(f"ERROR: {test_name} - an unset inverter type must not send a Solis owner to GivEnergy, got: {e}")
                failed = True
            if "waiting for Solis Cloud API to configure this inverter - or set inverter_type in apps.yaml to match your inverter" not in str(e):
                print(f"ERROR: {test_name} - the error should name the component it waits for and say how to set the type, got: {e}")
                failed = True
        finally:
            my_predbat.record_status = original_record_status

        # Case 2: inverter_type explicitly configured - the credentials wording is still right.
        my_predbat.args["inverter_type"] = ["GE"]
        statuses = run_update("gecloud", FakeInverterComponent(api_started=True, updated_recently=True))
        charge_status, export_status = (statuses + ["", ""])[:2]
        for status in (charge_status, export_status):
            if "check the GivEnergy credentials" not in status:
                print(f"ERROR: {test_name} - a configured GE type should still name its credentials, got: {status}")
                failed = True

        if update_errors:
            failed = True
    finally:
        restore()

    return failed


def test_window_warning_local_source(test_name, my_predbat, dummy_items):
    """
    Issue #6496: a window that a local source (GivTCP REST) fails to supply is not a credentials problem.

    With inverter_type GE configured and GivTCP REST the only inverter source, the warning used to
    read "GivEnergy returned no data, check the GivEnergy credentials and that the account still has
    this inverter attached" - GivTCP has neither. It must name GivTCP REST and say what to check on
    it. With a cloud source also active the credentials wording stays, and a window entity a
    component bound itself is that component's to answer for, not something to check in apps.yaml.
    """
    from components import Components
    from tests.test_infra import FakeComponentTask, FakeInverterComponent

    failed = False
    print(f"**** Running Test: {test_name} ****")

    window_keys = ("charge_start_time", "charge_end_time", "discharge_start_time", "discharge_end_time")
    saved_args = {key: my_predbat.args.pop(key, None) for key in ("inverter_type",) + window_keys}
    original_snapshot = getattr(my_predbat, "args_from_apps_yaml", None)
    original_components = my_predbat.components
    original_charge_enable = dummy_items.get("switch.scheduled_charge_enable", None)
    dummy_items["switch.scheduled_charge_enable"] = "on"
    my_predbat.args["inverter_type"] = ["GE"]

    def run_update(component_names, inverter_id=0, bindings=None):
        """Register the named inverter components (and the coordinator's bindings), run one update of inverter inverter_id with no window data, return its two statuses (charge, export)."""
        statuses = []
        original_record_status = my_predbat.record_status

        def recording_record_status(message, **kwargs):
            """Record each status as well as setting it, since the export warning overwrites the charge one."""
            statuses.append(message)
            return original_record_status(message, **kwargs)

        my_predbat.record_status = recording_record_status
        try:
            my_predbat.components = Components(my_predbat)
            for name in component_names:
                my_predbat.components.components[name] = FakeInverterComponent(api_started=True, updated_recently=True)
                my_predbat.components.component_tasks[name] = FakeComponentTask()
            my_predbat.components.coordinator.bindings = bindings
            inv = Inverter(my_predbat, inverter_id)
            inv.sleep = dummy_sleep
            inv.inv_has_charge_enable_time = True
            inv.rest_api = None
            inv.rest_data = None
            my_predbat.current_status = ""
            try:
                inv.update_status(my_predbat.minutes_now)
            except ValueError as e:
                print(f"ERROR: {test_name} - update_status should not raise while a configured source just hasn't returned data, got ValueError({e})")
                statuses.append("raised")
        finally:
            my_predbat.record_status = original_record_status
        return (statuses + ["", ""])[:2]

    local_hint = "GivTCP REST returned no data, check that GivTCP is running, that its givtcp_rest URL is reachable from Predbat, and that it reports this inverter"
    try:
        # GivTCP REST alone, windows not bound (givtcp_automatic false, as reported)
        for status in run_update(["givtcp"]):
            if local_hint not in status or "credentials" in status:
                print(f"ERROR: {test_name} - a GivTCP REST source should be named with its own hint, got: {status}")
                failed = True

        # A cloud source also active: not all local, so the credentials wording stays
        for status in run_update(["gecloud", "givtcp"]):
            if "check the GivEnergy credentials" not in status:
                print(f"ERROR: {test_name} - with a cloud source also active the credentials wording should stay, got: {status}")
                failed = True

        # The same mixed fleet once discovery has bound each slot: each inverter is judged by its own source
        my_predbat.args["inverter_type"] = ["GE", "GE"]
        mixed = {
            "inverters": [
                {"slot": 0, "origin": "discovered", "source": "givtcp", "settings": {}},
                {"slot": 1, "origin": "discovered", "source": "gecloud", "settings": {}},
            ]
        }
        for status in run_update(["gecloud", "givtcp"], inverter_id=0, bindings=mixed):
            if local_hint not in status or "credentials" in status:
                print(f"ERROR: {test_name} - inverter 0, bound to GivTCP REST, should get the GivTCP hint, got: {status}")
                failed = True
        for status in run_update(["gecloud", "givtcp"], inverter_id=1, bindings=mixed):
            if "check the GivEnergy credentials" not in status:
                print(f"ERROR: {test_name} - inverter 1, bound to GE Cloud, should get the credentials wording, got: {status}")
                failed = True
        my_predbat.args["inverter_type"] = ["GE"]

        # Window entities a component bound itself (in args, not in apps.yaml) and reporting nothing
        for key in window_keys:
            my_predbat.args[key] = "select.predbat_givtcp_0_" + key
        my_predbat.args_from_apps_yaml = {key: value for key, value in (original_snapshot or {}).items() if key not in window_keys}
        for status in run_update(["givtcp"]):
            if "apps.yaml" in status or local_hint not in status:
                print(f"ERROR: {test_name} - a component-bound window entity should point at the component, not apps.yaml, got: {status}")
                failed = True

        # The same entities with no inverter component active: nothing but the user's config can have set them
        charge_status, export_status = run_update([])
        if "apps.yaml" not in charge_status or "apps.yaml" not in export_status:
            print(f"ERROR: {test_name} - with no component active the window entities are the user's to check, got: {charge_status} / {export_status}")
            failed = True

        # The same entities named in apps.yaml are the user's to check
        my_predbat.args_from_apps_yaml = dict(my_predbat.args_from_apps_yaml, **{key: my_predbat.args[key] for key in window_keys})
        charge_status, export_status = run_update(["givtcp"])
        if "check the charge_start_time/charge_end_time entities in apps.yaml" not in charge_status:
            print(f"ERROR: {test_name} - a charge window entity from apps.yaml should point at apps.yaml, got: {charge_status}")
            failed = True
        if "check the discharge_start_time/discharge_end_time entities in apps.yaml" not in export_status:
            print(f"ERROR: {test_name} - an export window entity from apps.yaml should point at apps.yaml, got: {export_status}")
            failed = True

        # A per-inverter apps.yaml list naming inverter 0 only says nothing about inverter 1, whose slot GivTCP bound
        my_predbat.args["inverter_type"] = ["GE", "GE"]
        for key in window_keys:
            my_predbat.args[key] = ["select.user_inv0_" + key, "select.predbat_givtcp_1_" + key]
        my_predbat.args_from_apps_yaml = dict(my_predbat.args_from_apps_yaml, **{key: ["select.user_inv0_" + key] for key in window_keys})
        for status in run_update(["givtcp"], inverter_id=1):
            if "apps.yaml" in status or local_hint not in status:
                print(f"ERROR: {test_name} - inverter 1's component-bound window should point at the component when apps.yaml lists inverter 0 only, got: {status}")
                failed = True
        charge_status, export_status = run_update(["givtcp"], inverter_id=0)
        if "apps.yaml" not in charge_status or "apps.yaml" not in export_status:
            print(f"ERROR: {test_name} - inverter 0's own apps.yaml entry should still point at apps.yaml, got: {charge_status} / {export_status}")
            failed = True

        # A single apps.yaml value that a component expanded into a per-inverter list is inverter 0's only
        my_predbat.args_from_apps_yaml = dict(my_predbat.args_from_apps_yaml, **{key: "select.user_inv0_" + key for key in window_keys})
        for status in run_update(["givtcp"], inverter_id=1):
            if "apps.yaml" in status or local_hint not in status:
                print(f"ERROR: {test_name} - inverter 1's window should point at the component when a single apps.yaml value was expanded into a list, got: {status}")
                failed = True
        # While base.args still holds the single value, it is every inverter's
        for key in window_keys:
            my_predbat.args[key] = "select.user_inv0_" + key
        for status in run_update(["givtcp"], inverter_id=1):
            if "apps.yaml" not in status:
                print(f"ERROR: {test_name} - a single apps.yaml value nothing expanded should point inverter 1 at apps.yaml, got: {status}")
                failed = True

        # A list with no entry for this inverter ([None]) is not the user's either
        my_predbat.args["inverter_type"] = ["GE"]
        for key in window_keys:
            my_predbat.args[key] = ["select.predbat_givtcp_0_" + key]
        my_predbat.args_from_apps_yaml = dict(my_predbat.args_from_apps_yaml, **{key: [None] for key in window_keys})
        for status in run_update(["givtcp"]):
            if "apps.yaml" in status or local_hint not in status:
                print(f"ERROR: {test_name} - an apps.yaml list of [None] should leave the window to the component, got: {status}")
                failed = True
    finally:
        my_predbat.components = original_components
        if original_snapshot is None:
            if hasattr(my_predbat, "args_from_apps_yaml"):
                del my_predbat.args_from_apps_yaml
        else:
            my_predbat.args_from_apps_yaml = original_snapshot
        if original_charge_enable is None:
            dummy_items.pop("switch.scheduled_charge_enable", None)
        else:
            dummy_items["switch.scheduled_charge_enable"] = original_charge_enable
        for key, value in saved_args.items():
            if value is None:
                my_predbat.args.pop(key, None)
            else:
                my_predbat.args[key] = value

    return failed


def test_export_window_no_source_configured_raises(test_name, my_predbat, dummy_items):
    """With no source configured at all this is a real apps.yaml gap and must still raise.

    The transient branch must not swallow a genuine setup gap - an instance that can never
    produce an export window should say so, not retry silently forever.
    """
    failed = False
    print(f"**** Running Test: {test_name} ****")

    inv = Inverter(my_predbat, 0)
    inv.sleep = dummy_sleep
    inv.inv_has_charge_enable_time = True
    inv.rest_api = None
    inv.rest_data = None

    original_charge_start_time = my_predbat.args.pop("charge_start_time", None)
    original_charge_end_time = my_predbat.args.pop("charge_end_time", None)
    original_discharge_start_time = my_predbat.args.pop("discharge_start_time", None)
    original_discharge_end_time = my_predbat.args.pop("discharge_end_time", None)
    original_ge_cloud_direct = my_predbat.args.pop("ge_cloud_direct", None)
    dummy_items["switch.scheduled_charge_enable"] = "on"

    def restore():
        """Restore the config this test mutated so later tests are unaffected."""
        for key, value in (
            ("charge_start_time", original_charge_start_time),
            ("charge_end_time", original_charge_end_time),
            ("discharge_start_time", original_discharge_start_time),
            ("discharge_end_time", original_discharge_end_time),
            ("ge_cloud_direct", original_ge_cloud_direct),
        ):
            if value is not None:
                my_predbat.args[key] = value

    raised = False
    try:
        inv.update_status(my_predbat.minutes_now)
    except ValueError as e:
        raised = True
        # The bare `raise ValueError` this replaces produced "Error: Exception raised " with
        # nothing after it, which told support nothing at all.
        if not str(e):
            print(f"ERROR: {test_name} - the raise must carry a message, got an empty ValueError")
            failed = True

    if not raised:
        print(f"ERROR: {test_name} - no source configured is a permanent setup gap and must raise")
        failed = True

    restore()
    return failed


def test_discharge_window_none_illegal_time(test_name, my_predbat, dummy_items):
    """
    Test discharge window handling when time is illegal (e.g., 'unknown')
    This should result in None after time_string_to_stamp and trigger safe defaults
    """
    failed = False
    print(f"**** Running Test: {test_name} ****")

    inv = Inverter(my_predbat, 0)
    inv.sleep = dummy_sleep
    inv.inv_has_discharge_enable_time = True
    inv.inv_has_ge_inverter_mode = False

    # Set illegal time value that will cause time_string_to_stamp to return None
    dummy_items["select.discharge_start_time"] = "unknown"
    dummy_items["select.discharge_end_time"] = "unknown"
    dummy_items["switch.scheduled_discharge_enable"] = "on"

    inv.update_status(my_predbat.minutes_now)

    # Should set safe defaults
    if inv.discharge_enable_time is not False:
        print(f"ERROR: {test_name} - discharge_enable_time should be False, got {inv.discharge_enable_time}")
        failed = True
    # Inert, not merely disabled: 0 is midnight, which execute.py reads as "already started".
    if inv.discharge_start_time_minutes != my_predbat.forecast_minutes:
        print(f"ERROR: {test_name} - discharge_start_time_minutes should be {my_predbat.forecast_minutes} (inert), got {inv.discharge_start_time_minutes}")
        failed = True
    if inv.discharge_end_time_minutes != my_predbat.forecast_minutes:
        print(f"ERROR: {test_name} - discharge_end_time_minutes should be {my_predbat.forecast_minutes} (inert), got {inv.discharge_end_time_minutes}")
        failed = True
    if inv.track_discharge_start != "00:00:00":
        print(f"ERROR: {test_name} - track_discharge_start should be '00:00:00', got {inv.track_discharge_start}")
        failed = True
    if inv.track_discharge_end != "00:00:00":
        print(f"ERROR: {test_name} - track_discharge_end should be '00:00:00', got {inv.track_discharge_end}")
        failed = True

    return failed


def test_charge_window_invalid_format_time(test_name, my_predbat, dummy_items):
    """
    Test charge window handling when time has an invalid format (e.g., '14:70:00')
    This should result in None after time_string_to_stamp and trigger safe defaults, not a crash
    """
    failed = False
    print(f"**** Running Test: {test_name} ****")

    inv = Inverter(my_predbat, 0)
    inv.sleep = dummy_sleep
    inv.inv_has_charge_enable_time = True

    # Set invalid time value that will cause time_string_to_stamp to return None (minutes out of range)
    dummy_items["select.charge_start_time"] = "14:70:00"
    dummy_items["select.charge_end_time"] = "14:70:00"
    dummy_items["switch.scheduled_charge_enable"] = "on"

    inv.update_status(my_predbat.minutes_now)

    # Should set safe defaults
    if inv.charge_enable_time is not False:
        print(f"ERROR: {test_name} - charge_enable_time should be False, got {inv.charge_enable_time}")
        failed = True
    if inv.charge_start_time_minutes != my_predbat.forecast_minutes:
        print(f"ERROR: {test_name} - charge_start_time_minutes should be {my_predbat.forecast_minutes}, got {inv.charge_start_time_minutes}")
        failed = True
    if inv.charge_end_time_minutes != my_predbat.forecast_minutes:
        print(f"ERROR: {test_name} - charge_end_time_minutes should be {my_predbat.forecast_minutes}, got {inv.charge_end_time_minutes}")
        failed = True
    if inv.track_charge_start != "00:00:00":
        print(f"ERROR: {test_name} - track_charge_start should be '00:00:00', got {inv.track_charge_start}")
        failed = True
    if inv.track_charge_end != "00:00:00":
        print(f"ERROR: {test_name} - track_charge_end should be '00:00:00', got {inv.track_charge_end}")
        failed = True

    return failed


def test_discharge_window_invalid_format_time(test_name, my_predbat, dummy_items):
    """
    Test discharge window handling when time has an invalid format (e.g., '14:70:00')
    This should result in None after time_string_to_stamp and trigger safe defaults, not a crash
    """
    failed = False
    print(f"**** Running Test: {test_name} ****")

    inv = Inverter(my_predbat, 0)
    inv.sleep = dummy_sleep
    inv.inv_has_discharge_enable_time = True
    inv.inv_has_ge_inverter_mode = False

    # Set invalid time value that will cause time_string_to_stamp to return None (minutes out of range)
    dummy_items["select.discharge_start_time"] = "14:70:00"
    dummy_items["select.discharge_end_time"] = "14:70:00"
    dummy_items["switch.scheduled_discharge_enable"] = "on"

    inv.update_status(my_predbat.minutes_now)

    # Should set safe defaults
    if inv.discharge_enable_time is not False:
        print(f"ERROR: {test_name} - discharge_enable_time should be False, got {inv.discharge_enable_time}")
        failed = True
    # Inert, not merely disabled: 0 is midnight, which execute.py reads as "already started".
    if inv.discharge_start_time_minutes != my_predbat.forecast_minutes:
        print(f"ERROR: {test_name} - discharge_start_time_minutes should be {my_predbat.forecast_minutes} (inert), got {inv.discharge_start_time_minutes}")
        failed = True
    if inv.discharge_end_time_minutes != my_predbat.forecast_minutes:
        print(f"ERROR: {test_name} - discharge_end_time_minutes should be {my_predbat.forecast_minutes} (inert), got {inv.discharge_end_time_minutes}")
        failed = True
    if inv.track_discharge_start != "00:00:00":
        print(f"ERROR: {test_name} - track_discharge_start should be '00:00:00', got {inv.track_discharge_start}")
        failed = True
    if inv.track_discharge_end != "00:00:00":
        print(f"ERROR: {test_name} - track_discharge_end should be '00:00:00', got {inv.track_discharge_end}")
        failed = True

    return failed


def test_discharge_window_none_value(test_name, my_predbat, dummy_items):
    """
    Test discharge window handling when value is None from get_arg returning None
    This happens when the entity exists but returns None
    """
    failed = False
    print(f"**** Running Test: {test_name} ****")

    inv = Inverter(my_predbat, 0)
    inv.sleep = dummy_sleep
    inv.inv_has_discharge_enable_time = True
    inv.inv_has_ge_inverter_mode = False
    inv.rest_api = None

    # Set entities to return None (entity exists but value is None)
    dummy_items["select.discharge_start_time"] = None
    dummy_items["select.discharge_end_time"] = None
    dummy_items["switch.scheduled_discharge_enable"] = "on"

    inv.update_status(my_predbat.minutes_now)

    # Should set safe defaults
    if inv.discharge_enable_time is not False:
        print(f"ERROR: {test_name} - discharge_enable_time should be False, got {inv.discharge_enable_time}")
        failed = True
    # Inert, not merely disabled: 0 is midnight, which execute.py reads as "already started".
    if inv.discharge_start_time_minutes != my_predbat.forecast_minutes:
        print(f"ERROR: {test_name} - discharge_start_time_minutes should be {my_predbat.forecast_minutes} (inert), got {inv.discharge_start_time_minutes}")
        failed = True
    if inv.discharge_end_time_minutes != my_predbat.forecast_minutes:
        print(f"ERROR: {test_name} - discharge_end_time_minutes should be {my_predbat.forecast_minutes} (inert), got {inv.discharge_end_time_minutes}")
        failed = True
    if inv.track_discharge_start != "00:00:00":
        print(f"ERROR: {test_name} - track_discharge_start should be '00:00:00', got {inv.track_discharge_start}")
        failed = True
    if inv.track_discharge_end != "00:00:00":
        print(f"ERROR: {test_name} - track_discharge_end should be '00:00:00', got {inv.track_discharge_end}")
        failed = True

    return failed


def test_discharge_target_tracks_reserve(test_name, ha, inv, dummy_rest):
    """
    Regression test: the export target SoC must track the minimum reserve SoC in both directions.

    The export target register (GE 'DC Discharge 1 Lower SoC Limit', discharge_target_soc) is the
    inverter side backstop that stops a timed export draining the battery below the reserve. Predbat
    used to only pull it *down* to reserve_percent and left any lower value alone, so a target parked
    below the minimum reserve SoC (GE Cloud writes 4% in enable_default_options) was never corrected
    and the battery could discharge past the user's minimum reserve between Predbat cycles.
    """
    failed = False
    print("Test: {}".format(test_name))

    saved_reserve_percent = inv.reserve_percent
    saved_rest_data = inv.rest_data
    saved_rest_api = inv.rest_api
    saved_rest_v3 = inv.rest_v3

    start_time = "03:33:00"
    end_time = "04:44:00"
    ts = datetime.strptime(start_time, "%H:%M:%S")
    te = datetime.strptime(end_time, "%H:%M:%S")

    def setup_entity_case(current_target, reserve_percent):
        """Prepare the entity (non REST) path with a given starting target and reserve."""
        inv.rest_data = None
        inv.rest_api = None
        inv.reserve_percent = reserve_percent
        ha.dummy_items["select.discharge_start_time"] = start_time
        ha.dummy_items["select.discharge_end_time"] = end_time
        ha.dummy_items["switch.scheduled_discharge_enable"] = "on"
        ha.dummy_items["sensor.predbat_GE_0_scheduled_discharge_enable"] = "on"
        ha.dummy_items["number.discharge_target_soc"] = current_target
        ha.dummy_items["select.inverter_mode"] = "Timed Export"
        ha.dummy_items["switch.inverter_button"] = "off"

    try:
        # Case 1: target parked below the reserve must be raised up to the reserve
        setup_entity_case(current_target=4, reserve_percent=20)
        inv.adjust_force_export(True, ts, te)
        if float(ha.get_state("number.discharge_target_soc")) != 20:
            print("ERROR: {}: export target below reserve should be raised to 20, got {}".format(test_name, ha.get_state("number.discharge_target_soc")))
            failed = True

        # Case 2: target above the reserve must still be pulled down to the reserve
        setup_entity_case(current_target=50, reserve_percent=20)
        inv.adjust_force_export(True, ts, te)
        if float(ha.get_state("number.discharge_target_soc")) != 20:
            print("ERROR: {}: export target above reserve should be lowered to 20, got {}".format(test_name, ha.get_state("number.discharge_target_soc")))
            failed = True

        # Case 3: the same correction for an inverter that has REST configured. The target is
        # written through the entity now (published by GivTCPComponent) rather than the direct REST
        # client, so having rest_api set must no longer divert this to a REST command
        setup_entity_case(current_target=4, reserve_percent=20)
        inv.rest_api = "dummy"
        inv.rest_v3 = True
        inv.rest_data = {
            "Control": {"Enable_Discharge_Schedule": "on", "Mode": "Timed Export"},
            "Timeslots": {"Discharge_start_time_slot_1": start_time, "Discharge_end_time_slot_1": end_time},
            "raw": {"invertor": {"discharge_target_soc_1": 4}},
        }
        dummy_rest.clear_queue()
        dummy_rest.rest_data = copy.deepcopy(inv.rest_data)

        inv.adjust_force_export(True, ts, te)
        if float(ha.get_state("number.discharge_target_soc")) != 20:
            print("ERROR: {}: REST export target below reserve should be raised to 20 via the entity, got {}".format(test_name, ha.get_state("number.discharge_target_soc")))
            failed = True
        if dummy_rest.get_commands():
            print("ERROR: {}: REST inverter should issue no discharge-target REST command, got {}".format(test_name, dummy_rest.get_commands()))
            failed = True
    finally:
        inv.reserve_percent = saved_reserve_percent
        inv.rest_data = saved_rest_data
        inv.rest_api = saved_rest_api
        inv.rest_v3 = saved_rest_v3

    return failed


def test_discharge_target_read_back(test_name, ha, inv, dummy_rest):
    """
    Regression test for issue #4404: spurious "REST failed to setExportTarget" warnings.

    GivTCP reports the raw invertor registers as strings, so rest_setDischargeTarget's read back
    check compared '20' against the int 20 and never matched. Every export slot burned all five
    retries (five redundant register writes) and then recorded an error status, even though the
    write had actually landed.

    The same cycle also has to cope with an inverter that does not expose the export target at
    all - reading it back as None must not be treated as a real target of 0 that needs raising to
    the reserve, or Predbat writes to an entity that isn't there on every cycle.
    """
    failed = False
    print("Test: {}".format(test_name))

    saved_reserve_percent = inv.reserve_percent
    saved_rest_data = inv.rest_data
    saved_rest_api = inv.rest_api
    saved_rest_v3 = inv.rest_v3
    saved_had_errors = inv.base.had_errors
    saved_record_status = inv.base.record_status
    saved_target_soc = ha.dummy_items.get("number.discharge_target_soc")

    # Capture the error statuses so the unrelated fixture warnings (the H M format time entities
    # this inverter has no entity for) don't mask what the export target write itself recorded
    errors = []

    def capture_record_status(message, debug="", had_errors=False, notify=False, extra=""):
        """Record error statuses so the test can assert on the export target ones only."""
        if had_errors:
            errors.append(message)
        return saved_record_status(message, debug=debug, had_errors=had_errors, notify=notify, extra=extra)

    def target_errors():
        """Return the captured error statuses that relate to the export target."""
        return [message for message in errors if "ExportTarget" in message or "discharge_target_soc" in message]

    inv.base.record_status = capture_record_status

    start_time = "03:33:00"
    end_time = "04:44:00"
    ts = datetime.strptime(start_time, "%H:%M:%S")
    te = datetime.strptime(end_time, "%H:%M:%S")

    try:
        # Case 1: GivTCP reports the register back as a string - the write must be seen as successful
        inv.rest_api = "dummy"
        inv.rest_v3 = True
        inv.rest_data = {"Control": {"Mode": "Timed Export"}, "raw": {"invertor": {"discharge_target_soc_1": "4"}}}
        dummy_rest.clear_queue()
        dummy_rest.rest_data = copy.deepcopy(inv.rest_data)
        polled = copy.deepcopy(inv.rest_data)
        polled["raw"]["invertor"]["discharge_target_soc_1"] = "20"
        dummy_rest.queue_rest_data(polled)
        dummy_rest.get_commands()
        del errors[:]

        if not run_async(_rest_client(inv, dummy_rest).set_discharge_target(20)):
            print("ERROR: {}: string read back of the export target should count as success".format(test_name))
            failed = True
        if target_errors():
            print("ERROR: {}: string read back of the export target should not record an error, got {}".format(test_name, target_errors()))
            failed = True
        commands = dummy_rest.get_commands()
        if len(commands) != 1:
            print("ERROR: {}: export target should be written once, got {} writes".format(test_name, len(commands)))
            failed = True

        # Case 2: an export target that can not be read must not be written to, on the REST path
        inv.reserve_percent = 20
        inv.rest_data = {
            "Control": {"Enable_Discharge_Schedule": "on", "Mode": "Timed Export"},
            "Timeslots": {"Discharge_start_time_slot_1": start_time, "Discharge_end_time_slot_1": end_time},
            "raw": {"invertor": {"discharge_target_soc_1": None}},
        }
        dummy_rest.clear_queue()
        dummy_rest.rest_data = copy.deepcopy(inv.rest_data)
        dummy_rest.get_commands()
        del errors[:]

        inv.adjust_force_export(True, ts, te)
        if [command for command in dummy_rest.get_commands() if "setDischargeTarget" in command[0]]:
            print("ERROR: {}: unreadable REST export target should not be written".format(test_name))
            failed = True
        if target_errors():
            print("ERROR: {}: unreadable REST export target should not record an error, got {}".format(test_name, target_errors()))
            failed = True

        # Case 3: the same on the entity path, where the configured entity has no state
        inv.rest_data = None
        inv.rest_api = None
        inv.reserve_percent = 20
        ha.dummy_items["select.discharge_start_time"] = start_time
        ha.dummy_items["select.discharge_end_time"] = end_time
        ha.dummy_items["switch.scheduled_discharge_enable"] = "on"
        ha.dummy_items["sensor.predbat_GE_0_scheduled_discharge_enable"] = "on"
        ha.dummy_items["number.discharge_target_soc"] = None
        ha.dummy_items["select.inverter_mode"] = "Timed Export"
        ha.dummy_items["switch.inverter_button"] = "off"
        del errors[:]

        inv.adjust_force_export(True, ts, te)
        if ha.get_state("number.discharge_target_soc") is not None:
            print("ERROR: {}: unreadable export target entity should not be written, got {}".format(test_name, ha.get_state("number.discharge_target_soc")))
            failed = True
        if target_errors():
            print("ERROR: {}: unreadable export target entity should not record an error, got {}".format(test_name, target_errors()))
            failed = True
    finally:
        inv.reserve_percent = saved_reserve_percent
        inv.rest_data = saved_rest_data
        inv.rest_api = saved_rest_api
        inv.rest_v3 = saved_rest_v3
        inv.base.record_status = saved_record_status
        inv.base.had_errors = saved_had_errors
        ha.dummy_items["number.discharge_target_soc"] = saved_target_soc

    return failed


def test_discharge_target_settle_delay(test_name, ha, inv, dummy_rest):
    """
    Regression test for issue #4421: spurious "REST failed to setExportTarget got 0" warnings
    even though GivTCP's own log confirms the write succeeded.

    Exercises the raw.invertor.discharge_target_soc_1 fallback path specifically (Control has no
    Discharge_Target_SOC_1 key in this fixture, so the primary signal can't match). That field is
    only refreshed by GivTCP's own background self_run poll cycle, not synchronously with the
    setDischargeTarget POST - reading it back immediately can therefore catch data from before
    GivTCP has next polled and exposed the write. rest_setDischargeTarget must settle briefly
    (self.sleep) between the POST and each readback, on every attempt - not just between retries -
    giving that poll cycle a chance to catch up before it's checked.

    Simulates exactly that race: the first queued runAll response is still the stale pre-write value
    (as if GivTCP's self_run hadn't polled since the write), the second is the real post-write value.
    The write must still be recognised as a success once the fallback catches up, and a sleep must
    have happened before each of the two readbacks, not only between them.
    """
    failed = False
    print("Test: {}".format(test_name))

    saved_rest_data = inv.rest_data
    saved_rest_api = inv.rest_api
    saved_rest_v3 = inv.rest_v3
    saved_sleep = inv.sleep

    sleep_calls = []

    def counting_sleep(seconds):
        sleep_calls.append(seconds)

    inv.sleep = counting_sleep

    try:
        inv.rest_api = "dummy"
        inv.rest_v3 = True
        inv.rest_data = {"Control": {"Mode": "Timed Export"}, "raw": {"invertor": {"discharge_target_soc_1": "0"}}}
        dummy_rest.clear_queue()
        dummy_rest.rest_data = copy.deepcopy(inv.rest_data)
        # First readback: still the stale pre-write value (GivTCP's cache hasn't caught up yet).
        stale = copy.deepcopy(inv.rest_data)
        dummy_rest.queue_rest_data(stale)
        # Second readback: the real post-write value.
        settled = copy.deepcopy(inv.rest_data)
        settled["raw"]["invertor"]["discharge_target_soc_1"] = "20"
        dummy_rest.queue_rest_data(settled)
        dummy_rest.get_commands()

        if not run_async(_rest_client(inv, dummy_rest).set_discharge_target(20)):
            print("ERROR: {}: write should be recognised as successful once the stale cache catches up".format(test_name))
            failed = True

        commands = dummy_rest.get_commands()
        if len(commands) != 2:
            print("ERROR: {}: export target should be POSTed once per attempt (2 attempts needed here), got {} writes".format(test_name, len(commands)))
            failed = True

        if len(sleep_calls) < 2:
            print("ERROR: {}: expected a settle sleep before each of the 2 readbacks, got {} sleep call(s)".format(test_name, len(sleep_calls)))
            failed = True
    finally:
        inv.sleep = saved_sleep
        inv.rest_data = saved_rest_data
        inv.rest_api = saved_rest_api
        inv.rest_v3 = saved_rest_v3

    return failed


def test_discharge_target_control_signal(test_name, ha, inv, dummy_rest):
    """
    Regression test for issue #4421 (follow-up): rest_setDischargeTarget must trust
    Control.Discharge_Target_SOC_1 as the primary success signal, not just the raw register.

    Traced against GivTCP's own source: write.py's setDischargeTarget() calls
    updateControlCache() synchronously the moment it accepts the write, setting
    Control.Discharge_Target_SOC_1 immediately - well before raw.invertor.discharge_target_soc_1
    is next refreshed by the separate, much slower self_run background poll (tens of seconds on
    some installs, not a fixed short delay). Checking Control first means a write that GivTCP has
    genuinely accepted is recognised straight away, on the very first readback, rather than only
    once the (unrelated, much later) background poll happens to catch up.

    Simulates the synchronous case: the very first queued runAll response already has
    Control.Discharge_Target_SOC_1 set to the target (raw.invertor still stale, as GivTCP's own
    background poll wouldn't have run yet) - the write must be recognised as successful on attempt
    0, without needing any of the later retries the raw-only fallback would require.
    """
    failed = False
    print("Test: {}".format(test_name))

    saved_rest_data = inv.rest_data
    saved_rest_api = inv.rest_api
    saved_rest_v3 = inv.rest_v3

    try:
        inv.rest_api = "dummy"
        inv.rest_v3 = True
        inv.rest_data = {"Control": {"Mode": "Timed Export"}, "raw": {"invertor": {"discharge_target_soc_1": "0"}}}
        dummy_rest.clear_queue()
        dummy_rest.rest_data = copy.deepcopy(inv.rest_data)
        # Control is updated synchronously by GivTCP's write handler - raw.invertor is still stale,
        # as if the background self_run poll hasn't run since the write.
        settled_control = copy.deepcopy(inv.rest_data)
        settled_control["Control"]["Discharge_Target_SOC_1"] = "20"
        dummy_rest.queue_rest_data(settled_control)
        dummy_rest.get_commands()

        if not run_async(_rest_client(inv, dummy_rest).set_discharge_target(20)):
            print("ERROR: {}: write should be recognised as successful from Control.Discharge_Target_SOC_1 alone".format(test_name))
            failed = True

        commands = dummy_rest.get_commands()
        if len(commands) != 1:
            print("ERROR: {}: Control signalling success on the first readback should need only 1 POST, got {}".format(test_name, len(commands)))
            failed = True
    finally:
        inv.rest_data = saved_rest_data
        inv.rest_api = saved_rest_api
        inv.rest_v3 = saved_rest_v3

    return failed


def test_discharge_target_read_prefers_control(test_name, ha, inv):
    """
    Regression test for issue #4517: a discharge target write kept firing every cycle even when
    unchanged, because the caller that decides whether to write at all (adjust_force_export) read
    only raw.invertor.discharge_target_soc_1 - the same slow, self_run-poll-refreshed field #4492
    moved away from as the primary signal inside rest_setDischargeTarget() itself. On hardware where
    that field never catches up, the caller saw a permanent mismatch and re-wrote on every cycle.

    rest_readDischargeTarget() is the fix: a shared helper both the caller and (potentially)
    rest_setDischargeTarget() can use, checking Control.Discharge_Target_SOC_1 (GivTCP's synchronous
    write-time signal) first and falling back to raw.invertor only if Control doesn't have it.
    """
    failed = False
    print("Test: {}".format(test_name))

    saved_rest_data = inv.rest_data

    try:
        # Control has the real, current value - stale raw must not override it (the core of #4517:
        # the old caller ignored Control entirely and would have seen "0", not "20", here).
        inv.rest_data = {"Control": {"Discharge_Target_SOC_1": "20"}, "raw": {"invertor": {"discharge_target_soc_1": "0"}}}
        result = _rest_client(inv).read_discharge_target()
        if result != 20:
            print("ERROR: {}: expected Control's value 20, got {}".format(test_name, result))
            failed = True

        # Control missing the key entirely - falls back to raw.
        inv.rest_data = {"Control": {}, "raw": {"invertor": {"discharge_target_soc_1": "15"}}}
        result = _rest_client(inv).read_discharge_target()
        if result != 15:
            print("ERROR: {}: expected raw fallback value 15, got {}".format(test_name, result))
            failed = True

        # Neither present - no crash, just None (matches "No current discharge target to read" path).
        inv.rest_data = {"Control": {}, "raw": {"invertor": {}}}
        result = _rest_client(inv).read_discharge_target()
        if result is not None:
            print("ERROR: {}: expected None when neither field is present, got {}".format(test_name, result))
            failed = True
    finally:
        inv.rest_data = saved_rest_data

    return failed


def test_force_export_unchanged_times_HM_format(test_name, ha, inv):
    """
    Regression test for GS_fb00 (Solis) 'count register writes 0' bug.

    When force_export=True, the H M format time entities and the scheduled_discharge_enable
    switch should be written on every PredBat cycle — even when the times are unchanged and
    HA already shows the switch as 'on'.  Before the fix, adjust_force_export skipped all
    writes when times were identical, resulting in 0 register writes and the inverter never
    actually exporting.

    The button (schedule_write_button) must also be pressed so the Solis hardware applies
    the time-slot schedule.
    """
    failed = False
    print("Test: {}".format(test_name))

    # Simulate GS_fb00 / H M format configuration
    inv.rest_data = None
    inv.inv_charge_time_format = "H M"
    inv.inv_time_button_press = True

    export_time = "07:58:00"
    export_end = "09:02:00"

    # Pre-set all discharge entities to the *same* time that will be written,
    # and the switch to "on" — this is the "stable state" where the bug triggered.
    ha.dummy_items["select.discharge_start_time"] = export_time
    ha.dummy_items["select.discharge_end_time"] = export_end
    ha.dummy_items["time.discharge_start_hour"] = export_time
    ha.dummy_items["time.discharge_end_hour"] = export_end
    ha.dummy_items["switch.scheduled_discharge_enable"] = "on"
    ha.dummy_items["number.discharge_target_soc"] = inv.reserve_percent
    ha.dummy_items["select.inverter_mode"] = "Timed Export"
    ha.dummy_items["switch.inverter_button"] = "off"

    inv.base.args["discharge_start_time"] = "select.discharge_start_time"
    inv.base.args["discharge_end_time"] = "select.discharge_end_time"
    inv.base.args["discharge_start_hour"] = "time.discharge_start_hour"
    inv.base.args["discharge_end_hour"] = "time.discharge_end_hour"
    inv.base.args["scheduled_discharge_enable"] = "switch.scheduled_discharge_enable"

    before_writes = inv.count_register_writes

    ts = datetime.strptime(export_time, "%H:%M:%S")
    te = datetime.strptime(export_end, "%H:%M:%S")
    inv.adjust_force_export(True, ts, te)

    # Time entities must be written even though times are unchanged (H M format always writes)
    if ha.dummy_items.get("time.discharge_start_hour") != export_time:
        print(f"ERROR: {test_name}: discharge_start_hour should still be {export_time} got {ha.dummy_items.get('time.discharge_start_hour')}")
        failed = True
    if ha.dummy_items.get("time.discharge_end_hour") != export_end:
        print(f"ERROR: {test_name}: discharge_end_hour should still be {export_end} got {ha.dummy_items.get('time.discharge_end_hour')}")
        failed = True

    # Register write count must have increased by at least 2 (discharge_start_hour + discharge_end_hour)
    if inv.count_register_writes < before_writes + 2:
        print(f"ERROR: {test_name}: count_register_writes should have increased by at least 2, was {before_writes} now {inv.count_register_writes}")
        failed = True

    # The schedule_write_button must be pressed so the Solis hardware applies the schedule
    if ha.dummy_items.get("switch.inverter_button") != "on":
        print(f"ERROR: {test_name}: inverter_button (schedule_write_button) should be 'on' (pressed), got {ha.dummy_items.get('switch.inverter_button')}")
        failed = True

    return failed


def test_button_press_counts_as_register_write(test_name, ha, inv):
    """
    Regression test for issue #4712: a commit button press is a real (on Solis, non-volatile) write
    and must be counted, so repeated presses are visible to users rather than silently hidden from
    the register-write counter.
    """
    failed = False
    print("Test: {}".format(test_name))

    unset = object()
    saved_button = inv.base.args.get("schedule_write_button", unset)
    saved_item = ha.dummy_items.get("switch.inverter_button", unset)
    try:
        inv.base.args["schedule_write_button"] = "switch.inverter_button"
        ha.dummy_items["switch.inverter_button"] = "off"

        before_writes = inv.count_register_writes
        if not inv.press_and_poll_button(side="charge"):
            print(f"ERROR: {test_name}: button press should have succeeded")
            failed = True

        if inv.count_register_writes != before_writes + 1:
            print(f"ERROR: {test_name}: a button press must count as one register write, was {before_writes} now {inv.count_register_writes}")
            failed = True
    finally:
        if saved_button is unset:
            inv.base.args.pop("schedule_write_button", None)
        else:
            inv.base.args["schedule_write_button"] = saved_button
        if saved_item is unset:
            ha.dummy_items.pop("switch.inverter_button", None)
        else:
            ha.dummy_items["switch.inverter_button"] = saved_item
        inv.count_register_writes = before_writes

    return failed


def test_button_press_and_poll_counts_as_register_write(test_name, ha, inv):
    """
    Regression test for issue #4712, second success path: unlike schedule_write_button (a toggle
    switch, covered above), charge_discharge_update_button goes through
    _press_single_button_and_poll - a button entity whose success is read back by polling its
    last_updated timestamp. That path increments count_register_writes separately, so it needs its
    own coverage rather than relying on the toggle-button test to exercise it.
    """
    failed = False
    print("Test: {}".format(test_name))

    unset = object()
    saved_button = inv.base.args.get("charge_discharge_update_button", unset)
    saved_schedule_button = inv.base.args.get("schedule_write_button", unset)
    saved_item = ha.dummy_items.get("button.charge_discharge_update", unset)
    saved_sleep = inv.sleep
    try:
        inv.base.args["charge_discharge_update_button"] = "button.charge_discharge_update"
        inv.base.args.pop("schedule_write_button", None)
        inv.sleep = lambda seconds: None

        local_tz = pytz.timezone(inv.base.get_arg("timezone", "Europe/London"))
        ha.dummy_items["button.charge_discharge_update"] = datetime.now(local_tz).strftime(TIME_FORMAT_SECONDS)

        before_writes = inv.count_register_writes
        if not inv.press_and_poll_button(side="charge"):
            print(f"ERROR: {test_name}: button press should have succeeded")
            failed = True

        if inv.count_register_writes != before_writes + 1:
            print(f"ERROR: {test_name}: a button press must count as one register write, was {before_writes} now {inv.count_register_writes}")
            failed = True
    finally:
        inv.sleep = saved_sleep
        if saved_button is unset:
            inv.base.args.pop("charge_discharge_update_button", None)
        else:
            inv.base.args["charge_discharge_update_button"] = saved_button
        if saved_schedule_button is unset:
            inv.base.args.pop("schedule_write_button", None)
        else:
            inv.base.args["schedule_write_button"] = saved_schedule_button
        if saved_item is unset:
            ha.dummy_items.pop("button.charge_discharge_update", None)
        else:
            ha.dummy_items["button.charge_discharge_update"] = saved_item
        inv.count_register_writes = before_writes

    return failed


def test_button_press_and_poll_clock_skew(test_name, ha, inv):
    """
    Regression test for issue #5694: _press_single_button_and_poll compared the press time with
    timedelta.seconds, which is never negative, so a last_updated a few seconds ahead of Predbat's
    clock read as ~86395s stale (pressed 10 times, then reported failed) and one a whole number of
    days plus a few seconds old read as fresh.
    """
    failed = False
    print("Test: {}".format(test_name))

    entity_id = "button.charge_discharge_update"
    unset = object()
    saved_item = ha.dummy_items.get(entity_id, unset)
    saved_sleep = inv.sleep
    saved_call_service = inv.base.call_service_wrapper
    had_record_status = "record_status" in inv.base.__dict__
    saved_record_status = inv.base.record_status
    presses = []
    before_writes = inv.count_register_writes
    try:
        inv.sleep = lambda seconds: None
        inv.base.record_status = lambda *args, **kwargs: None

        def counting_call_service(service, **kwargs):
            """Count button presses, then pass through to the mock HA."""
            if service == "button/press":
                presses.append(kwargs.get("entity_id"))
            return saved_call_service(service, **kwargs)

        inv.base.call_service_wrapper = counting_call_service
        local_tz = pytz.timezone(inv.base.get_arg("timezone", "Europe/London"))

        for label, offset, expect_ok in [
            ("5s ahead of the clock", timedelta(seconds=5), True),
            ("3 days and 5s old", -timedelta(days=3, seconds=5), False),
        ]:
            presses.clear()
            inv.count_register_writes = before_writes
            ha.dummy_items[entity_id] = (datetime.now(local_tz) + offset).strftime(TIME_FORMAT_SECONDS)
            result = inv._press_single_button_and_poll(entity_id)
            if result != expect_ok:
                print(f"ERROR: {test_name}: press with last_updated {label} should return {expect_ok}, got {result}")
                failed = True
            expected_presses = 1 if expect_ok else INVERTER_MAX_RETRY
            if len(presses) != expected_presses:
                print(f"ERROR: {test_name}: press with last_updated {label} should press {expected_presses} time(s), pressed {len(presses)}")
                failed = True
            expected_writes = before_writes + (1 if expect_ok else 0)
            if inv.count_register_writes != expected_writes:
                print(f"ERROR: {test_name}: press with last_updated {label} should leave count_register_writes {expected_writes}, got {inv.count_register_writes}")
                failed = True
    finally:
        inv.sleep = saved_sleep
        inv.base.call_service_wrapper = saved_call_service
        if had_record_status:
            inv.base.record_status = saved_record_status
        else:
            del inv.base.record_status
        if saved_item is unset:
            ha.dummy_items.pop(entity_id, None)
        else:
            ha.dummy_items[entity_id] = saved_item
        inv.count_register_writes = before_writes

    return failed


def test_force_export_stable_window_presses_button_once(test_name, ha, inv):
    """
    Regression test for issue #4709: a stable export window must commit to the inverter once, not on
    every Predbat cycle.

    H M format rewrites the time registers unconditionally as a write-reliability workaround (#1529),
    so changed_start_end is True on every cycle of an unchanged window. Gating the button press on it
    (as #4000 did) pressed the button every 5 minutes for the whole window. On Solis each press zeroes
    the timed charge/discharge current registers, stopping export until something restores them, and it
    also triggers the 30 second GivTCP settle sleep in adjust_inverter_mode.

    The writes themselves must be preserved - this asserts only that the *commit* stops repeating.
    """
    failed = False
    print("Test: {}".format(test_name))

    inv.rest_data = None
    inv.inv_charge_time_format = "H M"
    inv.inv_time_button_press = True

    export_time = "07:58:00"
    export_end = "09:02:00"

    ha.dummy_items["select.discharge_start_time"] = export_time
    ha.dummy_items["select.discharge_end_time"] = export_end
    ha.dummy_items["time.discharge_start_hour"] = export_time
    ha.dummy_items["time.discharge_end_hour"] = export_end
    ha.dummy_items["switch.scheduled_discharge_enable"] = "on"
    ha.dummy_items["number.discharge_target_soc"] = inv.reserve_percent
    ha.dummy_items["select.inverter_mode"] = "Timed Export"

    inv.base.args["discharge_start_time"] = "select.discharge_start_time"
    inv.base.args["discharge_end_time"] = "select.discharge_end_time"
    inv.base.args["discharge_start_hour"] = "time.discharge_start_hour"
    inv.base.args["discharge_end_hour"] = "time.discharge_end_hour"
    inv.base.args["scheduled_discharge_enable"] = "switch.scheduled_discharge_enable"

    ts = datetime.strptime(export_time, "%H:%M:%S")
    te = datetime.strptime(export_end, "%H:%M:%S")

    # Nothing committed yet, as after a Predbat restart - this cycle must commit the schedule (#4000)
    inv.last_committed.pop("export_window", None)
    ha.dummy_items["switch.inverter_button"] = "off"
    inv.adjust_force_export(True, ts, te)

    if ha.dummy_items.get("switch.inverter_button") != "on":
        print(f"ERROR: {test_name}: first cycle should commit the schedule (button pressed), got {ha.dummy_items.get('switch.inverter_button')}")
        failed = True

    # Subsequent cycles of the same, unchanged window must not press the button again (#4709)
    for cycle in range(2, 4):
        ha.dummy_items["switch.inverter_button"] = "off"
        before_writes = inv.count_register_writes
        inv.adjust_force_export(True, ts, te)

        if ha.dummy_items.get("switch.inverter_button") != "off":
            print(f"ERROR: {test_name}: cycle {cycle} of an unchanged window should not press the button again")
            failed = True

        # The time registers are still rewritten - only the commit is suppressed
        if inv.count_register_writes < before_writes + 2:
            print(f"ERROR: {test_name}: cycle {cycle} should still rewrite the time registers, writes went {before_writes} -> {inv.count_register_writes}")
            failed = True

    # A genuine change to the window must commit again
    ha.dummy_items["switch.inverter_button"] = "off"
    inv.adjust_force_export(True, ts, datetime.strptime("09:32:00", "%H:%M:%S"))

    if ha.dummy_items.get("switch.inverter_button") != "on":
        print(f"ERROR: {test_name}: a changed window must be committed, got {ha.dummy_items.get('switch.inverter_button')}")
        failed = True

    # A failed button press must not be recorded as committed - it has to be retried next cycle, rather
    # than the schedule being treated as applied until it happens to change again on its own.
    saved_press = inv.press_and_poll_button
    try:
        inv.last_committed.pop("export_window", None)
        inv.press_and_poll_button = lambda side="both", scope=None, commit_key=None, moved=False: False
        inv.adjust_force_export(True, ts, te)

        attempts = []
        inv.press_and_poll_button = lambda side="both", scope=None, commit_key=None, moved=False, _a=attempts: (_a.append(side), True)[1]
        inv.adjust_force_export(True, ts, te)

        if not attempts:
            print(f"ERROR: {test_name}: a failed commit must be retried on the next cycle, not recorded as done")
            failed = True
    finally:
        inv.press_and_poll_button = saved_press

    # The same retry rule applies when the combined schedule_write_button service itself is rejected.
    saved_call_service_wrapper = inv.base.call_service_wrapper
    try:
        inv.last_committed.pop("export_window", None)
        ha.dummy_items["switch.inverter_button"] = "off"

        def fail_schedule_write_button(service, **kwargs):
            if (service == "switch/turn_on") and (kwargs.get("entity_id") == "switch.inverter_button"):
                return None
            return saved_call_service_wrapper(service, **kwargs)

        inv.base.call_service_wrapper = fail_schedule_write_button
        inv.adjust_force_export(True, ts, te)
        if "export_window" in inv.last_committed:
            print(f"ERROR: {test_name}: a rejected schedule_write_button call must not be recorded as committed")
            failed = True
    finally:
        inv.base.call_service_wrapper = saved_call_service_wrapper

    ha.dummy_items["switch.inverter_button"] = "off"
    inv.adjust_force_export(True, ts, te)
    if ha.dummy_items.get("switch.inverter_button") != "on":
        print(f"ERROR: {test_name}: the same stable window should retry after a rejected schedule_write_button call")
        failed = True

    # A failed schedule-register write followed by a successful button press must also retry next cycle,
    # rather than caching the tuple and skipping the button while part of the slot is still unapplied.
    saved_write_and_poll_option = inv.write_and_poll_option
    changed_end = datetime.strptime("09:32:00", "%H:%M:%S")
    try:
        inv.last_committed.pop("export_window", None)
        ha.dummy_items["switch.inverter_button"] = "off"

        def fail_discharge_end_hour(name, entity_id, new_value, ignore_fail=False):
            if name == "discharge_end_hour":
                return False
            return saved_write_and_poll_option(name, entity_id, new_value, ignore_fail=ignore_fail)

        inv.write_and_poll_option = fail_discharge_end_hour
        inv.adjust_force_export(True, ts, changed_end)
        if "export_window" in inv.last_committed:
            print(f"ERROR: {test_name}: a failed schedule-register write must not be recorded as committed")
            failed = True
    finally:
        inv.write_and_poll_option = saved_write_and_poll_option

    ha.dummy_items["switch.inverter_button"] = "off"
    inv.adjust_force_export(True, ts, changed_end)
    if ha.dummy_items.get("switch.inverter_button") != "on":
        print(f"ERROR: {test_name}: the same stable window should retry after a failed schedule-register write")
        failed = True

    inv.last_committed.pop("export_window", None)
    return failed


def test_force_export_enable_only_flip_skips_settle_sleep(test_name, ha, inv):
    """
    Regression test: turning scheduled export on/off with the window's start/end times unchanged
    must not trigger the 30 second GivTCP settle sleep in adjust_inverter_mode.

    That sleep exists specifically for "start/end of discharge window was just adjusted" (its own log
    message) - a HH:MM:SS-format inverter (e.g. Fox, GE) whose scheduled_discharge_enable flips while
    new_start/new_end already match what's on the inverter has not written any time register at all,
    so there is nothing for GivTCP to settle. schedule_changed alone is too broad a gate for this - it
    is also True on a bare enable flip - so adjust_force_export must gate the sleep on times_changed
    (start/end actually differing) instead, while still pressing the update button and recording the
    commit via the broader schedule_changed (the enable state genuinely did change and does need
    committing).
    """
    failed = False
    print("Test: {}".format(test_name))

    unset = object()
    saved_args = {key: inv.base.args.get(key, unset) for key in ("discharge_start_time", "discharge_end_time", "discharge_start_hour", "discharge_end_hour", "scheduled_discharge_enable")}
    saved_items = {key: ha.dummy_items.get(key, unset) for key in ("select.discharge_start_time", "select.discharge_end_time", "switch.scheduled_discharge_enable", "number.discharge_target_soc", "select.inverter_mode", "switch.inverter_button")}
    saved_rest_data = inv.rest_data
    saved_inv_charge_time_format = inv.inv_charge_time_format
    saved_inv_time_button_press = inv.inv_time_button_press
    saved_last_committed = dict(inv.last_committed)
    saved_commit_pending = dict(inv.commit_pending)
    saved_sleep = inv.sleep

    inv.rest_data = None
    inv.inv_charge_time_format = "HH:MM:SS"
    inv.inv_time_button_press = True
    inv.last_committed.pop("export_window", None)

    export_time = "18:00:00"
    export_end = "19:00:00"

    # Window already on the inverter matches what we're about to request - only the enable flag differs.
    ha.dummy_items["select.discharge_start_time"] = export_time
    ha.dummy_items["select.discharge_end_time"] = export_end
    ha.dummy_items["switch.scheduled_discharge_enable"] = "off"
    ha.dummy_items["number.discharge_target_soc"] = inv.reserve_percent
    ha.dummy_items["select.inverter_mode"] = "Timed Export"
    ha.dummy_items["switch.inverter_button"] = "off"

    inv.base.args["discharge_start_time"] = "select.discharge_start_time"
    inv.base.args["discharge_end_time"] = "select.discharge_end_time"
    inv.base.args.pop("discharge_start_hour", None)
    inv.base.args.pop("discharge_end_hour", None)
    inv.base.args["scheduled_discharge_enable"] = "switch.scheduled_discharge_enable"

    ts = datetime.strptime(export_time, "%H:%M:%S")
    te = datetime.strptime(export_end, "%H:%M:%S")

    sleep_calls = []
    inv.sleep = lambda seconds, _c=sleep_calls: _c.append(seconds)

    try:
        inv.adjust_force_export(True, ts, te)

        if ha.dummy_items.get("switch.inverter_button") != "on":
            print(f"ERROR: {test_name}: enable flip must still commit (button pressed), got {ha.dummy_items.get('switch.inverter_button')}")
            failed = True

        # Other writes (the enable switch itself, the target SoC) legitimately sleep briefly to poll for
        # confirmation - inv_write_and_poll_sleep, not the 30s GivTCP settle sleep. Only that specific
        # 30-second value is what this test cares about.
        if 30 in sleep_calls:
            print(f"ERROR: {test_name}: enable-only flip with unchanged times should not trigger the 30s GivTCP settle sleep, got sleep({sleep_calls})")
            failed = True

        # Sanity check the sleep gate still fires when the times genuinely do change alongside the flip
        ha.dummy_items["switch.scheduled_discharge_enable"] = "off"
        ha.dummy_items["switch.inverter_button"] = "off"
        sleep_calls.clear()
        inv.adjust_force_export(True, ts, datetime.strptime("20:00:00", "%H:%M:%S"))

        if 30 not in sleep_calls:
            print(f"ERROR: {test_name}: a genuine window time change must still trigger the 30s settle sleep, got sleep({sleep_calls})")
            failed = True
    finally:
        inv.sleep = saved_sleep
        inv.rest_data = saved_rest_data
        inv.inv_charge_time_format = saved_inv_charge_time_format
        inv.inv_time_button_press = saved_inv_time_button_press
        inv.last_committed = saved_last_committed
        inv.commit_pending = saved_commit_pending
        for key, value in saved_args.items():
            if value is unset:
                inv.base.args.pop(key, None)
            else:
                inv.base.args[key] = value
        for key, value in saved_items.items():
            if value is unset:
                ha.dummy_items.pop(key, None)
            else:
                ha.dummy_items[key] = value

    return failed


def test_force_export_off_does_not_press_every_cycle(test_name, ha, my_predbat):
    """
    Regression test for issue #2328: with no export scheduled the update button must not be pressed on
    every cycle.

    execute.py calls adjust_force_export(False) with no times whenever nothing is being exported. On an
    inverter with has_discharge_enable_time set (GS_fb00, and the FoxCloud/TESLA/Enphase/Deye/Sunsynk/
    AlphaESS cloud types) the midnight override is skipped, so new_start/new_end stay None while the
    inverter still reports a real time - and None never compares equal, so every cycle looked like a
    change and pressed the button. That is most of the day, not just export windows.

    FoxCloud stands in for the cloud types here. They reach the bug by the same route as GS_fb00 but
    settle somewhere different: being HH:MM:SS format they never take the H M unconditional register
    rewrite, so the commit-once safety net gated on that format is skipped too and an idle cloud
    inverter should press zero times - not the one GS_fb00 spends on its first post-restart commit.
    Pinning that separately keeps the cloud behaviour from resting on GS_fb00 happening to share
    has_discharge_enable_time.

    Plain GS takes the midnight-override path and is not affected by this None-comparison route, so it
    is checked here too to pin the difference down. That same internally generated midnight window still
    has to count as a managed schedule: if the inverter drifts away from 00:00-00:00 while export is
    already off, Predbat must press the commit button once to re-apply the disable window.
    """
    failed = False
    print("Test: {}".format(test_name))

    # my_predbat/ha are shared across the whole test run - save everything this test touches so it
    # can be restored exactly, rather than leaking a changed/missing arg or dummy entity value into
    # later tests and making results order-dependent.
    unset = object()
    saved_args = {key: my_predbat.args.get(key, unset) for key in ("inverter_type", "discharge_start_time", "discharge_end_time", "scheduled_discharge_enable")}
    saved_items = {
        key: ha.dummy_items.get(key, unset)
        for key in ("select.discharge_start_time", "select.discharge_end_time", "switch.scheduled_discharge_enable", "select.inverter_mode", "number.discharge_target_soc", "select.idle_start_time", "select.idle_end_time")
    }

    # Times for the positive control below - any window will do, it just has to differ from idle.
    export_start = datetime.strptime("18:00:00", "%H:%M:%S")
    export_end = datetime.strptime("19:00:00", "%H:%M:%S")

    try:
        for inverter_type, expected_presses in (("GS_fb00", 1), ("GS", 1), ("FoxCloud", 0)):
            my_predbat.args["inverter_type"] = [inverter_type]
            inv = Inverter(my_predbat, 0, quiet=True)
            inv.rest_data = None
            # Only the press count matters here. TestHAInterface applies a service call synchronously,
            # so the write-and-poll read-back already sees the new value and the sleep between them is
            # pure wall clock - several seconds per register write, across three inverter types.
            inv.sleep = lambda seconds: None

            ha.dummy_items["select.discharge_start_time"] = "00:00:00"
            ha.dummy_items["select.discharge_end_time"] = "00:00:00"
            ha.dummy_items["switch.scheduled_discharge_enable"] = "off"
            ha.dummy_items["select.inverter_mode"] = "Eco"
            my_predbat.args["discharge_start_time"] = "select.discharge_start_time"
            my_predbat.args["discharge_end_time"] = "select.discharge_end_time"
            my_predbat.args["scheduled_discharge_enable"] = "switch.scheduled_discharge_enable"

            presses = []
            # Must report success, as a real press does - a falsy return means "not committed, retry"
            inv.press_and_poll_button = lambda side="both", scope=None, commit_key=None, moved=False, _p=presses: (_p.append(side), True)[1]

            # Several cycles with nothing to export - the first may commit, the rest must be silent
            for _ in range(4):
                inv.adjust_force_export(False)

            if len(presses) > expected_presses:
                print(f"ERROR: {test_name}: {inverter_type} pressed the button {len(presses)} times over 4 idle cycles, expected at most {expected_presses}")
                failed = True

            # Positive control: the suppression has to be specific to idle cycles. An inverter that had
            # stopped committing altogether would satisfy the check above just as well, so entering an
            # export window straight afterwards must still commit, exactly once.
            idle_presses = len(presses)
            inv.adjust_force_export(True, export_start, export_end)
            if len(presses) != idle_presses + 1:
                print(f"ERROR: {test_name}: {inverter_type} should press once on entering an export window, pressed {len(presses) - idle_presses} times")
                failed = True

            if inverter_type == "GS":
                # Once the idle disable window has been committed, drifting away from midnight while
                # export is still off must trigger one more commit to restore it.
                inv.last_committed["export_window"] = ("00:00:00", "00:00:00", False)
                ha.dummy_items["select.discharge_start_time"] = "03:33:00"
                ha.dummy_items["select.discharge_end_time"] = "04:44:00"
                ha.dummy_items["switch.scheduled_discharge_enable"] = "off"
                drift_presses = len(presses)
                inv.adjust_force_export(False)
                if len(presses) != drift_presses + 1:
                    print(f"ERROR: {test_name}: {inverter_type} should re-commit a drifted midnight disable window once")
                    failed = True
    finally:
        for key, value in saved_args.items():
            if value is unset:
                my_predbat.args.pop(key, None)
            else:
                my_predbat.args[key] = value
        for key, value in saved_items.items():
            if value is unset:
                ha.dummy_items.pop(key, None)
            else:
                ha.dummy_items[key] = value

    return failed


def test_time_entity_hour_write(test_name, ha, inv, dummy_rest, direction, new_start, new_end):
    """
    Test that when *_start_hour / *_end_hour args resolve to time.* entities the full
    time string is written (not just the integer hour component) and that no TypeError
    is raised.

    direction: "discharge" or "charge"
    """
    failed = False
    print("Test: {} direction={}".format(test_name, direction))

    inv.rest_data = None
    inv.inv_charge_time_format = "H M"
    # These assert a press, so start from nothing committed rather than whatever window an earlier
    # test on this shared inverter left recorded - that would make the result depend on test order.
    inv.last_committed.clear()
    inv.commit_pending.clear()

    new_start_ts = datetime.strptime(new_start, "%H:%M:%S")
    new_end_ts = datetime.strptime(new_end, "%H:%M:%S")

    if direction == "discharge":
        # Wire up time entities for discharge slot
        ha.dummy_items["select.discharge_start_time"] = "00:00:00"
        ha.dummy_items["select.discharge_end_time"] = "00:00:00"
        ha.dummy_items["time.discharge_start_hour"] = "00:00:00"
        ha.dummy_items["time.discharge_end_hour"] = "00:00:00"
        ha.dummy_items["sensor.predbat_GE_0_scheduled_discharge_enable"] = "off"
        ha.dummy_items["number.discharge_target_soc"] = inv.reserve_percent
        ha.dummy_items["select.inverter_mode"] = "Eco"
        ha.dummy_items["switch.inverter_button"] = "off"

        inv.base.args["discharge_start_time"] = "select.discharge_start_time"
        inv.base.args["discharge_end_time"] = "select.discharge_end_time"
        inv.base.args["discharge_start_hour"] = "time.discharge_start_hour"
        inv.base.args["discharge_end_hour"] = "time.discharge_end_hour"
        # No discharge_start_minute / discharge_end_minute – those args are absent

        try:
            inv.adjust_force_export(True, new_start_ts, new_end_ts)
        except TypeError as e:
            print("ERROR: TypeError raised: {}".format(e))
            return True

        if ha.dummy_items.get("time.discharge_start_hour") != new_start:
            print("ERROR: discharge_start_hour time entity should be {} got {}".format(new_start, ha.dummy_items.get("time.discharge_start_hour")))
            failed = True
        if ha.dummy_items.get("time.discharge_end_hour") != new_end:
            print("ERROR: discharge_end_hour time entity should be {} got {}".format(new_end, ha.dummy_items.get("time.discharge_end_hour")))
            failed = True
        if ha.dummy_items.get("select.discharge_start_time") != new_start:
            print("ERROR: discharge_start_time select entity should be {} got {}".format(new_start, ha.dummy_items.get("select.discharge_start_time")))
            failed = True
        if ha.dummy_items.get("select.discharge_end_time") != new_end:
            print("ERROR: discharge_end_time select entity should be {} got {}".format(new_end, ha.dummy_items.get("select.discharge_end_time")))
            failed = True

    else:  # charge
        ha.dummy_items["select.charge_start_time"] = "00:00:00"
        ha.dummy_items["select.charge_end_time"] = "00:00:00"
        ha.dummy_items["time.charge_start_hour"] = "00:00:00"
        ha.dummy_items["time.charge_end_hour"] = "00:00:00"
        ha.dummy_items["switch.scheduled_charge_enable"] = "off"
        ha.dummy_items["switch.inverter_button"] = "off"

        inv.base.args["charge_start_time"] = "select.charge_start_time"
        inv.base.args["charge_end_time"] = "select.charge_end_time"
        inv.base.args["charge_start_hour"] = "time.charge_start_hour"
        inv.base.args["charge_end_hour"] = "time.charge_end_hour"

        try:
            inv.adjust_charge_window(new_start_ts, new_end_ts, inv.base.minutes_now)
        except TypeError as e:
            print("ERROR: TypeError raised: {}".format(e))
            return True

        if ha.dummy_items.get("time.charge_start_hour") != new_start:
            print("ERROR: charge_start_hour time entity should be {} got {}".format(new_start, ha.dummy_items.get("time.charge_start_hour")))
            failed = True
        if ha.dummy_items.get("time.charge_end_hour") != new_end:
            print("ERROR: charge_end_hour time entity should be {} got {}".format(new_end, ha.dummy_items.get("time.charge_end_hour")))
            failed = True
        if ha.dummy_items.get("select.charge_start_time") != new_start:
            print("ERROR: charge_start_time select entity should be {} got {}".format(new_start, ha.dummy_items.get("select.charge_start_time")))
            failed = True
        if ha.dummy_items.get("select.charge_end_time") != new_end:
            print("ERROR: charge_end_time select entity should be {} got {}".format(new_end, ha.dummy_items.get("select.charge_end_time")))
            failed = True

    return failed


def test_input_datetime_charge_window(test_name, ha, inv, dummy_rest, direction, new_start, new_end):
    """
    Regression test for issue #4048: when charge_start_time / discharge_start_time are
    input_datetime entities, write_and_poll_option must call input_datetime/set_datetime
    (not the non-existent input_datetime/set_value service).
    """
    failed = False
    print("Test: {} direction={}".format(test_name, direction))

    inv.rest_data = None
    inv.inv_charge_time_format = "H M"
    # These assert a press, so start from nothing committed rather than whatever window an earlier
    # test on this shared inverter left recorded - that would make the result depend on test order.
    inv.last_committed.clear()
    inv.commit_pending.clear()

    new_start_ts = datetime.strptime(new_start, "%H:%M:%S")
    new_end_ts = datetime.strptime(new_end, "%H:%M:%S")

    if direction == "charge":
        ha.dummy_items["input_datetime.charge_start_time"] = "00:00:00"
        ha.dummy_items["input_datetime.charge_end_time"] = "00:00:00"
        ha.dummy_items["switch.scheduled_charge_enable"] = "off"
        ha.dummy_items["switch.inverter_button"] = "off"

        inv.base.args["charge_start_time"] = "input_datetime.charge_start_time"
        inv.base.args["charge_end_time"] = "input_datetime.charge_end_time"
        inv.base.args.pop("charge_start_hour", None)
        inv.base.args.pop("charge_end_hour", None)
        inv.base.args.pop("charge_start_minute", None)
        inv.base.args.pop("charge_end_minute", None)

        try:
            inv.adjust_charge_window(new_start_ts, new_end_ts, inv.base.minutes_now)
        except TypeError as e:
            print("ERROR: TypeError raised: {}".format(e))
            return True

        if ha.dummy_items.get("input_datetime.charge_start_time") != new_start:
            print("ERROR: charge_start_time should be {} got {}".format(new_start, ha.dummy_items.get("input_datetime.charge_start_time")))
            failed = True
        if ha.dummy_items.get("input_datetime.charge_end_time") != new_end:
            print("ERROR: charge_end_time should be {} got {}".format(new_end, ha.dummy_items.get("input_datetime.charge_end_time")))
            failed = True
    else:
        ha.dummy_items["input_datetime.discharge_start_time"] = "00:00:00"
        ha.dummy_items["input_datetime.discharge_end_time"] = "00:00:00"
        ha.dummy_items["sensor.predbat_GE_0_scheduled_discharge_enable"] = "off"
        ha.dummy_items["number.discharge_target_soc"] = inv.reserve_percent
        ha.dummy_items["select.inverter_mode"] = "Eco"
        ha.dummy_items["switch.inverter_button"] = "off"

        inv.base.args["discharge_start_time"] = "input_datetime.discharge_start_time"
        inv.base.args["discharge_end_time"] = "input_datetime.discharge_end_time"
        inv.base.args.pop("discharge_start_hour", None)
        inv.base.args.pop("discharge_end_hour", None)
        inv.base.args.pop("discharge_start_minute", None)
        inv.base.args.pop("discharge_end_minute", None)

        try:
            inv.adjust_force_export(True, new_start_ts, new_end_ts)
        except TypeError as e:
            print("ERROR: TypeError raised: {}".format(e))
            return True

        if ha.dummy_items.get("input_datetime.discharge_start_time") != new_start:
            print("ERROR: discharge_start_time should be {} got {}".format(new_start, ha.dummy_items.get("input_datetime.discharge_start_time")))
            failed = True
        if ha.dummy_items.get("input_datetime.discharge_end_time") != new_end:
            print("ERROR: discharge_end_time should be {} got {}".format(new_end, ha.dummy_items.get("input_datetime.discharge_end_time")))
            failed = True

    return failed


def test_battery_scaling_invalid_value_clamped(test_name, my_predbat):
    """
    Verify Inverter.__init__ guards against a zero or negative battery_scaling read from args
    rather than letting it propagate into soc_max = nominal_capacity * battery_scaling.
    A cloud API legitimately reporting 0% battery State of Health (e.g. Solis, issue #4494) must
    not silently collapse soc_max to zero - and since 0 is ambiguous (could mean a flaky API
    response or a genuinely unhealthy battery), Predbat must not guess a value either; it should
    retain the last value that was actually read as valid, falling back to 1.0 only when nothing
    valid has ever been read.
    """
    failed = False
    print("**** Running Test: {} ****".format(test_name))

    # A prior test in this run may have left givtcp_rest pointing at a dummy REST URL, which
    # would otherwise make this plain construction attempt (and retry) a real REST read.
    my_predbat.args["givtcp_rest"] = None
    if "battery_scaling_last_known" in my_predbat.args:
        del my_predbat.args["battery_scaling_last_known"]

    # No prior valid reading exists yet - falls back to 1.0
    for bad_scaling in (0.0, -0.5):
        my_predbat.args["battery_scaling"] = [bad_scaling]
        inv = Inverter(my_predbat, 0)
        if inv.battery_scaling != 1.0:
            print("ERROR: battery_scaling should fall back to 1.0 when source reads {} and no prior value exists, got {}".format(bad_scaling, inv.battery_scaling))
            failed = True

    # A valid reading passes through unchanged, and is remembered
    my_predbat.args["battery_scaling"] = [0.72]
    inv = Inverter(my_predbat, 0)
    if inv.battery_scaling != 0.72:
        print("ERROR: battery_scaling should pass a valid value through unchanged, got {}".format(inv.battery_scaling))
        failed = True

    # A subsequent invalid reading retains the last known-good value (0.72), not 1.0 - it must
    # not be assumed the battery is now "fully healthy" just because the reading is unusable
    for bad_scaling in (0.0, -0.5):
        my_predbat.args["battery_scaling"] = [bad_scaling]
        inv = Inverter(my_predbat, 0)
        if inv.battery_scaling != 0.72:
            print("ERROR: battery_scaling should retain last known-good value 0.72 when source reads {}, got {}".format(bad_scaling, inv.battery_scaling))
            failed = True

    # A source that keeps reading invalid warns once, then logs at Info, until a valid read (#5368)
    log_messages = []
    orig_log = my_predbat.log
    try:
        my_predbat.log = lambda msg, *args, **kwargs: log_messages.append(str(msg))
        my_predbat.args["battery_scaling"] = [0.0]
        inv = Inverter(my_predbat, 0)  # __init__ runs the first refresh_config
        inv.refresh_config(quiet=True)
        inv.refresh_config(quiet=True)
        my_predbat.args["battery_scaling"] = [0.8]
        inv.refresh_config(quiet=True)
        my_predbat.args["battery_scaling"] = [0.0]
        inv.refresh_config(quiet=True)
    finally:
        my_predbat.log = orig_log
    levels = [message.split(":")[0] for message in log_messages if "not a valid scaling factor" in message]
    if levels != ["Warn", "Info", "Info", "Warn"]:
        print("ERROR: invalid battery_scaling should warn once, then Info, and warn again after a valid read; got levels {}".format(levels))
        failed = True

    del my_predbat.args["battery_scaling"]
    del my_predbat.args["battery_scaling_last_known"]
    return failed


def test_inverter_type_required(test_name, my_predbat):
    """
    Verify Inverter refuses to build when inverter_type is not set for its slot, rather than
    silently assuming GivEnergy (GE).

    The GE default once overrode a fully custom setup's scheduled_discharge_enable entity (#4822)
    and sent a Solis owner to check GivEnergy credentials (#4990). An unset type is now an error:
    a "waiting" one while an inverter component is active and may yet configure the slot, and a
    "must be set" one otherwise. A list shorter than num_inverters leaves the later slot unset too.
    """
    failed = False
    print("**** Running Test: {} ****".format(test_name))

    class StubComponents:
        """Just enough of the component registry for Inverter's inverter-source questions."""

        def __init__(self, active, names):
            """Record whether an inverter component is active and the names it reports."""
            self.active = active
            self.names = names

        def inverter_source_active(self):
            """Whether any inverter component is active."""
            return self.active

        def inverter_source_names(self):
            """Display names of the active inverter components."""
            return self.names

    saved_args = {key: (key in my_predbat.args, my_predbat.args.get(key)) for key in ("inverter_type", "givtcp_rest", "num_inverters")}
    orig_components = my_predbat.components
    orig_log = my_predbat.log
    orig_record_status = my_predbat.record_status
    log_messages = []
    statuses = []
    my_predbat.log = lambda msg, *args, **kwargs: log_messages.append(str(msg))
    # Captured rather than recorded, so the error status this test provokes does not leak into later tests
    my_predbat.record_status = lambda message, had_errors=False, **kwargs: statuses.append((str(message), had_errors))
    my_predbat.args["givtcp_rest"] = None

    def expect_error(index, expected):
        """Build Inverter(index) and report a failure unless it raises ValueError containing expected."""
        try:
            Inverter(my_predbat, index)
        except ValueError as e:
            if expected not in str(e):
                print("ERROR: expected ValueError containing '{}', got '{}'".format(expected, e))
                return True
            if not any(msg.startswith("Error: ") and expected in msg for msg in log_messages):
                print("ERROR: expected the error '{}' to be logged".format(expected))
                return True
            if not any(message.startswith("Error: ") and expected in message and had_errors for message, had_errors in statuses):
                print("ERROR: expected the error '{}' to be recorded as a status with had_errors".format(expected))
                return True
            return False
        print("ERROR: Inverter {} built with no inverter_type, expected ValueError containing '{}'".format(index, expected))
        return True

    try:
        # 1. No type and no inverter component - the "must be set" error
        my_predbat.components = StubComponents(False, [])
        my_predbat.args.pop("inverter_type", None)
        failed |= expect_error(0, "Inverter 0: inverter_type is not set in apps.yaml")

        # 2. No type but an inverter component active - the "waiting" error naming it
        my_predbat.components = StubComponents(True, ["GivEnergy Cloud Direct"])
        failed |= expect_error(0, "Inverter 0: inverter_type is not set yet - waiting for GivEnergy Cloud Direct to configure this inverter - or set inverter_type in apps.yaml to match your inverter")

        # 3. A type list shorter than num_inverters - slot 0 builds, slot 1 is unset
        my_predbat.components = StubComponents(False, [])
        my_predbat.args["num_inverters"] = 2
        my_predbat.args["inverter_type"] = ["GE"]
        try:
            Inverter(my_predbat, 0)
        except ValueError as e:
            print("ERROR: Inverter 0 with inverter_type ['GE'] should build, got ValueError({})".format(e))
            failed = True
        failed |= expect_error(1, "Inverter 1: inverter_type is not set in apps.yaml")
        my_predbat.args["num_inverters"] = 1

        # 4. inverter_type explicitly configured as GE - builds and assumes nothing
        log_messages.clear()
        inv = Inverter(my_predbat, 0)
        if inv.inverter_type != "GE":
            print("ERROR: inverter_type ['GE'] should give Inverter 0 type GE, got {}".format(inv.inverter_type))
            failed = True
        if any("assuming" in msg for msg in log_messages):
            print("ERROR: unexpected 'assuming' log line when inverter_type is explicitly set to GE")
            failed = True

        # 5. An empty slot below a configured one (the user's own slot with no inverter_type) gets the ordinary
        # missing-type errors: discovery closes any gap a released device leaves, so there is nothing to restart for
        my_predbat.args["num_inverters"] = 2
        my_predbat.args["inverter_type"] = [None, "GEC"]
        my_predbat.components = StubComponents(False, [])
        failed |= expect_error(0, "Inverter 0: inverter_type is not set in apps.yaml - set inverter_type to match your inverter, see the documentation")
        my_predbat.components = StubComponents(True, ["GivEnergy Cloud Direct"])
        failed |= expect_error(0, "Inverter 0: inverter_type is not set yet - waiting for GivEnergy Cloud Direct to configure this inverter")
        if any("restart Predbat" in message for message in log_messages):
            print("ERROR: the removed restart message should not be logged")
            failed = True
        my_predbat.args["num_inverters"] = 1
    finally:
        my_predbat.log = orig_log
        my_predbat.record_status = orig_record_status
        my_predbat.components = orig_components
        for key, (present, value) in saved_args.items():
            if present:
                my_predbat.args[key] = value
            else:
                my_predbat.args.pop(key, None)
    return failed


def test_rest_battery_capacity_fallback(test_name, my_predbat):
    """
    Verify that when V3 REST data omits Battery_Capacity_kWh and battery_nominal_capacity,
    nominal_capacity and soc_max fall back to the soc_max value configured in apps.yaml.
    """
    failed = False
    print("**** Running Test: {} ****".format(test_name))
    dummy_rest = DummyRestAPI()
    my_predbat.args["givtcp_rest"] = "dummy"

    if "inverter_limit" in my_predbat.args:
        del my_predbat.args["inverter_limit"]
    if "export_limit" in my_predbat.args:
        del my_predbat.args["export_limit"]

    # Load the real V3 fixture and strip battery capacity fields to simulate an inverter
    # that doesn't report Battery_Capacity_kWh or battery_nominal_capacity via REST.
    with open("cases/rest_v3.json", "r") as f:
        rest_v3_data = json.load(f)

    orig_serial = "EA2303G082"
    new_serial = "GW2347G084"
    rest_v3_data[new_serial] = rest_v3_data.pop(orig_serial)
    rest_v3_data["raw"]["invertor"]["serial_number"] = new_serial
    rest_v3_data["Stats"]["GivTCP_Version"] = "3.1.6"

    del rest_v3_data[new_serial]["Battery_Capacity_kWh"]
    del rest_v3_data["raw"]["invertor"]["battery_nominal_capacity"]

    dummy_rest.rest_data = rest_v3_data

    my_predbat.restart_active = True
    inv = Inverter(my_predbat, 0, quiet=False)
    inv.sleep = dummy_sleep
    inv.update_status(my_predbat.minutes_now)
    my_predbat.restart_active = False

    # sensor.soc_max = 10.0 in dummy_items, so the fallback should produce nominal_capacity 10.0
    expected_nominal = 10.0
    if inv.nominal_capacity != expected_nominal:
        print("ERROR: nominal_capacity should be {} (apps.yaml fallback) got {}".format(expected_nominal, inv.nominal_capacity))
        failed = True
    if inv.soc_max != expected_nominal:
        print("ERROR: soc_max should be {} (apps.yaml fallback) got {}".format(expected_nominal, inv.soc_max))
        failed = True

    return failed


def test_inverter_time_handling(my_predbat, dummy_items):
    """Verify inverter clock-skew detection handles a stale/unavailable cloud time source correctly.

    When the cloud time source is unavailable (e.g. GivEnergy API access denied because a
    GivEnergy Premium subscription is now required), PredBat must treat it as "no reading" and
    skip skew detection rather than misreporting it as inverter clock skew and triggering an
    auto-restart loop. A genuinely skewed inverter clock must still be detected.
    """
    failed = False
    print("**** Running Test: inverter_time_handling ****")

    def _no_sleep(self, seconds):
        """No-op sleep so construction never really blocks, even if an auto-restart path is hit."""
        return None

    saved_time = dummy_items.get("sensor.inverter_time")
    saved_sleep = Inverter.sleep
    Inverter.sleep = _no_sleep
    try:
        # Case 1: cloud time source unavailable -> skip skew detection, no auto-restart.
        dummy_items["sensor.inverter_time"] = "unavailable"
        my_predbat.ha_interface.dummy_items = dummy_items
        my_predbat.current_status = ""
        my_predbat.restart_active = False
        inv = Inverter(my_predbat, 0)
        if inv.inverter_time is not None:
            print("ERROR: unavailable inverter time should resolve to None, got {}".format(inv.inverter_time))
            failed = True
        if my_predbat.restart_active:
            print("ERROR: unavailable inverter time must not trigger an auto-restart")
            failed = True
        if "skew" in (my_predbat.current_status or "").lower():
            print("ERROR: unavailable inverter time must not be reported as clock skew, status={}".format(my_predbat.current_status))
            failed = True

        # Case 2: a genuinely skewed clock (2 hours ahead) must still be detected.
        skew_time = (my_predbat.now_utc + timedelta(minutes=120)).strftime("%Y-%m-%dT%H:%M:%S%z")
        dummy_items["sensor.inverter_time"] = skew_time
        my_predbat.ha_interface.dummy_items = dummy_items
        my_predbat.current_status = ""
        my_predbat.restart_active = True  # suppress real restart side-effects; record_status still fires
        Inverter(my_predbat, 0)
        if "skew" not in (my_predbat.current_status or "").lower():
            print("ERROR: a 2-hour clock skew should still be detected, status={}".format(my_predbat.current_status))
            failed = True
    finally:
        Inverter.sleep = saved_sleep
        dummy_items["sensor.inverter_time"] = saved_time
        my_predbat.ha_interface.dummy_items = dummy_items
        my_predbat.current_status = ""
        my_predbat.restart_active = False

    if not failed:
        print("**** Test inverter_time_handling PASSED ****")
    return failed


def test_inverter_clock_skew_bands(my_predbat):
    """Verify the three clock-skew bands in Inverter.check_clock_skew (#4989).

    Compensation via the inverter_clock_skew_* settings is manual only, so a steady skew below the
    30 minute restart threshold used to shift every slot Predbat writes with nothing above info level
    in the log. A skew of 5-29 minutes must now produce a Warn: naming those settings, rate-limited to
    one per hour per inverter rather than one per 5-minute cycle, without triggering an auto-restart.
    Below 5 minutes must stay silent, and the >=30 minute band must keep its warning, error status and
    restart - with a reason string that matches the threshold it actually uses, not the old ">=10".
    """
    failed = False
    print("**** Running Test: inverter_clock_skew_bands ****")

    orig_log = my_predbat.log
    saved_skew_times = my_predbat.clock_skew_warn_time
    saved_status = my_predbat.current_status
    saved_had_errors = my_predbat.had_errors
    saved_restart_active = my_predbat.restart_active
    log_messages = []
    restart_reasons = []

    def moderate_warnings():
        """Warnings from the moderate band, identified by the apps.yaml setting they point the user at."""
        return [msg for msg in log_messages if msg.startswith("Warn:") and "inverter_clock_skew_start" in msg]

    try:
        inv = Inverter(my_predbat, 0)
        inv.auto_restart = lambda reason: restart_reasons.append(reason)
        my_predbat.log = lambda msg, *args, **kwargs: log_messages.append(str(msg))
        inv.log = my_predbat.log
        my_predbat.clock_skew_warn_time = {}
        now = my_predbat.now_utc

        # A 25 minute skew (as reported in #4927) warns once, without restarting
        inv.check_clock_skew(-25.22, now)
        warnings = moderate_warnings()
        if len(warnings) != 1:
            print("ERROR: a 25 minute skew should log exactly one warning, got {}".format(warnings))
            failed = True
        elif "-25.22" not in warnings[0]:
            print("ERROR: the moderate skew warning should name the measured skew, got {}".format(warnings[0]))
            failed = True
        if restart_reasons:
            print("ERROR: a 25 minute skew must not trigger an auto-restart, got {}".format(restart_reasons))
            failed = True
        if my_predbat.restart_active:
            print("ERROR: a 25 minute skew should clear restart_active")
            failed = True

        # The same skew on the next few cycles is rate limited, it must not warn every 5 minutes
        log_messages.clear()
        inv.check_clock_skew(-25.22, now + timedelta(minutes=5))
        inv.check_clock_skew(-25.30, now + timedelta(minutes=10))
        if moderate_warnings():
            print("ERROR: the moderate skew warning should be rate limited, got {}".format(moderate_warnings()))
            failed = True

        # ...but it repeats once the rate limit period has passed, so it isn't lost after a restart of the log
        log_messages.clear()
        inv.check_clock_skew(-25.22, now + timedelta(minutes=61))
        if len(moderate_warnings()) != 1:
            print("ERROR: the moderate skew warning should repeat after an hour, got {}".format(moderate_warnings()))
            failed = True

        # A skew inside the tolerance band is silent, and clears the rate limit so a recurrence is reported promptly
        log_messages.clear()
        inv.check_clock_skew(2.5, now + timedelta(minutes=62))
        if moderate_warnings():
            print("ERROR: a 2.5 minute skew should not warn, got {}".format(moderate_warnings()))
            failed = True
        if 0 in my_predbat.clock_skew_warn_time:
            print("ERROR: a skew back inside tolerance should clear the rate limit, got {}".format(my_predbat.clock_skew_warn_time))
            failed = True
        inv.check_clock_skew(-25.22, now + timedelta(minutes=63))
        if len(moderate_warnings()) != 1:
            print("ERROR: a recurrence after a quiet period should warn immediately, got {}".format(moderate_warnings()))
            failed = True

        # The large band still warns, records an error status and restarts, quoting the threshold it uses
        log_messages.clear()
        restart_reasons.clear()
        my_predbat.current_status = ""
        inv.check_clock_skew(-45.0, now + timedelta(minutes=64))
        if "skew" not in (my_predbat.current_status or "").lower():
            print("ERROR: a 45 minute skew should be recorded in the status, got {}".format(my_predbat.current_status))
            failed = True
        if not any(msg.startswith("Warn:") and "45.0 minutes skewed" in msg for msg in log_messages):
            print("ERROR: a 45 minute skew should log a warning naming the skew, got {}".format(log_messages))
            failed = True
        if len(restart_reasons) != 1:
            print("ERROR: a 45 minute skew should trigger exactly one auto-restart, got {}".format(restart_reasons))
            failed = True
        elif "30" not in restart_reasons[0]:
            print("ERROR: the auto-restart reason should quote the 30 minute threshold it uses, got {}".format(restart_reasons[0]))
            failed = True
    finally:
        my_predbat.log = orig_log
        my_predbat.clock_skew_warn_time = saved_skew_times
        my_predbat.current_status = saved_status
        my_predbat.had_errors = saved_had_errors
        my_predbat.restart_active = saved_restart_active

    if not failed:
        print("**** Test inverter_clock_skew_bands PASSED ****")
    return failed


def test_inverter_time_space_no_tz_gh2444(my_predbat, dummy_items):
    """Verify a space-separated inverter time with no offset parses and drives skew detection (#2444).

    A Growatt read through the Solax Modbus integration (inverter_type SA) publishes its rtc sensor
    as "2025-06-10 15:44:42" - a space separator with no timezone offset. That matched none of the
    formats Inverter.__init__ tried (T-with-offset, space-with-offset, and the per-type
    clock_time_format, "%Y-%m-%dT%H:%M:%S" for SA and "%H:%M:%S" for the GE type this fixture
    normally uses), so inverter_time stayed None: clock-skew detection never ran for that inverter
    and every 5-minute cycle logged a Warn and asked for an auto-restart. Checked for both the
    fixture's own type and SA, the type in the report.
    """
    failed = False
    print("**** Running Test: inverter_time_space_no_tz_gh2444 ****")

    saved_time = dummy_items.get("sensor.inverter_time")
    # Constructing an inverter of another type against this fixture rewrites base.args in place -
    # create_missing_arg() swaps any entity list the type does not support for a dummy entity, and
    # that swap outlives the test and silently redirects later inverters' writes. Snapshot the whole
    # of args (lists copied, they are mutated in place too) and put it back afterwards.
    saved_args = {key: (list(value) if isinstance(value, list) else value) for key, value in my_predbat.args.items()}
    saved_sleep = Inverter.sleep
    Inverter.sleep = lambda self, seconds: None
    # now_utc is already in the configured timezone, so its wall clock is what a correctly parsed
    # reading must read back as - comparing wall clocks keeps this independent of the host's own tz.
    time_str = my_predbat.now_utc.strftime("%Y-%m-%d %H:%M:%S")
    try:
        for inverter_type in ["GE", "SA"]:
            dummy_items["sensor.inverter_time"] = time_str
            my_predbat.ha_interface.dummy_items = dummy_items
            my_predbat.args["inverter_type"] = [inverter_type]
            my_predbat.current_status = ""
            my_predbat.restart_active = False
            try:
                inv = Inverter(my_predbat, 0)
            except Exception as error:
                # An unreadable time asks for an auto-restart, which the fixture's configured
                # auto_restart raises on - report that rather than aborting the whole module.
                print("ERROR: inverter type {} raised on time string {}: {}".format(inverter_type, time_str, error))
                failed = True
                continue
            if inv.inverter_time is None:
                print("ERROR: inverter type {} should parse time string {}, got None".format(inverter_type, time_str))
                failed = True
            elif inv.inverter_time.tzinfo is None:
                print("ERROR: inverter type {} parsed {} as naive, skew detection needs it localized".format(inverter_type, time_str))
                failed = True
            elif inv.inverter_time.strftime("%Y-%m-%d %H:%M:%S") != time_str:
                print("ERROR: inverter type {} parsed {} as {}".format(inverter_type, time_str, inv.inverter_time))
                failed = True
            if my_predbat.restart_active:
                print("ERROR: inverter type {} with a readable time must not trigger an auto-restart".format(inverter_type))
                failed = True
            if "skew" in (my_predbat.current_status or "").lower():
                print("ERROR: inverter type {} with a current time must not report clock skew, status={}".format(inverter_type, my_predbat.current_status))
                failed = True
    finally:
        Inverter.sleep = saved_sleep
        dummy_items["sensor.inverter_time"] = saved_time
        my_predbat.ha_interface.dummy_items = dummy_items
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        my_predbat.current_status = ""
        my_predbat.restart_active = False

    if not failed:
        print("**** Test inverter_time_space_no_tz_gh2444 PASSED ****")
    return failed


def test_charge_window_stuck_enable_presses_button_once(test_name, ha, inv, my_predbat):
    """
    Regression test for issue #4712: a stable charge window must commit once, not on every cycle.

    adjust_charge_window() presses the commit button when the times moved *or* when
    scheduled_charge_enable read back "off". On hardware that accepts the enable write but never
    reports it back, that third term stays true forever, so the button was pressed every 5 minutes
    for the whole window - the same failure #4711 fixed on the export side only. On Solis each press
    is a non-volatile write (#2328) and zeroes the timed current registers (#4415/#4709).
    """
    failed = False
    print("Test: {}".format(test_name))

    # run_inverter_tests() shares one PredBat/HA fixture across its scenarios, so anything mutated
    # here has to be put back or a later scenario runs against altered config (batpred#5079, and
    # the same review point raised on batpred#4711).
    unset = object()
    arg_keys = ("charge_start_time", "charge_end_time", "scheduled_charge_enable", "charge_start_hour", "charge_start_minute", "charge_end_hour", "charge_end_minute")
    item_keys = ("select.charge_start_time", "select.charge_end_time", "switch.scheduled_charge_enable", "switch.inverter_button", "time.charge_start_hour", "time.charge_end_hour")
    saved_args = {key: inv.base.args.get(key, unset) for key in arg_keys}
    saved_items = {key: ha.dummy_items.get(key, unset) for key in item_keys}
    saved_fields = (inv.rest_data, inv.inv_charge_time_format, inv.inv_time_button_press, dict(inv.last_committed), dict(inv.commit_pending))

    try:
        failed = _charge_window_stuck_enable_body(test_name, ha, inv, my_predbat)
    finally:
        for key, value in saved_args.items():
            if value is unset:
                inv.base.args.pop(key, None)
            else:
                inv.base.args[key] = value
        for key, value in saved_items.items():
            if value is unset:
                ha.dummy_items.pop(key, None)
            else:
                ha.dummy_items[key] = value
        inv.rest_data, inv.inv_charge_time_format, inv.inv_time_button_press, inv.last_committed, inv.commit_pending = saved_fields

    return failed


def _charge_window_stuck_enable_body(test_name, ha, inv, my_predbat):
    """
    Body of test_charge_window_stuck_enable_presses_button_once, run inside its state guard.
    """
    failed = False

    inv.rest_data = None
    inv.inv_charge_time_format = "H M"
    inv.inv_time_button_press = True
    inv.last_committed.pop("charge_window", None)
    inv.commit_pending.pop("charge_window", None)

    charge_start = my_predbat.midnight_utc + timedelta(minutes=23 * 60 + 30)
    charge_end = my_predbat.midnight_utc + timedelta(minutes=(5 * 60 + 30) + 24 * 60)

    ha.dummy_items["select.charge_start_time"] = charge_start.strftime("%H:%M:%S")
    ha.dummy_items["select.charge_end_time"] = charge_end.strftime("%H:%M:%S")
    # The inverter never reports the enable switch back as on - the condition that pinned the press.
    ha.dummy_items["switch.scheduled_charge_enable"] = "off"

    inv.base.args["charge_start_time"] = "select.charge_start_time"
    inv.base.args["charge_end_time"] = "select.charge_end_time"
    inv.base.args["scheduled_charge_enable"] = "switch.scheduled_charge_enable"
    # H M format also writes the hour/minute registers; map them as time entities (FB00 firmware)
    # so those writes succeed - an unmapped one fails and would keep the commit permanently pending.
    ha.dummy_items["time.charge_start_hour"] = charge_start.strftime("%H:%M:%S")
    ha.dummy_items["time.charge_end_hour"] = charge_end.strftime("%H:%M:%S")
    inv.base.args["charge_start_hour"] = "time.charge_start_hour"
    inv.base.args["charge_end_hour"] = "time.charge_end_hour"
    inv.base.args["charge_start_minute"] = "time.charge_start_hour"
    inv.base.args["charge_end_minute"] = "time.charge_end_hour"

    # Nothing committed yet, as after a Predbat restart - this cycle must commit the schedule.
    ha.dummy_items["switch.inverter_button"] = "off"
    inv.adjust_charge_window(charge_start, charge_end, my_predbat.minutes_now)

    if ha.dummy_items.get("switch.inverter_button") != "on":
        print(f"ERROR: {test_name}: first cycle should commit the charge window (button pressed), got {ha.dummy_items.get('switch.inverter_button')}")
        failed = True

    # Subsequent cycles of the same window must not press again, even with the enable stuck off.
    for cycle in range(2, 5):
        ha.dummy_items["switch.inverter_button"] = "off"
        ha.dummy_items["switch.scheduled_charge_enable"] = "off"
        inv.adjust_charge_window(charge_start, charge_end, my_predbat.minutes_now)

        if ha.dummy_items.get("switch.inverter_button") != "off":
            print(f"ERROR: {test_name}: cycle {cycle} of an unchanged charge window should not press the button again")
            failed = True

    # A genuine change to the window must commit again.
    ha.dummy_items["switch.inverter_button"] = "off"
    inv.adjust_charge_window(charge_start, charge_end + timedelta(minutes=30), my_predbat.minutes_now)

    if ha.dummy_items.get("switch.inverter_button") != "on":
        print(f"ERROR: {test_name}: a changed charge window must be committed, got {ha.dummy_items.get('switch.inverter_button')}")
        failed = True

    # A failed button press must not be recorded as committed - it has to be retried next cycle.
    saved_press = inv.press_and_poll_button
    try:
        inv.last_committed.pop("charge_window", None)
        inv.press_and_poll_button = lambda side="both", scope=None, commit_key=None, moved=False: False
        inv.adjust_charge_window(charge_start, charge_end, my_predbat.minutes_now)

        attempts = []
        inv.press_and_poll_button = lambda side="both", scope=None, commit_key=None, moved=False, _a=attempts: (_a.append(side), True)[1]
        inv.adjust_charge_window(charge_start, charge_end, my_predbat.minutes_now)

        if not attempts:
            print(f"ERROR: {test_name}: a failed charge commit must be retried on the next cycle, not recorded as done")
            failed = True
    finally:
        inv.press_and_poll_button = saved_press

    # A failed schedule *write* must not be cached as committed either, even when the button press
    # itself succeeds - otherwise later cycles keep rewriting the registers but never press again,
    # leaving the window programmed and uncommitted (the batpred#4711 review point, charge side).
    saved_write = inv.write_and_poll_option
    try:
        inv.last_committed.pop("charge_window", None)
        inv.commit_pending.pop("charge_window", None)
        ha.dummy_items["switch.scheduled_charge_enable"] = "off"
        inv.write_and_poll_option = lambda *args, **kwargs: False
        inv.adjust_charge_window(charge_start, charge_end, my_predbat.minutes_now)

        if "charge_window" in inv.last_committed:
            print(f"ERROR: {test_name}: a failed schedule write must not be recorded as committed")
            failed = True
    finally:
        inv.write_and_poll_option = saved_write

    # ...and the next cycle, with writes working again, must re-commit it.
    ha.dummy_items["switch.inverter_button"] = "off"
    ha.dummy_items["switch.scheduled_charge_enable"] = "off"
    inv.adjust_charge_window(charge_start, charge_end, my_predbat.minutes_now)
    if ha.dummy_items.get("switch.inverter_button") != "on":
        print(f"ERROR: {test_name}: a window whose writes previously failed must be re-committed once they succeed")
        failed = True

    return failed


def test_charge_window_unmapped_minute_entity_commits_once(test_name, ha, inv, my_predbat):
    """
    Regression test for #5126 review: an unmapped charge_start_minute/charge_end_minute entity
    must not permanently poison the commit-once guard.

    adjust_force_export() guards each hour/minute write with `elif start_hour_id:` - if the user's
    config leaves that entity unmapped (falsy), the write is skipped rather than attempted.
    adjust_charge_window() used a plain `else:` instead, so an unmapped entity's write was attempted
    anyway, write_and_poll_option() returned False for it (check_write_entity() fails on a falsy
    entity_id), and schedule_write_ok stayed False forever - so the charge window commit never
    cleared and the button was pressed every single cycle, exactly the #2328/#4712 failure this PR
    exists to fix.
    """
    failed = False
    print("Test: {}".format(test_name))

    unset = object()
    arg_keys = ("charge_start_time", "charge_end_time", "scheduled_charge_enable", "charge_start_hour", "charge_start_minute", "charge_end_hour", "charge_end_minute")
    item_keys = ("select.charge_start_time", "select.charge_end_time", "switch.scheduled_charge_enable", "switch.inverter_button", "time.charge_start_hour", "time.charge_end_hour")
    saved_args = {key: inv.base.args.get(key, unset) for key in arg_keys}
    saved_items = {key: ha.dummy_items.get(key, unset) for key in item_keys}
    saved_fields = (inv.rest_data, inv.inv_charge_time_format, inv.inv_time_button_press, dict(inv.last_committed), dict(inv.commit_pending))

    try:
        failed = _charge_window_unmapped_minute_body(test_name, ha, inv, my_predbat)
    finally:
        for key, value in saved_args.items():
            if value is unset:
                inv.base.args.pop(key, None)
            else:
                inv.base.args[key] = value
        for key, value in saved_items.items():
            if value is unset:
                ha.dummy_items.pop(key, None)
            else:
                ha.dummy_items[key] = value
        inv.rest_data, inv.inv_charge_time_format, inv.inv_time_button_press, inv.last_committed, inv.commit_pending = saved_fields

    return failed


def _charge_window_unmapped_minute_body(test_name, ha, inv, my_predbat):
    """
    Body of test_charge_window_unmapped_minute_entity_commits_once, run inside its state guard.
    """
    failed = False

    inv.rest_data = None
    inv.inv_charge_time_format = "H M"
    inv.inv_time_button_press = True
    inv.last_committed.pop("charge_window", None)
    inv.commit_pending.pop("charge_window", None)

    charge_start = my_predbat.midnight_utc + timedelta(minutes=23 * 60 + 30)
    charge_end = my_predbat.midnight_utc + timedelta(minutes=(5 * 60 + 30) + 24 * 60)

    ha.dummy_items["select.charge_start_time"] = charge_start.strftime("%H:%M:%S")
    ha.dummy_items["select.charge_end_time"] = charge_end.strftime("%H:%M:%S")
    # The inverter never reports the enable switch back as on - same as the stuck-enable scenario,
    # so schedule_changed is driven by that third term rather than by the (unchanged) window times.
    ha.dummy_items["switch.scheduled_charge_enable"] = "off"

    inv.base.args["charge_start_time"] = "select.charge_start_time"
    inv.base.args["charge_end_time"] = "select.charge_end_time"
    inv.base.args["scheduled_charge_enable"] = "switch.scheduled_charge_enable"
    ha.dummy_items["time.charge_start_hour"] = charge_start.strftime("%H:%M:%S")
    ha.dummy_items["time.charge_end_hour"] = charge_end.strftime("%H:%M:%S")
    inv.base.args["charge_start_hour"] = "time.charge_start_hour"
    inv.base.args["charge_end_hour"] = "time.charge_end_hour"
    # The minute entities are left unmapped entirely - the reported config shape.
    inv.base.args.pop("charge_start_minute", None)
    inv.base.args.pop("charge_end_minute", None)

    ha.dummy_items["switch.inverter_button"] = "off"
    inv.adjust_charge_window(charge_start, charge_end, my_predbat.minutes_now)

    if ha.dummy_items.get("switch.inverter_button") != "on":
        print(f"ERROR: {test_name}: first cycle should commit the charge window (button pressed), got {ha.dummy_items.get('switch.inverter_button')}")
        failed = True

    # With the fix, an unmapped minute entity must not poison schedule_write_ok - later cycles of
    # the same unchanged window, with the enable switch still stuck off, must not press again.
    # Before the fix this pressed every single cycle regardless (the reported #2328/#4712 signature).
    for cycle in range(2, 5):
        ha.dummy_items["switch.inverter_button"] = "off"
        ha.dummy_items["switch.scheduled_charge_enable"] = "off"
        inv.adjust_charge_window(charge_start, charge_end, my_predbat.minutes_now)

        if ha.dummy_items.get("switch.inverter_button") != "off":
            print(f"ERROR: {test_name}: cycle {cycle} pressed the button again with unmapped minute entities - schedule_write_ok was poisoned by the unattempted write")
            failed = True

    return failed


def test_commit_scopes_are_independent(test_name, inv):
    """
    The commit-once memory is keyed by scope, not by which button commits it.

    Several scopes share the charge-side button - the charge window, the target SoC, and the window
    disable. Keying the memory by button (the obvious reading of press_and_poll_button()'s `side`)
    would let a target SoC commit overwrite the charge window's record, so the next window commit
    would either be suppressed as a repeat or, worse, a pending window retry would be marked done by
    an unrelated SoC press. Pins that the scopes do not interfere, and that pending is per scope.
    """
    failed = False
    print("Test: {}".format(test_name))

    saved_last_committed = dict(inv.last_committed)
    saved_commit_pending = dict(inv.commit_pending)

    try:
        inv.last_committed.clear()
        inv.commit_pending.clear()

        window = ("01:00:00", "02:00:00", True)
        inv.record_commit("charge_window", window, True)

        # A different scope sharing the same button must not read as already committed...
        if not inv.commit_needed("target_soc", 90):
            print(f"ERROR: {test_name}: target_soc read as committed off the back of a charge_window commit")
            failed = True

        # ...and committing it must not disturb the charge window's record.
        inv.record_commit("target_soc", 90, True)
        if inv.commit_needed("charge_window", window):
            print(f"ERROR: {test_name}: a target_soc commit invalidated the charge_window record")
            failed = True

        # A failed commit leaves only its own scope pending.
        inv.record_commit("target_soc", 80, False)
        if not inv.commit_needed("target_soc", 80):
            print(f"ERROR: {test_name}: a failed target_soc commit did not leave that scope pending")
            failed = True
        if inv.commit_needed("charge_window", window):
            print(f"ERROR: {test_name}: a failed target_soc commit left charge_window pending too")
            failed = True

        # Pending wins over a matching key, so a retry is never suppressed...
        inv.record_commit("charge_window", window, False)
        if not inv.commit_needed("charge_window", window):
            print(f"ERROR: {test_name}: a pending charge_window commit was suppressed by its own matching key")
            failed = True

        # ...and a later success clears it.
        inv.record_commit("charge_window", window, True)
        if inv.commit_needed("charge_window", window):
            print(f"ERROR: {test_name}: a successful retry did not clear the pending flag")
            failed = True
    finally:
        inv.last_committed = saved_last_committed
        inv.commit_pending = saved_commit_pending

    return failed


def test_in_calibration_clears_when_battery_leaves_calibration(test_name, my_predbat, ha):
    """
    Regression test: in_calibration must clear when battery_calibration reports off again.

    refresh_config() only ever sets in_calibration True - there is no matching "set it False" read,
    because most inverter types never configure battery_calibration at all (absent means never
    calibrating). Before Inverter objects persisted, that was fine: in_calibration was reseeded
    False by __init__ every single cycle. With persistence (#4712) a stuck True would never clear
    on its own once the real device left calibration - _init_attribute_defaults() must be the one place
    that still clears it, run once at construction, not on every refresh.
    """
    failed = False
    print("Test: {}".format(test_name))

    unset = object()
    saved_calibration = my_predbat.args.get("battery_calibration", unset)
    saved_inverters = my_predbat.inverters

    try:
        my_predbat.args["battery_calibration"] = "on"
        my_predbat.inverters = []
        if not my_predbat.fetch_inverter_data():
            print(f"ERROR: {test_name}: fetch_inverter_data() failed")
            return True

        if not my_predbat.inverters[0].in_calibration:
            print(f"ERROR: {test_name}: in_calibration should be True while battery_calibration is on")
            failed = True

        my_predbat.args["battery_calibration"] = "off"
        if not my_predbat.fetch_inverter_data():
            print(f"ERROR: {test_name}: fetch_inverter_data() failed after calibration cleared")
            return True

        if my_predbat.inverters[0].in_calibration:
            print(f"ERROR: {test_name}: in_calibration is still True after battery_calibration went off - it is stuck on a persisted object")
            failed = True
    finally:
        if saved_calibration is unset:
            my_predbat.args.pop("battery_calibration", None)
        else:
            my_predbat.args["battery_calibration"] = saved_calibration
        my_predbat.inverters = saved_inverters

    return failed


def test_refresh_failure_keeps_other_inverters(test_name, my_predbat, ha):
    """
    A transient refresh_config() failure on one inverter must not discard the others' state.

    refresh_config() has ways to raise on a live system that have nothing to do with configuration
    being wrong - an entity that reads back None reaching int(), say. Clearing self.inverters there
    threw away every inverter's commit-once state, so the next successful cycle re-committed and
    re-pressed the button on all of them - on Solis a non-volatile write per press, which is the
    thing this PR exists to stop (#5126 review). The construction path still clears, because a
    half-built list is not safe to reuse.
    """
    failed = False
    print("Test: {}".format(test_name))

    saved_inverters = my_predbat.inverters

    try:
        my_predbat.inverters = []
        if not my_predbat.fetch_inverter_data():
            print(f"ERROR: {test_name}: initial fetch_inverter_data() failed")
            return True

        first = my_predbat.inverters[0]
        first.last_committed["charge_window"] = ("marker", "marker", True)
        before = list(my_predbat.inverters)

        saved_refresh = first.refresh_config
        try:
            first.refresh_config = lambda quiet=False: (_ for _ in ()).throw(TypeError("simulated transient read failure"))
            if my_predbat.fetch_inverter_data():
                print(f"ERROR: {test_name}: a refresh_config() failure should make fetch_inverter_data() return False")
                failed = True
        finally:
            first.refresh_config = saved_refresh

        if my_predbat.inverters != before:
            print(f"ERROR: {test_name}: a refresh failure discarded the inverter objects instead of leaving them intact")
            failed = True
        elif first.last_committed.get("charge_window") != ("marker", "marker", True):
            print(f"ERROR: {test_name}: a refresh failure discarded the commit-once state")
            failed = True

        # The next good cycle must reuse the same objects rather than rebuilding.
        if not my_predbat.fetch_inverter_data():
            print(f"ERROR: {test_name}: fetch_inverter_data() failed after the simulated failure cleared")
            failed = True
        elif my_predbat.inverters[0] is not first:
            print(f"ERROR: {test_name}: the inverter was rebuilt after a transient refresh failure")
            failed = True
    finally:
        my_predbat.inverters = saved_inverters

    return failed


def _snapshot_fixture(my_predbat):
    """
    Copy the whole of args and the HA dummy entities, for _restore_fixture().

    Switching the shared fixture to another inverter type runs refresh_config(), whose dummy-entity
    block rewrites args entries (scheduled_charge_enable, charge_limit, the window times and more)
    with Predbat's own sensor ids. Restoring only the keys a test set itself leaves those behind
    for every later test in the module.
    """
    return copy.deepcopy(my_predbat.args), dict(my_predbat.ha_interface.dummy_items)


def _restore_fixture(my_predbat, snapshot):
    """Put back what _snapshot_fixture() copied, in place so existing references stay valid"""
    args, dummy_items = snapshot
    my_predbat.args.clear()
    my_predbat.args.update(args)
    my_predbat.ha_interface.dummy_items.clear()
    my_predbat.ha_interface.dummy_items.update(dummy_items)


def test_inverters_persist_across_cycles(test_name, my_predbat, ha):
    """
    Regression test for issue #4712: the Inverter objects must persist across cycles.

    fetch_inverter_data() used to default to create=True and rebuild them every cycle - more than
    once when the plan was recomputed before execute_plan() - so any state they accumulated was
    wiped before it could be used. That is why #4711's commit-once guard held in the unit tests,
    which reuse one long-lived Inverter, but not in production: a reporter's log on v9.0.3 shows
    377 presses over one night with every register logging "No write needed".

    Also asserts refresh_config() still re-reads runtime-changeable config, so persisting the object
    does not freeze a setting the user can change while Predbat runs.
    """
    failed = False
    print("Test: {}".format(test_name))

    saved_inverters = my_predbat.inverters
    snapshot = _snapshot_fixture(my_predbat)

    try:
        my_predbat.inverters = []
        if not my_predbat.fetch_inverter_data():
            print(f"ERROR: {test_name}: first fetch_inverter_data() failed")
            return True
        first = my_predbat.inverters[0]

        # A marker that only survives if the object itself does.
        first.last_committed["charge_window"] = ("marker", "marker", True)

        for cycle in range(2, 5):
            if not my_predbat.fetch_inverter_data():
                print(f"ERROR: {test_name}: fetch_inverter_data() failed on cycle {cycle}")
                return True
            if my_predbat.inverters[0] is not first:
                print(f"ERROR: {test_name}: cycle {cycle} rebuilt the Inverter instead of reusing it")
                failed = True
                break
            if first.last_committed.get("charge_window") != ("marker", "marker", True):
                print(f"ERROR: {test_name}: cycle {cycle} lost the committed-schedule state")
                failed = True
                break

        # A component whose startup is deferred can set inverter_type after the objects exist.
        # refresh_config() re-reads the type and re-derives every inv_* capability flag from it, so
        # this is absorbed without a rebuild - and must be, since rebuilding would discard the
        # commit-once state and force the redundant commit this guard exists to prevent (#5126
        # review). Asserts the flags actually followed the type, not merely that the object survived.
        my_predbat.args["inverter_type"] = ["GS"]
        if not my_predbat.fetch_inverter_data():
            print(f"ERROR: {test_name}: fetch_inverter_data() failed after a type change")
            return True
        if my_predbat.inverters[0] is not first:
            print(f"ERROR: {test_name}: a changed inverter_type rebuilt the Inverter, discarding its commit state")
            failed = True
        if my_predbat.inverters[0].inverter_type != "GS":
            print(f"ERROR: {test_name}: Inverter has type {my_predbat.inverters[0].inverter_type} after the change, expected GS")
            failed = True
        if my_predbat.inverters[0].inv_charge_time_format != INVERTER_DEF["GS"]["charge_time_format"]:
            print(f"ERROR: {test_name}: capability flags did not follow the type change - inv_charge_time_format is {my_predbat.inverters[0].inv_charge_time_format}")
            failed = True
        if first.last_committed.get("charge_window") != ("marker", "marker", True):
            print(f"ERROR: {test_name}: a type change lost the committed-schedule state")
            failed = True

        # Runtime config must still be re-read on a persisted object.
        my_predbat.args["battery_min_soc"] = 15
        if not my_predbat.fetch_inverter_data():
            print(f"ERROR: {test_name}: fetch_inverter_data() failed after a config change")
            return True
        if my_predbat.inverters[0].reserve_percent_current < 15:
            print(f"ERROR: {test_name}: refresh_config() did not pick up a changed battery_min_soc, got {my_predbat.inverters[0].reserve_percent_current}")
            failed = True
    finally:
        _restore_fixture(my_predbat, snapshot)
        my_predbat.inverters = saved_inverters

    return failed


def test_set_current_from_power_before_battery_voltage_known(test_name, my_predbat):
    """
    Regression test: set_current_from_power() must not crash before update_status() has ever run.

    battery_voltage is seeded to None (not a guessed 52.0) since #4712's __init__ split, precisely
    so a caller that reaches the charge/discharge current path before the inverter's own state was
    fetched - test_force_export_off_does_not_press_every_cycle does exactly this by construction -
    gets an explicit skip rather than a silent divide against a made-up value.
    """
    failed = False
    print("Test: {}".format(test_name))

    snapshot = _snapshot_fixture(my_predbat)

    try:
        my_predbat.args["inverter_type"] = ["GS"]
        inv = Inverter(my_predbat, 0, quiet=True)

        if inv.battery_voltage is not None:
            print(f"ERROR: {test_name}: battery_voltage should be None before update_status() has run, got {inv.battery_voltage}")
            failed = True

        try:
            inv.set_current_from_power("charge", 1000)
        except TypeError as e:
            print(f"ERROR: {test_name}: set_current_from_power() raised {e} instead of skipping cleanly")
            failed = True

        # A 0 reading is no more usable than a missing one
        inv.battery_voltage = 0
        try:
            inv.set_current_from_power("charge", 1000)
        except ZeroDivisionError as e:
            print(f"ERROR: {test_name}: set_current_from_power() raised {e} for a 0 battery_voltage instead of skipping cleanly")
            failed = True
    finally:
        _restore_fixture(my_predbat, snapshot)

    return failed


def _save_inverter_fields(inv):
    """Copy the Inverter fields the commit-guard tests below change, for _restore_inverter_fields()"""
    return (inv.rest_data, inv.inv_charge_time_format, inv.inv_time_button_press, inv.reserve_percent, dict(inv.last_committed), dict(inv.commit_pending))


def _restore_inverter_fields(inv, saved):
    """Put back what _save_inverter_fields() copied"""
    inv.rest_data, inv.inv_charge_time_format, inv.inv_time_button_press, inv.reserve_percent, inv.last_committed, inv.commit_pending = saved


def _setup_hm_charge_window(ha, inv, start, end):
    """
    Wire the shared inverter as an H M, button-press inverter whose charge window registers read start/end.

    The hour and minute registers are time entities (FB00 firmware), so each takes the whole time
    string and every write to them can be checked.
    """
    inv.rest_data = None
    inv.inv_charge_time_format = "H M"
    inv.inv_time_button_press = True
    inv.last_committed.clear()
    inv.commit_pending.clear()
    for side, value in (("start", start), ("end", end)):
        ha.dummy_items["select.charge_{}_time".format(side)] = value
        ha.dummy_items["time.charge_{}_hour".format(side)] = value
        inv.base.args["charge_{}_time".format(side)] = "select.charge_{}_time".format(side)
        inv.base.args["charge_{}_hour".format(side)] = "time.charge_{}_hour".format(side)
        inv.base.args["charge_{}_minute".format(side)] = "time.charge_{}_hour".format(side)
    ha.dummy_items["switch.scheduled_charge_enable"] = "on"
    inv.base.args["scheduled_charge_enable"] = "switch.scheduled_charge_enable"


def _charge_window_cycle(ha, inv, my_predbat, charge_start, charge_end):
    """Run one adjust_charge_window() cycle and report whether it pressed the commit button"""
    ha.dummy_items["switch.inverter_button"] = "off"
    inv.adjust_charge_window(charge_start, charge_end, my_predbat.minutes_now)
    return ha.dummy_items.get("switch.inverter_button") == "on"


def test_charge_window_external_reset_recommits(test_name, ha, inv, my_predbat):
    """
    A charge window put back by something outside Predbat is committed again, once.

    The guard keys on Predbat's intent, which does not change when the vendor app or a firmware
    reset moves the registers - so on its own it rewrote the registers and never pressed, leaving
    the inverter holding the reset window until the plan changed (#5126 review, finding 1). The
    window contains noon, the fixture's clock, so the disable path does not press on its behalf.
    """
    failed = False
    print("Test: {}".format(test_name))
    snapshot = _snapshot_fixture(my_predbat)
    saved = _save_inverter_fields(inv)
    try:
        charge_start = my_predbat.midnight_utc + timedelta(hours=11)
        charge_end = my_predbat.midnight_utc + timedelta(hours=13)
        _setup_hm_charge_window(ha, inv, "11:00:00", "13:00:00")

        presses = [_charge_window_cycle(ha, inv, my_predbat, charge_start, charge_end) for _ in range(2)]

        # The inverter's schedule is reset behind Predbat's back
        ha.dummy_items["select.charge_start_time"] = "00:00:00"
        ha.dummy_items["time.charge_start_hour"] = "00:00:00"
        presses += [_charge_window_cycle(ha, inv, my_predbat, charge_start, charge_end) for _ in range(2)]

        if presses != [True, False, True, False]:
            print("ERROR: {}: presses per cycle {}, expected a commit, silence, a re-commit after the reset, silence".format(test_name, presses))
            failed = True
        if ha.dummy_items.get("time.charge_start_hour") != "11:00:00":
            print("ERROR: {}: the reset start register was not rewritten, reads {}".format(test_name, ha.dummy_items.get("time.charge_start_hour")))
            failed = True
    finally:
        _restore_inverter_fields(inv, saved)
        _restore_fixture(my_predbat, snapshot)
    return failed


def test_charge_window_literal_minute_entity_commits_once(test_name, ha, inv, my_predbat):
    """
    A literal where an entity id is expected is reported, but does not press on every cycle.

    apps.yaml can hold a fixed value where an entity is expected (GH#5003). The H M writes skipped
    only a falsy id, so a literal went to write_and_poll_option(), failed check_write_entity() on
    every cycle, kept the commit pending and pressed the button every 5 minutes (#5126 review,
    finding 3). The warning check_write_entity() gives is still wanted, since only the user can fix it.
    """
    failed = False
    print("Test: {}".format(test_name))
    snapshot = _snapshot_fixture(my_predbat)
    saved = _save_inverter_fields(inv)
    saved_log = inv.base.log
    logged = []
    try:
        charge_start = my_predbat.midnight_utc + timedelta(hours=11)
        charge_end = my_predbat.midnight_utc + timedelta(hours=13)
        _setup_hm_charge_window(ha, inv, "11:00:00", "13:00:00")
        inv.base.args["charge_start_minute"] = 0
        inv.base.args["charge_end_minute"] = "30"
        inv.base.log = lambda message, *args, **kwargs: (logged.append(str(message)), saved_log(message, *args, **kwargs))[1]

        presses = [_charge_window_cycle(ha, inv, my_predbat, charge_start, charge_end) for _ in range(4)]

        if presses != [True, False, False, False]:
            print("ERROR: {}: presses per cycle {}, expected one commit then silence".format(test_name, presses))
            failed = True
        for name in ("charge_start_minute", "charge_end_minute"):
            if not any("write_hm_time_part" in line and name in line for line in logged):
                print("ERROR: {}: the literal {} was not reported".format(test_name, name))
                failed = True
    finally:
        inv.base.log = saved_log
        _restore_inverter_fields(inv, saved)
        _restore_fixture(my_predbat, snapshot)
    return failed


def test_target_soc_external_reset_recommits(test_name, ha, inv, my_predbat):
    """
    A target SoC put back by something outside Predbat is committed again, but a limit the inverter
    never reads back is not pressed on every cycle.

    Two sides of the same guard. The press sits inside "current != target", which is pinned true on
    hardware that never reads the limit back, so the key must suppress it there (#2328). But the key
    alone also suppressed the press after an external reset to 100% that Predbat then corrected,
    leaving the inverter on its old target (#5126 review, finding 1).
    """
    failed = False
    print("Test: {}".format(test_name))
    snapshot = _snapshot_fixture(my_predbat)
    saved = _save_inverter_fields(inv)
    saved_write = inv.write_and_poll_value
    try:
        inv.inv_time_button_press = True
        inv.reserve_percent = 4
        inv.last_committed.clear()
        inv.commit_pending.clear()
        ha.dummy_items["number.charge_limit"] = 100
        inv.base.args["charge_limit"] = "number.charge_limit"

        def cycle():
            """One adjust_battery_target() cycle; True when it pressed"""
            ha.dummy_items["switch.inverter_button"] = "off"
            inv.adjust_battery_target(80)
            return ha.dummy_items.get("switch.inverter_button") == "on"

        presses = [cycle(), cycle()]
        # Reset to 100% behind Predbat's back
        ha.dummy_items["number.charge_limit"] = 100
        presses.append(cycle())
        if presses != [True, False, True]:
            print("ERROR: {}: presses per cycle {}, expected a commit, silence, a re-commit after the reset".format(test_name, presses))
            failed = True

        # Now hardware that accepts the write but never reads it back
        ha.dummy_items["number.charge_limit"] = 100
        inv.write_and_poll_value = lambda *args, **kwargs: False
        stuck = [cycle() for _ in range(3)]
        if any(stuck):
            print("ERROR: {}: a limit that never reads back pressed on cycles {}, expected no presses".format(test_name, stuck))
            failed = True
    finally:
        inv.write_and_poll_value = saved_write
        _restore_inverter_fields(inv, saved)
        _restore_fixture(my_predbat, snapshot)
    return failed


def test_quick_update_skips_refresh(test_name, my_predbat):
    """
    The quick update reads live status only; a plan cycle also refreshes config.

    refresh_config() reaches check_clock_skew() -> auto_restart() and logs the inverter summary.
    Running it from the INVERTER_QUICK_UPDATE_SECONDS path put both into the dashboard loop, several
    times per plan cycle (#5126 review, finding 2).
    """
    failed = False
    print("Test: {}".format(test_name))
    snapshot = _snapshot_fixture(my_predbat)
    saved_inverters = my_predbat.inverters
    try:
        my_predbat.inverters = []
        if not my_predbat.fetch_inverter_data():
            print("ERROR: {}: first fetch_inverter_data() failed".format(test_name))
            return True
        inverter = my_predbat.inverters[0]
        calls = []
        real_refresh = inverter.refresh_config
        real_update = inverter.update_status
        inverter.refresh_config = lambda quiet=False: (calls.append("refresh"), real_refresh(quiet=quiet))[1]
        inverter.update_status = lambda minutes_now, quiet=False: (calls.append("update quiet={}".format(quiet)), real_update(minutes_now, quiet=quiet))[1]

        if not my_predbat.fetch_inverter_data(quick=True):
            print("ERROR: {}: quick fetch_inverter_data() failed".format(test_name))
            return True
        if calls != ["update quiet=True"]:
            print("ERROR: {}: quick update made calls {}, expected only a quiet update_status".format(test_name, calls))
            failed = True

        calls.clear()
        if not my_predbat.fetch_inverter_data():
            print("ERROR: {}: plan-cycle fetch_inverter_data() failed".format(test_name))
            return True
        if calls != ["refresh", "update quiet=False"]:
            print("ERROR: {}: plan cycle made calls {}, expected refresh_config then a verbose update_status".format(test_name, calls))
            failed = True
    finally:
        my_predbat.inverters = saved_inverters
        _restore_fixture(my_predbat, snapshot)
    return failed


def test_export_commit_guard_latches_across_fetches(test_name, my_predbat):
    """
    Through the production entry point, an idle H M inverter commits its export schedule once.

    GS rewrites its H M time registers every cycle, so adjust_force_export() relies on the recorded
    commit to stay quiet. While fetch_inverter_data() rebuilt the Inverter every cycle that record
    was always empty and the button was pressed every cycle - hidden from the other tests here,
    which all reuse one hand-built Inverter (#4712).
    """
    failed = False
    print("Test: {}".format(test_name))
    snapshot = _snapshot_fixture(my_predbat)
    saved_inverters = my_predbat.inverters
    presses = []
    real_press = Inverter.press_and_poll_button
    real_sleep = Inverter.sleep
    # On the class, so a rebuilt object would be counted too
    Inverter.press_and_poll_button = lambda self, side="both", scope=None, commit_key=None, moved=False: (presses.append(side), True)[1]
    Inverter.sleep = lambda self, seconds: None
    try:
        my_predbat.args["inverter_type"] = ["GS"]
        my_predbat.inverters = []
        per_cycle = []
        for cycle in range(1, 6):
            if not my_predbat.fetch_inverter_data():
                print("ERROR: {}: fetch_inverter_data() failed on cycle {}".format(test_name, cycle))
                return True
            before = len(presses)
            my_predbat.inverters[0].adjust_force_export(False)
            per_cycle.append(len(presses) - before)
        if per_cycle != [1, 0, 0, 0, 0]:
            print("ERROR: {}: presses per cycle {}, expected one commit then none".format(test_name, per_cycle))
            failed = True
    finally:
        Inverter.press_and_poll_button = real_press
        Inverter.sleep = real_sleep
        my_predbat.inverters = saved_inverters
        _restore_fixture(my_predbat, snapshot)
    return failed


def test_balance_preserves_zero_rate_readback(my_predbat):
    """A real status refresh must not turn an existing balancing hold into a release.

    The prediction rate has a nonzero minimum, but a zero hardware rate means this battery is
    already held. Exercise status -> snapshot -> balance -> apply after its power reaches zero,
    on both sides, including convergence and a peer that can no longer carry the load/surplus.
    """
    print("Test: balance_preserves_zero_rate_readback")
    failed = False
    fixture = _snapshot_fixture(my_predbat)
    saved_inverters = my_predbat.inverters
    saved_scaling = my_predbat.battery_rate_max_scaling, my_predbat.battery_rate_max_scaling_discharge
    try:
        my_predbat.args["inverter_type"] = ["GE", "GE"]
        my_predbat.args["charge_rate"] = [3000, 3000]
        my_predbat.args["discharge_rate"] = [3000, 3000]
        my_predbat.args.pop("charge_rate_percent", None)
        my_predbat.args.pop("discharge_rate_percent", None)
        inverters = [Inverter(my_predbat, index, quiet=True) for index in range(2)]
        my_predbat.inverters = inverters
        my_predbat.battery_rate_max_scaling = 0.8
        my_predbat.battery_rate_max_scaling_discharge = 0.9
        for inverter in inverters:
            inverter.battery_rate_min = 25 / MINUTE_WATT
            inverter.battery_rate_max_charge = 3000 / MINUTE_WATT
            inverter.battery_rate_max_discharge = 3000 / MINUTE_WATT
            inverter.battery_rate_max_raw = 3000

        from utils import balance_inverters

        for side in ("charge", "discharge"):
            for case, raw_rate, held_power, same_soc, peer_max, expected in (
                ("first hold", 3000, 240, False, 3000, 0),
                ("held with no flow", 0, 0, False, 3000, 0),
                ("held with small flow", 0, 2, False, 3000, 0),
                ("converged", 0, 0, True, 3000, 3000),
                ("peer lacks capacity", 0, 0, False, 1000, 3000),
                ("small nonzero rate is not a hold", 3, 0, False, 3000, 3000),
            ):
                my_predbat.args["charge_rate"] = [3000, raw_rate if side == "charge" else 3000]
                my_predbat.args["discharge_rate"] = [3000, raw_rate if side == "discharge" else 3000]
                for inverter in inverters:
                    inverter.update_status(my_predbat.minutes_now, quiet=True)
                    inverter.in_calibration = False
                    inverter.reserve_percent_current = 10
                    inverter.soc_percent = 72 if same_soc else (71 + inverter.id if side == "charge" else 72 - inverter.id)
                    inverter.battery_power = (-1 if side == "charge" else 1) * (1546 if inverter.id == 0 else held_power)
                    inverter.grid_power = 0
                    inverter.battery_rate_max_charge = (peer_max if inverter.id == 0 else 3000) / MINUTE_WATT
                    inverter.battery_rate_max_discharge = (peer_max if inverter.id == 0 else 3000) / MINUTE_WATT

                # Prediction's minimum and nonzero scaling must retain their existing behaviour.
                model_rate = getattr(inverters[1], side + "_rate_now") * MINUTE_WATT
                expected_model_rate = max(raw_rate * (0.8 if side == "charge" else 0.9), 25)
                if abs(model_rate - expected_model_rate) > 0.001:
                    print("ERROR: {} {} changed prediction rate: {} != {}".format(side, case, model_rate, expected_model_rate))
                    failed = True

                intent = {index: {"charge_rate": None, "discharge_rate": None, "owner": "demand"} for index in range(2)}
                balance_inverters(intent, my_predbat.build_inverter_snapshot(), side == "charge", side == "discharge", False, 1, 1)
                writes = {}
                # Capture the actuator boundary: no mock of status, snapshot, balancing or rate resolution.
                inverters[1].adjust_charge_rate = lambda rate, notify=True: writes.update(charge=rate)
                inverters[1].adjust_discharge_rate = lambda rate, notify=True: writes.update(discharge=rate)
                my_predbat.apply_inverter_rates(inverters[1], intent[1])
                if writes[side] != expected:
                    print("ERROR: {} {} wrote {}W, expected {}W".format(side, case, writes[side], expected))
                    failed = True
    finally:
        my_predbat.inverters = saved_inverters
        my_predbat.battery_rate_max_scaling, my_predbat.battery_rate_max_scaling_discharge = saved_scaling
        _restore_fixture(my_predbat, fixture)
    return failed


def run_inverter_tests(my_predbat_dummy):
    """
    Test the inverter functions
    """
    my_predbat = PredBat()
    my_predbat.states = {}
    my_predbat.reset()
    my_predbat.update_time()
    my_predbat.ha_interface = TestHAInterface()
    my_predbat.ha_interface.history_enable = False
    my_predbat.auto_config()
    # inverter_type no longer defaults to GE, so name it for the tests that never set one
    my_predbat.args["inverter_type"] = ["GE"]
    my_predbat.load_user_config()
    my_predbat.fetch_config_options()
    my_predbat.forecast_minutes = 24 * 60
    my_predbat.minutes_now = 12 * 60  # Pin to noon so time-dependent tests are deterministic
    my_predbat.ha_interface.history_enable = True

    failed = False
    print("**** Running Inverter tests ****")
    failed |= test_foxess_support_discharge_freeze_matches_foxcloud()
    failed |= test_support_feedin_first_is_opt_in()
    failed |= test_has_solis_energy_control_is_opt_in()
    failed |= test_custom_type_respects_configured_time_entity(my_predbat)
    failed |= test_ems_discharge_slot_kept_at_whole_day(my_predbat)
    ha = my_predbat.ha_interface

    time_now = my_predbat.now_utc.strftime("%Y-%m-%dT%H:%M:%S%z")
    dummy_items = {
        "number.charge_rate": 1100,
        "number.discharge_rate": 1500,
        "number.charge_rate_percent": 100,
        "number.discharge_rate_percent": 100,
        "number.charge_limit": 100,
        "select.pause_mode": "Disabled",
        "sensor.battery_capacity": 10.0,
        "sensor.battery_soc": 0.0,
        "sensor.soc_max": 10.0,
        "sensor.soc_kw": 1.0,
        "select.inverter_mode": "Eco",
        "sensor.inverter_time": time_now,
        "switch.restart": False,
        "select.idle_start_time": "00:00",
        "select.idle_end_time": "00:00",
        "sensor.battery_power": 5.0,
        "sensor.pv_power": 1.0,
        "sensor.load_power": 2.0,
        "number.reserve": 4.0,
        "switch.scheduled_charge_enable": "off",
        "switch.scheduled_discharge_enable": "off",
        "select.charge_start_time": "01:11:00",
        "select.charge_end_time": "02:22:00",
        "select.discharge_start_time": "03:33:00",
        "select.discharge_end_time": "04:44:00",
        "sensor.predbat_GE_0_scheduled_discharge_enable": "off",
        "number.discharge_target_soc": 4,
        "switch.inverter_button": False,
        "number.timed_charge_current": 0.0,
        "number.timed_discharge_current": 0.0,
    }
    my_predbat.ha_interface.dummy_items = dummy_items
    my_predbat.args["auto_restart"] = [{"service": "switch/turn_on", "entity_id": "switch.restart"}]
    my_predbat.args["givtcp_rest"] = None
    my_predbat.args["inverter_type"] = ["GE"]
    my_predbat.args["schedule_write_button"] = "switch.inverter_button"
    for entity_id in dummy_items.keys():
        arg_name = entity_id.split(".")[1]
        my_predbat.args[arg_name] = entity_id

    failed |= test_balance_preserves_zero_rate_readback(my_predbat)
    failed |= test_inverter_time_handling(my_predbat, dummy_items)
    failed |= test_inverter_clock_skew_bands(my_predbat)
    failed |= test_inverter_time_space_no_tz_gh2444(my_predbat, dummy_items)

    failed |= test_inverter_update(
        "update1",
        my_predbat,
        dummy_items,
        expect_charge_start_time="01:11:00",
        expect_charge_end_time="02:22:00",
        expect_charge_enable=False,
        expect_discharge_start_time="03:33:00",
        expect_discharge_end_time="04:44:00",
        expect_discharge_enable=True,
        expect_battery_power=5.0,
        expect_pv_power=1.0,
        expect_load_power=2.0,
        expect_soc_kwh=6.0,
        has_discharge_enable_time=False,
    )
    if failed:
        return failed

    failed |= test_inverter_update(
        "update1b",
        my_predbat,
        dummy_items,
        expect_charge_start_time="01:11:00",
        expect_charge_end_time="02:22:00",
        expect_charge_enable=True,
        expect_discharge_start_time="03:33:00",
        expect_discharge_end_time="04:44:00",
        expect_discharge_enable=True,
        expect_battery_power=5.0,
        expect_pv_power=1.0,
        expect_load_power=2.0,
        expect_soc_kwh=6.0,
        has_charge_enable_time=False,
        has_discharge_enable_time=False,
    )
    if failed:
        return failed

    failed |= test_inverter_update(
        "update1c",
        my_predbat,
        dummy_items,
        expect_charge_start_time="02:11:00",
        expect_charge_end_time="01:22:00",
        expect_charge_enable=True,
        expect_discharge_start_time="04:33:00",
        expect_discharge_end_time="03:44:00",
        expect_discharge_enable=True,
        expect_battery_power=5.0,
        expect_pv_power=1.0,
        expect_load_power=2.0,
        expect_soc_kwh=6.0,
        has_discharge_enable_time=False,
    )
    if failed:
        return failed

    failed |= test_inverter_update(
        "update2",
        my_predbat,
        dummy_items,
        expect_charge_start_time="01:11:00",
        expect_charge_end_time="23:22:00",
        expect_charge_enable=True,
        expect_discharge_start_time="03:33:00",
        expect_discharge_end_time="04:44:00",
        expect_discharge_enable=True,
        expect_battery_power=6.0,
        expect_pv_power=1.5,
        expect_load_power=2.5,
        expect_soc_kwh=6.6,
        soc_percent=True,
        has_discharge_enable_time=False,
    )
    if failed:
        return failed

    failed |= test_inverter_update(
        "update3",
        my_predbat,
        dummy_items,
        expect_charge_start_time="01:11:00",
        expect_charge_end_time="23:22:00",
        expect_charge_enable=True,
        expect_discharge_start_time="03:33:00",
        expect_discharge_end_time="04:44:00",
        expect_discharge_enable=True,
        expect_battery_power=6.0,
        expect_pv_power=1.5,
        expect_load_power=2.5,
        expect_soc_kwh=6.6,
        has_discharge_enable_time=False,
    )
    if failed:
        return failed

    failed |= test_inverter_update(
        "update4a",
        my_predbat,
        dummy_items,
        expect_charge_start_time="01:11:00",
        expect_charge_end_time="01:11:00",
        expect_charge_enable=True,
        expect_discharge_start_time="03:33:00",
        expect_discharge_end_time="03:33:00",
        expect_discharge_enable=False,
        expect_battery_power=6.0,
        expect_pv_power=1.5,
        expect_load_power=2.5,
        expect_soc_kwh=6.6,
        has_discharge_enable_time=False,
    )
    if failed:
        return failed

    failed |= test_inverter_update(
        "update4b",
        my_predbat,
        dummy_items,
        expect_charge_start_time="01:11:00",
        expect_charge_end_time="01:11:00",
        expect_charge_enable=False,
        expect_discharge_start_time="03:33:00",
        expect_discharge_end_time="03:33:00",
        expect_discharge_enable=False,
        expect_battery_power=6.0,
        expect_pv_power=1.5,
        expect_load_power=2.5,
        expect_soc_kwh=6.6,
        has_charge_enable_time=False,
        has_discharge_enable_time=False,
    )
    if failed:
        return failed

    failed |= test_battery_scaling_invalid_value_clamped("battery_scaling_invalid_value_clamped", my_predbat)

    failed |= test_inverter_type_required("inverter_type_required", my_predbat)
    if failed:
        return failed

    failed |= test_rest_battery_capacity_fallback("rest_capacity_fallback", my_predbat)
    if failed:
        return failed

    my_predbat.args["givtcp_rest"] = None
    dummy_rest = DummyRestAPI()
    inv = Inverter(my_predbat, 0)
    inv.sleep = dummy_sleep
    inv.update_status(my_predbat.minutes_now)
    my_predbat.inv = inv

    failed |= test_adjust_force_export("adjust_force_export1", ha, inv, dummy_rest, "00:00:00", "00:00:00", False, 4, "11:00:00", "11:30:00", False, has_inv_time_button_press=True, expect_inv_time_button_press=True)
    if failed:
        return failed
    failed |= test_adjust_force_export("adjust_force_export2", ha, inv, dummy_rest, "00:00:00", "00:00:00", False, 4, "11:00:00", "11:30:00", True, has_inv_time_button_press=True, expect_inv_time_button_press=True)
    if failed:
        return failed
    failed |= test_adjust_force_export("adjust_force_export3", ha, inv, dummy_rest, "00:00:00", "00:00:00", False, 10, "11:00:00", "11:30:00", True, has_inv_time_button_press=True, expect_inv_time_button_press=True)
    if failed:
        return failed
    failed |= test_adjust_force_export("adjust_force_export4", ha, inv, dummy_rest, "00:11:00", "01:12:12", True, 10, "11:00:00", "11:30:00", True, has_inv_time_button_press=True, expect_inv_time_button_press=True)
    if failed:
        return failed
    failed |= test_adjust_force_export("adjust_force_export5", ha, inv, dummy_rest, "00:11:00", "01:12:12", True, 4, "11:00:00", "11:30:00", False, has_inv_time_button_press=True, expect_inv_time_button_press=True)
    if failed:
        return failed
    failed |= test_adjust_force_export("adjust_force_export6", ha, inv, dummy_rest, "11:00:00", "11:30:00", True, 4, "11:00:00", "11:30:00", True, has_inv_time_button_press=True, expect_inv_time_button_press=False)
    if failed:
        return failed
    failed |= test_adjust_force_export("adjust_force_export7", ha, inv, dummy_rest, "11:00:00", "11:30:00", True, 4, "11:00:00", "11:30:00", False, has_inv_time_button_press=True, expect_inv_time_button_press=True)
    if failed:
        return failed
    failed |= test_adjust_force_export("adjust_force_export8", ha, inv, dummy_rest, "11:00:00", "11:30:00", False, 4, "11:00:00", "11:30:00", True, has_inv_time_button_press=True, expect_inv_time_button_press=True)
    if failed:
        return failed

    failed |= test_adjust_battery_target("adjust_target50", ha, inv, dummy_rest, 0, 50, True, False, 50, has_inv_time_button_press=True, expect_button_press=True)
    failed |= test_adjust_battery_target("adjust_target0", ha, inv, dummy_rest, 10, 0, True, False, 4, has_inv_time_button_press=True, expect_button_press=True)
    failed |= test_adjust_battery_target("adjust_target100", ha, inv, dummy_rest, 99, 100, True, False, 100, has_inv_time_button_press=True, expect_button_press=True)
    failed |= test_adjust_battery_target("adjust_target100r", ha, inv, dummy_rest, 100, 100, True, False, 100, has_inv_time_button_press=True, expect_button_press=False)  # No change, no button press
    failed |= test_adjust_battery_target("adjust_target0x", ha, inv, dummy_rest, 50, 0, False, True, 50, has_inv_time_button_press=False, expect_button_press=False)  # No button press feature
    if failed:
        return failed

    # Solis Energy Storage Control Switch - FB00 left on "No Grid Charging" by a SolisCloud session froze the battery through a charge slot
    charge = lambda inv: inv.adjust_charge_immediate(100)
    idle = lambda inv: inv.adjust_charge_immediate(0)
    freeze = lambda inv: inv.adjust_charge_immediate(50, freeze=True)
    target = lambda inv: inv.adjust_battery_target(100, isCharging=True, isExporting=False)
    export = lambda inv: inv.adjust_export_immediate(10)
    export_freeze = lambda inv: inv.adjust_export_immediate(50, freeze=True)
    export_idle = lambda inv: inv.adjust_export_immediate(100)
    failed |= test_solis_energy_control("solis_fb00_charge_allows_grid", my_predbat, ha, "GS_fb00", "Self-Use - No Grid Charging", charge, "Backup/Reserve")
    failed |= test_solis_energy_control("solis_fb00_charge_from_self_use", my_predbat, ha, "GS_fb00", "Self-Use", charge, "Backup/Reserve")
    failed |= test_solis_energy_control("solis_fb00_idle_allows_grid", my_predbat, ha, "GS_fb00", "Self-Use - No Grid Charging", idle, "Backup/Reserve")
    failed |= test_solis_energy_control("solis_fb00_already_backup_reserve", my_predbat, ha, "GS_fb00", "Backup/Reserve", charge, "Backup/Reserve")
    failed |= test_solis_energy_control("solis_fb00_unavailable", my_predbat, ha, "GS_fb00", "unavailable", charge, "Backup/Reserve")
    failed |= test_solis_energy_control("solis_fb00_not_configured", my_predbat, ha, "GS_fb00", "Self-Use - No Grid Charging", charge, "Self-Use - No Grid Charging", configured=False)
    failed |= test_solis_energy_control_missing_warnings(my_predbat, ha)
    failed |= test_solis_energy_control("solis_fb00_freeze_blocks_grid", my_predbat, ha, "GS_fb00", "Backup/Reserve", freeze, "Backup/Reserve - No Grid Charging")
    failed |= test_solis_energy_control("solis_fb00_freeze_already_blocked", my_predbat, ha, "GS_fb00", "Backup/Reserve - No Grid Charging", freeze, "Backup/Reserve - No Grid Charging")
    failed |= test_solis_energy_control("solis_fb00_freeze_export_feed_in", my_predbat, ha, "GS_fb00", "Backup/Reserve", export_freeze, "Feed-in priority - No Grid Charging")
    failed |= test_solis_energy_control("solis_fb00_export_restores_backup_reserve", my_predbat, ha, "GS_fb00", "Feed-in priority - No Grid Charging", export, "Backup/Reserve")
    failed |= test_solis_energy_control("solis_fb00_export_idle_leaves_switch", my_predbat, ha, "GS_fb00", "Backup/Reserve - No Grid Charging", export_idle, "Backup/Reserve - No Grid Charging")
    failed |= test_solis_energy_control("solis_fb00_battery_target_leaves_switch", my_predbat, ha, "GS_fb00", "Self-Use - No Grid Charging", target, "Self-Use - No Grid Charging")
    failed |= test_solis_energy_control("solis_gs_charge_timed", my_predbat, ha, "GS", "Self-Use - No Timed Charge/Discharge", target, "Self-Use")
    failed |= test_solis_energy_control("solis_gs_already_timed", my_predbat, ha, "GS", "Self-Use", target, "Self-Use")
    failed |= test_solis_energy_control("solis_gs_unavailable", my_predbat, ha, "GS", "unavailable", target, "Self-Use")
    failed |= test_solis_energy_control("solis_gs_charge_immediate_leaves_switch", my_predbat, ha, "GS", "Self-Use - No Timed Charge/Discharge", charge, "Self-Use - No Timed Charge/Discharge")
    failed |= test_solis_energy_control("solis_gs_export_immediate_leaves_switch", my_predbat, ha, "GS", "Self-Use - No Timed Charge/Discharge", export_freeze, "Self-Use - No Timed Charge/Discharge")
    # Discharging to a Hold charging target (#5937): execute_plan clears the window (disable_charge_window writes 00:00-00:00) and, as GS has
    # no target SoC, writes a 0% target while still charging, which reaches mimic_target_soc at the reserve. Above a reserve of more than 0% the
    # timed charge bit goes off too. With set_reserve_min at 0 it takes the eco branch and leaves the bit on, as Demand does; the cleared window
    # is then what keeps the battery from charging
    discharge_to_target = lambda inv: inv.adjust_battery_target(0, isCharging=True, isExporting=False)
    failed |= test_solis_energy_control("solis_gs_discharge_to_target", my_predbat, ha, "GS", "Self-Use", discharge_to_target, "Self-Use - No Timed Charge/Discharge")
    failed |= test_solis_gs_current_hold(my_predbat, ha)
    if failed:
        return failed

    # Test rest_enableChargeTarget directly: enable=True passes first try
    failed |= test_rest_enable_charge_target(
        "rest_enable_charge_target_enable",
        ha,
        inv,
        dummy_rest,
        enable=True,
        expect_commands=[["dummy/enableChargeTarget", {"state": "enable"}]],
    )
    # enable=False passes first try (default Enable_Charge_Target is "disable")
    failed |= test_rest_enable_charge_target(
        "rest_enable_charge_target_disable",
        ha,
        inv,
        dummy_rest,
        enable=False,
        expect_commands=[["dummy/enableChargeTarget", {"state": "disable"}]],
    )
    # Retry logic: first response is wrong, second is correct — expect 2 commands
    failed |= test_rest_enable_charge_target(
        "rest_enable_charge_target_retry",
        ha,
        inv,
        dummy_rest,
        enable=True,
        expect_commands=[
            ["dummy/enableChargeTarget", {"state": "enable"}],
            ["dummy/enableChargeTarget", {"state": "enable"}],
        ],
        queued_rest_states=["disable", "enable"],
    )
    # Guard no-op: already in the target state, no command sent
    failed |= test_rest_enable_charge_target(
        "rest_enable_charge_target_noop",
        ha,
        inv,
        dummy_rest,
        enable=True,
        expect_commands=[],
        initial_state="enable",
    )
    if failed:
        return failed

    # Test charge_limit_enable switch is written when charge limit changes
    failed |= test_adjust_battery_target_charge_limit_enable("charge_limit_enable_written", my_predbat, ha, inv, 50, 80, 80, True)
    if failed:
        return failed

    # Test charge_limit_enable switch is NOT written when charge limit is unchanged
    failed |= test_adjust_battery_target_charge_limit_enable("charge_limit_enable_no_write", my_predbat, ha, inv, 80, 80, 80, False)
    if failed:
        return failed

    failed |= test_adjust_inverter_mode("adjust_mode_eco2", ha, inv, dummy_rest, "Eco", "Eco", "Eco")
    failed |= test_adjust_inverter_mode("adjust_mode_eco3", ha, inv, dummy_rest, "Eco (Paused)", "Eco", "Eco (Paused)")
    failed |= test_adjust_inverter_mode("adjust_mode_export1", ha, inv, dummy_rest, "Eco (Paused)", "Timed Export", "Timed Export")
    failed |= test_adjust_inverter_mode("adjust_mode_export2", ha, inv, dummy_rest, "Timed Export", "Timed Export", "Timed Export")
    if failed:
        return failed

    # Test GE eco toggle mode (inv_has_ge_eco_toggle=True, used by GEC inverter type)
    # force_export=False -> eco switch "on"; force_export=True -> eco switch "off"
    failed |= test_adjust_ge_eco_toggle("eco_toggle_enable_eco", ha, inv, "off", False, "on")
    failed |= test_adjust_ge_eco_toggle("eco_toggle_force_export", ha, inv, "on", True, "off")
    failed |= test_adjust_ge_eco_toggle("eco_toggle_no_change_eco", ha, inv, "on", False, "on")
    failed |= test_adjust_ge_eco_toggle("eco_toggle_no_change_export", ha, inv, "off", True, "off")
    failed |= test_adjust_ge_eco_toggle_missing_entity("eco_toggle_missing_entity_unset_enable", inv, False, "unset", True)
    failed |= test_adjust_ge_eco_toggle_missing_entity("eco_toggle_missing_entity_unset_export", inv, True, "unset", True)
    failed |= test_adjust_ge_eco_toggle_missing_entity("eco_toggle_missing_entity_none_enable", inv, False, None, False)
    failed |= test_adjust_ge_eco_toggle_missing_entity("eco_toggle_missing_entity_none_export", inv, True, None, False)
    failed |= test_adjust_ge_eco_toggle_warns_once(ha, inv)
    failed |= test_adjust_pause_mode_writes_the_window("pause_window_write", ha, inv)
    failed |= test_adjust_pause_mode_gives_up_without_entities("pause_give_up", ha, inv)
    failed |= test_fox_no_predbat_inverter_mode_control("fox_no_predbat_inverter_mode_control", my_predbat)
    failed |= test_reading_interval_from_poll_setting("reading_interval_from_poll_setting", my_predbat)
    if failed:
        return failed

    failed |= test_adjust_charge_rate("adjust_charge_rate1", ha, inv, dummy_rest, 0, 200.1, 200)
    if failed:
        return failed
    failed |= test_adjust_charge_rate("adjust_charge_rate2", ha, inv, dummy_rest, 0, 100, 0)
    if failed:
        return failed
    failed |= test_adjust_charge_rate("adjust_charge_rate3", ha, inv, dummy_rest, 200, 0, 0)
    failed |= test_adjust_charge_rate("adjust_charge_rate4", ha, inv, dummy_rest, 100, 0, 100)
    failed |= test_adjust_charge_rate("adjust_charge_rate5", ha, inv, dummy_rest, 200, 210, 200)
    if failed:
        return failed

    failed |= test_adjust_charge_rate("adjust_discharge_rate1", ha, inv, dummy_rest, 0, 250.1, 250, discharge=True)
    failed |= test_adjust_charge_rate("adjust_discharge_rate2", ha, inv, dummy_rest, 250, 0, 0, discharge=True)
    failed |= test_adjust_charge_rate("adjust_discharge_rate3", ha, inv, dummy_rest, 200, 210, 200, discharge=True)
    if failed:
        return failed

    # #5324: GivEnergy stores the rate as a whole percent of capacity, so 1300W reads back 1206W
    failed |= test_rate_tolerances("rate_tolerances", inv)
    failed |= test_custom_inverter_def_drops_rate_step("custom_inverter_def_drops_rate_step", my_predbat, ha)
    failed |= test_discharge_window_service_write_delay("discharge_window_service_write_delay", my_predbat, ha)
    failed |= test_hub_midnight_capability_from_entity("hub_midnight_capability_from_entity", my_predbat, ha)
    failed |= test_rate_step_from_charge_rate_entity("rate_step_from_charge_rate_entity", my_predbat, ha)
    failed |= test_grid_charge_only_disables_discharge_freeze("grid_charge_only_disables_discharge_freeze", my_predbat, ha)
    failed |= test_rate_control_is_per_inverter("rate_control_is_per_inverter", my_predbat, ha)
    failed |= test_rate_write_quantised("rate_write_quantised_charge", ha, inv, 2600, 1300, 1, 1206)
    failed |= test_rate_write_quantised("rate_write_quantised_charge_settled", ha, inv, 1206, 1300, 0, 1206)
    failed |= test_rate_write_quantised("rate_write_quantised_charge_next_step", ha, inv, 1206, 1350, 1, 1341)
    failed |= test_rate_write_quantised("rate_write_quantised_discharge", ha, inv, 2600, 1300, 1, 1206, discharge=True)
    failed |= test_rate_write_quantised("rate_write_quantised_discharge_settled", ha, inv, 1206, 1300, 0, 1206, discharge=True)
    # Rounding is always down, so a rate held above the request is never quantisation - still written
    failed |= test_rate_write_quantised("rate_write_quantised_hold_from_one_step", ha, inv, 134, 0, 1, 0, rate_max=2600)
    failed |= test_rate_write_quantised("rate_write_quantised_step_down", ha, inv, 1341, 1210, 1, 1206)
    failed |= test_rate_write_quantised("rate_write_quantised_discharge_hold_from_one_step", ha, inv, 134, 0, 1, 0, discharge=True, rate_max=2600)
    if failed:
        return failed

    # #4415: timed_charge_current/timed_discharge_current must be re-asserted every call, not
    # just when the rate itself changes
    failed |= test_current_reasserted_on_unchanged_rate("current_reassert_charge", ha, inv, 0, 200)
    failed |= test_current_reasserted_on_unchanged_rate("current_reassert_discharge", ha, inv, 0, 250, discharge=True)
    failed |= test_export_cap_rounds_current_down(ha, inv)
    # #6688: 2171 W is 13.85% of 15.67 kWh; the cap is written as 13% (2037 W), never held at 14% (2193 W)
    failed |= test_export_cap_rate_step("export_cap_step_nearest", ha, inv, 3000, 2171, 15664, "nearest", True, 1, 2036)
    failed |= test_export_cap_rate_step("export_cap_step_floor", ha, inv, 3000, 2171, 15664, "floor", True, 1, 2036)
    # The inverter's capacity 0.5% over Predbat's holds 13% a few watts over the written step: its own rounding, accepted
    failed |= test_export_cap_rate_step("export_cap_step_capacity_over", ha, inv, 3000, 2171, 15750, "nearest", True, 1, 2047)
    # Already on the step below the ceiling: no write
    failed |= test_export_cap_rate_step("export_cap_step_already_held", ha, inv, 2036, 2171, 15664, "nearest", True, 0, 2036)
    # A cap a fraction under a step (13% is 2037.1 W) goes to the step below it
    failed |= test_export_cap_rate_step("export_cap_step_just_under", ha, inv, 3000, 2037, 15670, "nearest", True, 1, 1880)
    # A cap exactly on a whole-watt step (10% of 10 kWh) stays on it; 1 W under goes to the step below
    failed |= test_export_cap_rate_step("export_cap_step_exact", ha, inv, 3000, 1000, 10000, "nearest", True, 1, 1000, nominal_capacity=10.0)
    failed |= test_export_cap_rate_step("export_cap_step_one_under", ha, inv, 3000, 999, 10000, "nearest", True, 1, 900, nominal_capacity=10.0)
    # The inverter's capacity 2% over Predbat's rounds the written 13% up past a 2040 W cap (2080 W): still a failed cap
    failed |= test_export_cap_rate_step("export_cap_step_over_ceiling", ha, inv, 3000, 2040, 16000, "nearest", False, 10, 2080)
    # Under one step: held at 0
    failed |= test_export_cap_rate_step("export_cap_step_below_one", ha, inv, 3000, 150, 15664, "nearest", True, 1, 0)
    # An inverter still holding the uncapped rate is still a failed cap
    failed |= test_export_cap_rate_step("export_cap_step_stuck", ha, inv, 3000, 2171, 15664, "nearest", False, 10, 3000, stuck=True)
    failed |= test_limit_export_rate("limit_export_rate", inv)
    if failed:
        return failed

    failed |= test_adjust_reserve("adjust_reserve1", ha, inv, dummy_rest, 4, 50, reserve_max=100)
    failed |= test_adjust_reserve("adjust_reserve2", ha, inv, dummy_rest, 50, 0, 4, reserve_max=100)
    failed |= test_adjust_reserve("adjust_reserve3", ha, inv, dummy_rest, 20, 100, reserve_max=100)
    failed |= test_adjust_reserve("adjust_reserve4", ha, inv, dummy_rest, 20, 100, 98, reserve_min=4, reserve_max=98)
    failed |= test_adjust_reserve("adjust_reserve5", ha, inv, dummy_rest, 50, 0, 0, reserve_min=0, reserve_max=100)
    if failed:
        return failed

    # GH#4826: a device-published register floor above Predbat's requested target must be honoured
    # so the write converges instead of retrying the unreachable target forever
    failed |= test_adjust_reserve_device_bounds("adjust_reserve_device_min1", ha, inv, 5, 4, device_min=5, device_max=100, expect_reserve=5)
    failed |= test_adjust_reserve_device_bounds("adjust_reserve_device_min2", ha, inv, 3, 4, device_min=5, device_max=100, expect_reserve=5)
    failed |= test_adjust_reserve_device_bounds("adjust_reserve_device_max1", ha, inv, 10, 80, device_min=4, device_max=50, expect_reserve=50)
    failed |= test_adjust_reserve_device_bounds("adjust_reserve_device_no_bounds", ha, inv, 4, 10, device_min=None, device_max=None, expect_reserve=10)
    # A fractional floor must not round down to a value under it, or the write is clamped and
    # confirmed to something else and never converges
    failed |= test_adjust_reserve_device_bounds("adjust_reserve_device_min_fractional", ha, inv, 4, 4, device_min=4.2, device_max=100, expect_reserve=5)
    if failed:
        return failed

    # GH#4908: percentage-rated GivEnergy models publish no absolute charge power register, so the
    # rate must come from battery_rate_max rather than the 2600W fallback - without regressing the
    # models that do have one, where the register's own maximum stays authoritative
    failed |= test_battery_rate_max_source("battery_rate_max_charge_rate_entity", my_predbat, ha, "GEC", "number.charge_rate", charge_rate_max=3000, battery_rate_max_arg="sensor.battery_rate_max", expect_rate_raw=3000)
    failed |= test_battery_rate_max_source("battery_rate_max_percent_only", my_predbat, ha, "GEC", None, charge_rate_max=None, battery_rate_max_arg="sensor.battery_rate_max", expect_rate_raw=9984)
    failed |= test_battery_rate_max_source("battery_rate_max_percent_only_ge", my_predbat, ha, "GE", None, charge_rate_max=None, battery_rate_max_arg="sensor.battery_rate_max", expect_rate_raw=9984)
    failed |= test_battery_rate_max_source("battery_rate_max_no_source", my_predbat, ha, "GEC", None, charge_rate_max=None, battery_rate_max_arg=None, expect_rate_raw=2600)
    failed |= test_inverter_reserve_max_forms(my_predbat)
    if failed:
        return failed

    # GH#4940: with the SolisCloud automatic bindings each direction is planned at its own limit, and
    # an apps.yaml limit (the reporter's own 2500/5000) still caps it
    failed |= test_solis_cloud_rate_limits("solis_cloud_rate_limits_auto", my_predbat, ha, {}, expect_charge=2647, expect_discharge=5559, expect_export=5559)
    failed |= test_solis_cloud_rate_limits("solis_cloud_rate_limits_user", my_predbat, ha, {"inverter_limit_charge": 2500, "inverter_limit_discharge": 5000}, expect_charge=2500, expect_discharge=5000, expect_export=5000)
    if failed:
        return failed

    # GH#4953: the plan must be built to the same floor the write is clamped to, or it counts on
    # capacity the inverter will never release
    failed |= test_reserve_model_device_bounds("reserve_model_device_min", my_predbat, ha, set_reserve_min=4, device_min=5, device_max=100, expect_reserve_percent=5)
    # A fractional bound rounds towards the value the register accepts, not to nearest: 4.2 must
    # become 5, since modelling or writing 4 is under the device's floor
    failed |= test_reserve_model_device_bounds("reserve_model_device_min_fractional", my_predbat, ha, set_reserve_min=4, device_min=4.2, device_max=100, expect_reserve_percent=5)
    failed |= test_reserve_model_device_bounds("reserve_model_device_max_fractional", my_predbat, ha, set_reserve_min=100, device_min=5, device_max=99.7, expect_reserve_percent=99)
    failed |= test_reserve_model_device_bounds("reserve_model_device_min_below_config", my_predbat, ha, set_reserve_min=10, device_min=5, device_max=100, expect_reserve_percent=10)
    failed |= test_reserve_model_device_bounds("reserve_model_device_max", my_predbat, ha, set_reserve_min=60, device_min=5, device_max=50, expect_reserve_percent=50)
    failed |= test_reserve_model_device_bounds("reserve_model_no_bounds", my_predbat, ha, set_reserve_min=4, device_min=None, device_max=None, expect_reserve_percent=4)
    # The floor is the device's, not a policy, so it applies with set_reserve_enable off too
    failed |= test_reserve_model_device_bounds("reserve_model_device_min_no_set_reserve", my_predbat, ha, set_reserve_min=4, device_min=5, device_max=100, expect_reserve_percent=5, set_reserve_enable=False)
    if failed:
        return failed

    # GH#5003: a hard-wired reserve percentage - what templates/huawei.yaml and templates/sofar.yaml
    # ship, since those inverters have no reserve register - must not be read as an entity id, which
    # raised inside __init__ and failed inverter creation outright
    failed |= test_reserve_literal_value("reserve_literal_huawei", my_predbat, ha, "HU", [12], expect_reserve_percent=4, expect_reserve_percent_current=12)
    failed |= test_reserve_literal_value("reserve_literal_below_battery_min", my_predbat, ha, "HU", [1], expect_reserve_percent=4, expect_reserve_percent_current=4)
    # On a type that does have a reserve register the literal is kept as the current setting rather
    # than being replaced by a dummy entity, so it is what gets modelled when set_reserve_enable is off
    failed |= test_reserve_literal_value("reserve_literal_ge", my_predbat, ha, "GE", [12], expect_reserve_percent=12, expect_reserve_percent_current=12, set_reserve_enable=False)
    # An entity id is still resolved as one, rather than everything being treated as a literal
    failed |= test_reserve_literal_value("reserve_entity_still_read", my_predbat, ha, "GE", ["number.reserve"], expect_reserve_percent=4, expect_reserve_percent_current=4, set_reserve_enable=False)
    if failed:
        return failed

    # GH#5850: the dummy reserve of a type with no reserve register holds a percent, both when it is
    # first created and when an earlier version already seeded it with the kWh reserve
    failed |= test_reserve_dummy_percent("reserve_dummy_seeded_percent", my_predbat, ha)
    failed |= test_reserve_dummy_percent("reserve_dummy_kwh_seed_corrected", my_predbat, ha, stale_state=5.0)
    # GH#5995: set_reserve_min publishes the reserve floor as its min, both up and back down
    failed |= test_reserve_min_published_floor("reserve_min_published_floor", my_predbat, ha)
    failed |= test_battery_min_soc_is_reserve_entity("battery_min_soc_is_reserve_entity", my_predbat, ha)
    if failed:
        return failed

    # GH#5003: the same fixed value must be a warning rather than a crash wherever it reaches a read
    # or a write, not only on the reserve path that reported it
    failed |= test_state_wrapper_non_entity("state_wrapper_non_entity", my_predbat)
    failed |= test_write_and_poll_non_entity("write_and_poll_non_entity", my_predbat, inv)
    if failed:
        return failed

    # First scenario of the run, so nothing has been committed yet and the window is committed once -
    # the same post-restart commit the export side has had since #4000. It used to be suppressed here
    # only because new == old and the enable happened to read back "on", which is exactly the
    # observed-state reasoning that never settles on hardware that does not read writes back (#2328).
    failed |= test_adjust_charge_window("adjust_charge_window1", ha, inv, dummy_rest, "00:00:00", "00:00:00", True, "00:00:00", "00:00:00", my_predbat.minutes_now, has_inverter_time_button_press=True, expect_inverter_time_button_press=True)
    failed |= test_adjust_charge_window("adjust_charge_window2", ha, inv, dummy_rest, "00:00:00", "00:00:00", False, "00:00:00", "23:00:00", my_predbat.minutes_now, has_inverter_time_button_press=True, expect_inverter_time_button_press=True)
    failed |= test_adjust_charge_window("adjust_charge_window3", ha, inv, dummy_rest, "00:00:00", "00:00:00", True, "00:00:00", "23:00:00", my_predbat.minutes_now, has_inverter_time_button_press=True, expect_inverter_time_button_press=True)
    failed |= test_adjust_charge_window("adjust_charge_window4", ha, inv, dummy_rest, "00:00:00", "00:00:00", False, "01:12:00", "23:12:00", my_predbat.minutes_now, has_inverter_time_button_press=True, expect_inverter_time_button_press=True)
    failed |= test_adjust_charge_window("adjust_charge_window5", ha, inv, dummy_rest, "00:00:00", "00:00:00", True, "01:12:00", "23:12:00", my_predbat.minutes_now, has_inverter_time_button_press=True, expect_inverter_time_button_press=True)
    failed |= test_adjust_charge_window("adjust_charge_window6", ha, inv, dummy_rest, "00:00:00", "00:00:00", True, "01:12:00", "23:12:00", my_predbat.minutes_now, short=True, has_inverter_time_button_press=True, expect_inverter_time_button_press=True)
    # Each scenario clears the commit memory (see the helper), so this is a first commit of that
    # window and presses once; the guard's suppression of a genuine repeat cycle is covered by
    # charge_window_stuck_enable_button_once and charge_window_unmapped_minute_entity_commits_once.
    failed |= test_adjust_charge_window("adjust_charge_window7", ha, inv, dummy_rest, "00:11:00", "00:12:00", True, "00:11:00", "00:12:00", my_predbat.minutes_now, short=True, has_inverter_time_button_press=True, expect_inverter_time_button_press=True)
    failed |= test_adjust_charge_window("adjust_charge_window7", ha, inv, dummy_rest, "00:11:00", "00:12:00", False, "00:11:00", "00:12:00", my_predbat.minutes_now, short=True, has_inverter_time_button_press=True, expect_inverter_time_button_press=True)

    # Test midnight-spanning windows - verify charge_start_time_minutes and charge_end_time_minutes are calculated correctly
    # Normal window (end > start): no adjustment, minutes_now=600 (10:00), start=11:00 (660), end=14:00 (840)
    failed |= test_adjust_charge_window(
        "adjust_charge_window_normal",
        ha,
        inv,
        dummy_rest,
        "00:00:00",
        "00:00:00",
        True,
        "11:00:00",
        "14:00:00",
        600,
        has_inverter_time_button_press=True,
        expect_inverter_time_button_press=True,
        expect_charge_start_time_minutes=660,
        expect_charge_end_time_minutes=840,
    )

    # Midnight span - past midnight but before end: start=23:00 (1380), end=02:00 (120), minutes_now=60 (01:00)
    # Since end (120) > minutes_now (60), start should be moved back: start=-60 (23:00 - 24*60), end=120
    failed |= test_adjust_charge_window(
        "adjust_charge_window_midnight_before_end",
        ha,
        inv,
        dummy_rest,
        "00:00:00",
        "00:00:00",
        True,
        "23:00:00",
        "02:00:00",
        60,
        has_inverter_time_button_press=True,
        expect_inverter_time_button_press=True,
        expect_charge_start_time_minutes=-60,
        expect_charge_end_time_minutes=120,
    )

    # Midnight span - end has passed: start=23:00 (1380), end=02:00 (120), minutes_now=600 (10:00)
    # Since end (120) < minutes_now (600), end should be moved forward: start=1380, end=120+1440=1560
    failed |= test_adjust_charge_window(
        "adjust_charge_window_midnight_end_passed",
        ha,
        inv,
        dummy_rest,
        "00:00:00",
        "00:00:00",
        True,
        "23:00:00",
        "02:00:00",
        600,
        has_inverter_time_button_press=True,
        expect_inverter_time_button_press=True,
        expect_charge_start_time_minutes=1380,
        expect_charge_end_time_minutes=1560,
    )

    # Window entirely in the past: start=01:00 (60), end=02:00 (120), minutes_now=600 (10:00)
    # Since end (120) < minutes_now (600), both should be moved forward: start=60+1440=1500, end=120+1440=1560
    failed |= test_adjust_charge_window(
        "adjust_charge_window_past_window",
        ha,
        inv,
        dummy_rest,
        "00:00:00",
        "00:00:00",
        True,
        "01:00:00",
        "02:00:00",
        600,
        has_inverter_time_button_press=True,
        expect_inverter_time_button_press=True,
        expect_charge_start_time_minutes=1500,
        expect_charge_end_time_minutes=1560,
    )

    if failed:
        return failed

    failed |= test_disable_charge_window("disable_charge_window1", ha, inv, dummy_rest, "01:12:00", "23:12:00", True, my_predbat.minutes_now, has_charge_enable_time=True, has_inverter_time_button_press=True, expect_inverter_time_button_press=True)
    if failed:
        return failed
    failed |= test_disable_charge_window("disable_charge_window2", ha, inv, dummy_rest, "01:12:00", "23:12:00", False, my_predbat.minutes_now, has_charge_enable_time=True, has_inverter_time_button_press=True, expect_inverter_time_button_press=False)
    if failed:
        return failed
    failed |= test_disable_charge_window("disable_charge_window3", ha, inv, dummy_rest, "00:00:00", "00:00:00", True, my_predbat.minutes_now, has_charge_enable_time=True, has_inverter_time_button_press=True, expect_inverter_time_button_press=True)
    if failed:
        return failed
    failed |= test_disable_charge_window("disable_charge_window4", ha, inv, dummy_rest, "00:00:00", "00:00:00", False, my_predbat.minutes_now, has_charge_enable_time=True, has_inverter_time_button_press=True, expect_inverter_time_button_press=False)
    if failed:
        return failed

    failed |= test_call_service_template_retry("test_service_retry", my_predbat, inv)
    failed |= test_call_service_template_per_inverter("test_service_per_inverter", my_predbat, inv)
    failed |= test_call_service_template("test_service_simple1", my_predbat, inv, service_name="test_service", domain="charge", data={"test": "data"}, extra_data={"extra": "data"})
    failed |= test_call_service_template("test_service_simple2", my_predbat, inv, service_name="test_service", domain="charge", data={"test": "data"}, extra_data={"extra": "data"}, clear=False, repeat=True)
    failed |= test_call_service_template("test_service_simple3", my_predbat, inv, service_name="test_service", domain="discharge", data={"test": "data"}, extra_data={"extra": "data"}, clear=False)
    failed |= test_call_service_template("test_service_simple4", my_predbat, inv, service_name="test_service", domain="charge", data={"test": "data"}, extra_data={"extra": "data"}, clear=False, repeat=True)
    failed |= test_call_service_template("test_service_simple5", my_predbat, inv, service_name="test_service", domain="charge", data={"test": "data"}, extra_data={"extra": "data2"}, clear=False, repeat=False)
    failed |= test_call_service_template("test_service_simple6", my_predbat, inv, service_name="test_service", domain="charge", data={"test": "data"}, extra_data={"extra_dummy": "data2"}, clear=False, repeat=False)
    if failed:
        return failed

    failed |= test_call_service_template(
        "test_service_complex1",
        my_predbat,
        inv,
        service_name="complex_service",
        domain="charge",
        data={"test": "data"},
        extra_data={"extra": "extra_data"},
        service_template={"service": "funny", "dummy": "22", "extra": "{extra}"},
        expected_result=[["funny", {"dummy": "22", "extra": "extra_data"}]],
        clear=False,
    )
    failed |= test_call_service_template(
        "test_service_complex2", my_predbat, inv, service_name="complex_service", domain="charge", data={"test": "data"}, extra_data={"extra": "extra_data"}, service_template={"service": "funny", "dummy": "22", "extra": "{extra}"}, clear=False, repeat=True
    )
    failed |= test_call_service_template(
        "test_service_complex3",
        my_predbat,
        inv,
        service_name="complex_service",
        domain="charge",
        data={"test": "data"},
        extra_data={"extra": "extra_data"},
        service_template={"service": "funny", "dummy": "22", "extra": "{extra}", "always": True},
        expected_result=[["funny", {"dummy": "22", "extra": "extra_data"}]],
        clear=False,
        repeat=False,
        twice=False,
    )

    # Explicit falsy service parameters are meaningful; only unresolved/None values are omitted.
    failed |= test_call_service_template(
        "test_service_template_falsy_values",
        my_predbat,
        inv,
        service_name="complex_service",
        domain="charge",
        data={"test": "data"},
        service_template={
            "service": "funny",
            "boolean_false": False,
            "integer_zero": 0,
            "float_zero": 0.0,
            "empty_string": "",
            "empty_dict": {},
            "boolean_true": True,
            "explicit_none": None,
            "unresolved": "{__predbat_missing_service_arg_regression__}",
        },
        expected_result=[
            [
                "funny",
                {
                    "boolean_false": False,
                    "integer_zero": 0,
                    "float_zero": 0.0,
                    "empty_string": "",
                    "empty_dict": {},
                    "boolean_true": True,
                },
            ]
        ],
        clear=True,
        twice=False,
    )
    service_template = """
charge_start_service:
  - service: select.select_option
    entity_id: select.inverter1_work_mode
    option: "Force Charge"
  - service: select.select_option
    entity_id: select.inverter2_work_mode
    option: "Force Charge"
"""
    decoded_template = yaml.safe_load(service_template)
    print("Decoded template: {}".format(decoded_template))
    failed |= test_call_service_template(
        "test_service_complex4",
        my_predbat,
        inv,
        service_name="charge_start_service",
        domain="charge",
        service_template=decoded_template.get("charge_start_service"),
        expected_result=[["select/select_option", {"entity_id": "select.inverter1_work_mode", "option": "Force Charge"}], ["select/select_option", {"entity_id": "select.inverter2_work_mode", "option": "Force Charge"}]],
        clear=False,
        repeat=False,
        twice=False,
    )

    if failed:
        return failed

    my_predbat.args["extra"] = "42"
    failed |= test_call_service_template(
        "test_service_complex4",
        my_predbat,
        inv,
        service_name="complex_service",
        domain="charge",
        data={"test": "data"},
        extra_data={"extra": "extra_data"},
        service_template={"service": "funny", "dummy": "22", "extra": "{extra}"},
        expected_result=[["funny", {"dummy": "22", "extra": "extra_data"}]],
        clear=True,
    )

    dummy_yaml = """
    service: select.select_option
    entity_id: "select.solaredge_i1_storage_command_mode"
    option: "Charge from Solar Power and Grid"
    always: true
    """
    decoded_yaml = yaml.safe_load(dummy_yaml)

    for _repeat in range(2):
        failed |= test_call_service_template(
            "test_service_complex5",
            my_predbat,
            inv,
            service_name="charge_start_service",
            domain="charge",
            data={"test": "data"},
            extra_data={"extra": "extra_data"},
            service_template=decoded_yaml,
            expected_result=[["select/select_option", {"entity_id": "select.solaredge_i1_storage_command_mode", "option": "Charge from Solar Power and Grid"}]],
            clear=False,
            repeat=False,
            twice=False,
        )

    inv.soc_percent = 49

    if failed:
        return failed

    inv.has_target_soc = True

    failed |= test_call_adjust_charge_immediate("charge_immediate1", my_predbat, ha, inv, dummy_items, 100, clear=True, stop_discharge=True)
    failed |= test_call_adjust_charge_immediate("charge_immediate2", my_predbat, ha, inv, dummy_items, 0)
    failed |= test_call_adjust_charge_immediate("charge_immediate3", my_predbat, ha, inv, dummy_items, 0, repeat=True)
    failed |= test_call_adjust_charge_immediate("charge_immediate4", my_predbat, ha, inv, dummy_items, 50)
    failed |= test_call_adjust_charge_immediate("charge_immediate5", my_predbat, ha, inv, dummy_items, 49)
    failed |= test_call_adjust_charge_immediate("charge_immediate6", my_predbat, ha, inv, dummy_items, 49, repeat=True)
    failed |= test_call_adjust_charge_immediate("charge_immediate6", my_predbat, ha, inv, dummy_items, 49, charge_start_time="00:00:00", charge_end_time="11:00:00")
    failed |= test_call_adjust_charge_immediate("charge_immediate7", my_predbat, ha, inv, dummy_items, 50, freeze=True)
    failed |= test_call_adjust_charge_immediate("charge_immediate8", my_predbat, ha, inv, dummy_items, 50, freeze=False, no_freeze=True)
    failed |= test_call_adjust_charge_immediate("charge_immediate9", my_predbat, ha, inv, dummy_items, 51.0)
    if failed:
        return failed

    failed |= test_call_adjust_export_immediate("export_immediate1", my_predbat, ha, inv, dummy_items, 100, repeat=True)
    failed |= test_call_adjust_export_immediate("export_immediate3", my_predbat, ha, inv, dummy_items, 0, repeat=False, charge_stop=True)
    failed |= test_call_adjust_export_immediate("export_immediate4", my_predbat, ha, inv, dummy_items, 50)
    failed |= test_call_adjust_export_immediate("export_immediate5", my_predbat, ha, inv, dummy_items, 49, clear=True)
    failed |= test_call_adjust_export_immediate("export_immediate6", my_predbat, ha, inv, dummy_items, 49, repeat=True)
    failed |= test_call_adjust_export_immediate("export_immediate6", my_predbat, ha, inv, dummy_items, 49, discharge_start_time="00:00:00", discharge_end_time="09:00:00", clear=True)
    failed |= test_call_adjust_export_immediate("export_immediate7", my_predbat, ha, inv, dummy_items, 50, freeze=True)
    failed |= test_call_adjust_export_immediate("export_immediate8", my_predbat, ha, inv, dummy_items, 50, freeze=False, no_freeze=True)
    failed |= test_call_adjust_export_immediate("export_immediate9", my_predbat, ha, inv, dummy_items, 30.0)
    # batpred#4424/#4432: an explicit freeze request must never degrade into a real charge/export
    # when the corresponding freeze service isn't configured - it must fall back to a plain stop.
    # Kept at the end of this group: the fallback emits charge_stop/discharge_stop, which would
    # otherwise be deduplicated against the identical calls the earlier sub-tests expect to make.
    # The freeze branch ignores target_soc, so each second call takes the same path and is
    # deduplicated as a repeat - confirming the fallback isn't re-issued every cycle.
    failed |= test_call_adjust_charge_immediate("charge_immediate_freeze_no_service", my_predbat, ha, inv, dummy_items, 50, freeze=True, no_freeze=True, clear=True, stop_discharge=True)
    failed |= test_call_adjust_charge_immediate("charge_immediate_freeze_no_service_repeat", my_predbat, ha, inv, dummy_items, 75, freeze=True, no_freeze=True, repeat=True)
    failed |= test_call_adjust_export_immediate("export_immediate_freeze_no_service", my_predbat, ha, inv, dummy_items, 50, freeze=True, no_freeze=True, clear=True)
    failed |= test_call_adjust_export_immediate("export_immediate_freeze_no_service_repeat", my_predbat, ha, inv, dummy_items, 30, freeze=True, no_freeze=True, repeat=True)
    if failed:
        return failed

    failed |= test_press_and_poll_button_side_scoping(my_predbat, inv)
    if failed:
        return failed

    failed |= test_charge_target_overshoot_hold(my_predbat, ha, inv, dummy_items)
    if failed:
        return failed

    failed |= test_auto_restart(
        "auto_restart0",
        my_predbat,
        ha,
        inv,
        dummy_items,
        service=None,
        expected=[],
        active=True,
    )
    if failed:
        return failed

    failed |= test_auto_restart(
        "auto_restart1",
        my_predbat,
        ha,
        inv,
        dummy_items,
        service={"command": "service", "service": "restart_service", "app": "adds"},
        expected=[["restart_service", {"app": "adds"}]],
        expect_notify=True,
    )
    if failed:
        return failed

    failed |= test_auto_restart("auto_restart2", my_predbat, ha, inv, dummy_items, service=[{"command": "service", "service": "restart_service"}], expected=[["restart_service", {}]], expect_notify=True)
    if failed:
        return failed

    failed |= test_auto_restart(
        "auto_restart3",
        my_predbat,
        ha,
        inv,
        dummy_items,
        service={"command": "service", "service": "restart_service"},
        expected=[],
        active=True,
    )
    if failed:
        return failed

    failed |= test_auto_restart(
        "auto_restart4",
        my_predbat,
        ha,
        inv,
        dummy_items,
        service={"command": "service", "service": "restart_service", "entity_id": "switch.restart"},
        expected=[["restart_service", {"entity_id": "switch.restart"}]],
        expect_notify=True,
    )
    if failed:
        return failed

    os.system("touch tmp1234")
    failed |= test_auto_restart(
        "auto_restart5",
        my_predbat,
        ha,
        inv,
        dummy_items,
        service={"command": "service", "shell": "rm tmp1234"},
        expected=[],
    )
    if failed:
        return failed
    if os.path.exists("tmp1234"):
        print("ERROR: File should be deleted")
        failed = True

    # Test notification config for auto_restart
    failed |= test_auto_restart(
        "auto_restart_notify_default",
        my_predbat,
        ha,
        inv,
        dummy_items,
        service={"command": "service", "service": "restart_service"},
        expected=[["restart_service", {}]],
        expect_notify=True,
    )
    if failed:
        return failed

    failed |= test_auto_restart(
        "auto_restart_notify_enabled",
        my_predbat,
        ha,
        inv,
        dummy_items,
        service={"command": "service", "service": "restart_service"},
        expected=[["restart_service", {}]],
        set_system_notify=True,
        expect_notify=True,
    )
    if failed:
        return failed

    failed |= test_auto_restart(
        "auto_restart_notify_disabled",
        my_predbat,
        ha,
        inv,
        dummy_items,
        service={"command": "service", "service": "restart_service"},
        expected=[["restart_service", {}]],
        set_system_notify=False,
        expect_notify=False,
    )
    if failed:
        return failed

    # Test charge window None handling
    failed |= test_charge_window_none_illegal_time("charge_window_illegal_time", my_predbat, dummy_items)
    if failed:
        return failed

    failed |= test_charge_window_invalid_format_time("charge_window_invalid_format_time", my_predbat, dummy_items)
    if failed:
        return failed

    failed |= test_charge_window_none_value("charge_window_none_value", my_predbat, dummy_items)
    if failed:
        return failed

    failed |= test_battery_power_validity("battery_power_validity", my_predbat, dummy_items)
    if failed:
        return failed

    failed |= test_charge_window_no_source_configured("charge_window_no_source_configured", my_predbat, dummy_items)
    if failed:
        return failed

    # test_charge_window_rest_configured_but_no_data_yet was removed: charge_start_time is no
    # longer read from REST at all by Inverter.update_status(), so the "REST configured but data
    # not returned yet" transient case it covered can no longer happen here - GivTCPComponent now
    # owns that retry/backoff (see component_base.py's start()), and Components.start(phase=1)
    # blocks predbat startup until the component's automatic_config() has already populated
    # charge_start_time in self.base.args, before any Inverter is constructed.

    failed |= test_charge_window_ge_cloud_configured_but_no_data_yet("charge_window_ge_cloud_configured_but_no_data_yet", my_predbat, dummy_items)
    failed |= test_export_window_ge_cloud_configured_but_no_data_yet("export_window_ge_cloud_configured_but_no_data_yet", my_predbat, dummy_items)
    failed |= test_export_window_no_source_configured_raises("export_window_no_source_configured_raises", my_predbat, dummy_items)
    failed |= test_window_warning_names_components_when_type_unset("window_warning_names_components_when_type_unset", my_predbat, dummy_items)
    failed |= test_window_warning_local_source("window_warning_local_source", my_predbat, dummy_items)
    failed |= test_short_per_inverter_list_gets_its_dummy_entity("short_per_inverter_list_gets_its_dummy_entity", my_predbat)
    failed |= test_create_missing_arg_does_not_fill_sibling_entries("create_missing_arg_does_not_fill_sibling_entries", my_predbat)
    failed |= test_create_missing_arg_keeps_inverter_0_single_value("create_missing_arg_keeps_inverter_0_single_value", my_predbat)
    if failed:
        return failed

    # Test discharge window None handling
    failed |= test_discharge_window_none_illegal_time("discharge_window_illegal_time", my_predbat, dummy_items)
    if failed:
        return failed

    failed |= test_discharge_window_invalid_format_time("discharge_window_invalid_format_time", my_predbat, dummy_items)
    if failed:
        return failed

    failed |= test_discharge_window_none_value("discharge_window_none_value", my_predbat, dummy_items)
    if failed:
        return failed

    # Tests for time.* entities used for discharge/charge hour config (GS_fb00 firmware)
    failed |= test_time_entity_hour_write("time_entity_discharge_hour1", ha, inv, dummy_rest, "discharge", "22:30:00", "23:59:00")
    if failed:
        return failed
    failed |= test_time_entity_hour_write("time_entity_discharge_hour2", ha, inv, dummy_rest, "discharge", "00:00:00", "06:30:00")
    if failed:
        return failed
    failed |= test_time_entity_hour_write("time_entity_charge_hour1", ha, inv, dummy_rest, "charge", "01:00:00", "05:30:00")
    if failed:
        return failed
    failed |= test_time_entity_hour_write("time_entity_charge_hour2", ha, inv, dummy_rest, "charge", "23:00:00", "23:59:00")
    if failed:
        return failed

    # Regression tests for issue #4048: input_datetime entities must use set_datetime not set_value
    failed |= test_input_datetime_charge_window("input_datetime_charge1", ha, inv, dummy_rest, "charge", "12:30:00", "16:00:00")
    if failed:
        return failed
    failed |= test_input_datetime_charge_window("input_datetime_discharge1", ha, inv, dummy_rest, "discharge", "22:00:00", "23:59:00")
    if failed:
        return failed

    # Regression test: GS_fb00 H M format must write time entities and press button even when times are unchanged
    failed |= test_force_export_unchanged_times_HM_format("force_export_unchanged_HM_format", ha, inv)
    if failed:
        return failed

    # Regression test for issue #4709: a stable export window must be committed once, not every cycle
    failed |= test_force_export_stable_window_presses_button_once("force_export_stable_window_button_once", ha, inv)
    failed |= test_charge_window_stuck_enable_presses_button_once("charge_window_stuck_enable_button_once", ha, inv, my_predbat)
    failed |= test_charge_window_unmapped_minute_entity_commits_once("charge_window_unmapped_minute_entity_commits_once", ha, inv, my_predbat)
    failed |= test_commit_scopes_are_independent("commit_scopes_are_independent", inv)
    failed |= test_inverters_persist_across_cycles("inverters_persist_across_cycles", my_predbat, ha)
    failed |= test_refresh_failure_keeps_other_inverters("refresh_failure_keeps_other_inverters", my_predbat, ha)
    failed |= test_in_calibration_clears_when_battery_leaves_calibration("in_calibration_clears", my_predbat, ha)
    failed |= test_set_current_from_power_before_battery_voltage_known("set_current_from_power_before_voltage_known", my_predbat)
    failed |= test_charge_window_external_reset_recommits("charge_window_external_reset_recommits", ha, inv, my_predbat)
    failed |= test_charge_window_literal_minute_entity_commits_once("charge_window_literal_minute_entity_commits_once", ha, inv, my_predbat)
    failed |= test_target_soc_external_reset_recommits("target_soc_external_reset_recommits", ha, inv, my_predbat)
    failed |= test_quick_update_skips_refresh("quick_update_skips_refresh", my_predbat)
    failed |= test_export_commit_guard_latches_across_fetches("export_commit_guard_latches_across_fetches", my_predbat)
    failed |= test_button_press_counts_as_register_write("button_press_counts_as_register_write", ha, inv)
    failed |= test_button_press_and_poll_counts_as_register_write("button_press_and_poll_counts_as_register_write", ha, inv)
    failed |= test_button_press_and_poll_clock_skew("button_press_and_poll_clock_skew", ha, inv)
    if failed:
        return failed

    # Regression test: an enable-only flip (times unchanged) must not trigger the GivTCP settle sleep
    failed |= test_force_export_enable_only_flip_skips_settle_sleep("force_export_enable_only_flip_skips_settle_sleep", ha, inv)

    # Regression test for issue #2328: idle (non-export) cycles must not press the button every time
    failed |= test_force_export_off_does_not_press_every_cycle("force_export_off_no_repeat_press", ha, my_predbat)
    if failed:
        return failed

    # Regression test: export target SoC must track the minimum reserve SoC in both directions
    failed |= test_discharge_target_tracks_reserve("discharge_target_tracks_reserve", ha, inv, dummy_rest)
    if failed:
        return failed

    # Regression test for issue #4404: export target read back must cope with string and missing values
    failed |= test_discharge_target_read_back("discharge_target_read_back", ha, inv, dummy_rest)
    if failed:
        return failed

    # Regression test for issue #4421: settle before each readback so a slow-to-update GivTCP cache
    # isn't misread as a failed write
    failed |= test_discharge_target_settle_delay("discharge_target_settle_delay", ha, inv, dummy_rest)
    if failed:
        return failed

    # Regression test for issue #4421 (follow-up): trust Control.Discharge_Target_SOC_1, GivTCP's
    # synchronous write-time signal, ahead of the much slower raw.invertor background-poll fallback
    failed |= test_discharge_target_control_signal("discharge_target_control_signal", ha, inv, dummy_rest)
    if failed:
        return failed

    # Regression test for issue #4517 (follow-up): AC Coupled inverters don't have a working
    # discharge target register, skip the write entirely rather than retrying it forever
    if failed:
        return failed

    # Regression test for issue #4517: the caller deciding whether to write at all must also prefer
    # Control.Discharge_Target_SOC_1 over the slow raw.invertor fallback, or it re-writes every cycle
    failed |= test_discharge_target_read_prefers_control("discharge_target_read_prefers_control", ha, inv)
    if failed:
        return failed

    failed |= test_inverter_self_test("self_test1", my_predbat)
    return failed
