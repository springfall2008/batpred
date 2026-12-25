# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

from datetime import timedelta
from tests.test_infra import reset_rates
from utils import dp2, in_car_slot
import json


class _MockOctopusComponent:
    """Stand-in for the OctopusAPI component, reporting an import tariff code."""

    def __init__(self, tariff_code=None):
        """Initialize with the import tariff code to report."""
        self.tariffs = {"import": {"tariffCode": tariff_code}} if tariff_code else {}


class _MockComponents:
    """Stand-in for the component registry."""

    def __init__(self, octopus=None):
        """Initialize with the given octopus component stand-in registered, if any."""
        self._components = {"octopus": octopus} if octopus else {}

    def get_component(self, name):
        """Return the registered stand-in component, if any."""
        return self._components.get(name)


def run_octopus_slot_max_default_tests(my_predbat):
    """
    Test for get_octopus_slot_max — an explicit apps.yaml octopus_slot_max always wins;
    otherwise IOG-SMB tariffs (which Octopus enforces a 6-hour daily cap on) default to
    12 slots, and every other tariff (including the older INTELLI-VAR) stays uncapped at 48.
    The tariff code comes from the Octopus Direct component, else from the metric_octopus_import
    entity's tariff / tariff_code attribute (#6478).
    """
    failed = False
    print("**** Running Test: octopus_slot_max_default ****")

    saved_args = my_predbat.args.pop("octopus_slot_max", "__unset__")
    saved_import = my_predbat.args.pop("metric_octopus_import", "__unset__")
    saved_components = getattr(my_predbat, "components", None)

    try:
        # Explicit apps.yaml value wins even for an IOG-SMB tariff
        my_predbat.args["octopus_slot_max"] = 20
        my_predbat.components = _MockComponents(_MockOctopusComponent("E-1R-IOG-SMB-TOU-25-12-12-H"))
        result = my_predbat.get_octopus_slot_max()
        if result != 20:
            print("ERROR: Explicit octopus_slot_max should win over auto-detection, expected 20 got {}".format(result))
            failed = True

        # Unset + IOG-SMB tariff -> defaults to 12 (6 hours)
        my_predbat.args.pop("octopus_slot_max", None)
        my_predbat.components = _MockComponents(_MockOctopusComponent("E-1R-IOG-SMB-TOU-25-12-12-H"))
        result = my_predbat.get_octopus_slot_max()
        if result != 12:
            print("ERROR: Unset octopus_slot_max on an IOG-SMB tariff should default to 12, got {}".format(result))
            failed = True

        # Unset + older INTELLI-VAR tariff -> stays uncapped at 48
        my_predbat.components = _MockComponents(_MockOctopusComponent("E-1R-INTELLI-VAR-25-01-01-H"))
        result = my_predbat.get_octopus_slot_max()
        if result != 48:
            print("ERROR: Unset octopus_slot_max on an INTELLI-VAR tariff should default to 48, got {}".format(result))
            failed = True

        # Unset + no octopus component and no metric_octopus_import entity -> stays uncapped at 48
        my_predbat.components = None
        my_predbat.args.pop("metric_octopus_import", None)
        result = my_predbat.get_octopus_slot_max()
        if result != 48:
            print("ERROR: Unset octopus_slot_max with no octopus component or import entity should default to 48, got {}".format(result))
            failed = True

        # Unset + no octopus component, rates from the Octopus Energy integration (#6478): the tariff
        # code is read from the metric_octopus_import entity's tariff attribute
        import_entity = "sensor.octopus_energy_electricity_test_current_rate"
        my_predbat.args["metric_octopus_import"] = import_entity
        my_predbat.ha_interface.set_state(import_entity, 0.07, attributes={"tariff": "E-1R-IOG-SMB-VAR-24-10-29-A", "is_export": False})
        result = my_predbat.get_octopus_slot_max()
        if result != 12:
            print("ERROR: Unset octopus_slot_max with an IOG-SMB tariff attribute on metric_octopus_import should default to 12, got {}".format(result))
            failed = True

        # Same, with the code only under the tariff_code attribute
        my_predbat.ha_interface.set_state(import_entity, 0.07, attributes={"tariff_code": "E-1R-IOG-SMB-VAR-24-10-29-A"})
        result = my_predbat.get_octopus_slot_max()
        if result != 12:
            print("ERROR: Unset octopus_slot_max with an IOG-SMB tariff_code attribute on metric_octopus_import should default to 12, got {}".format(result))
            failed = True

        # An INTELLI-VAR tariff on the entity stays uncapped
        my_predbat.ha_interface.set_state(import_entity, 0.07, attributes={"tariff": "E-1R-INTELLI-VAR-22-10-14-A"})
        result = my_predbat.get_octopus_slot_max()
        if result != 48:
            print("ERROR: Unset octopus_slot_max with an INTELLI-VAR tariff on metric_octopus_import should default to 48, got {}".format(result))
            failed = True

        # The Direct component's tariff code wins over the entity's
        my_predbat.ha_interface.set_state(import_entity, 0.07, attributes={"tariff": "E-1R-IOG-SMB-VAR-24-10-29-A"})
        my_predbat.components = _MockComponents(_MockOctopusComponent("E-1R-INTELLI-VAR-25-01-01-H"))
        result = my_predbat.get_octopus_slot_max()
        if result != 48:
            print("ERROR: The Octopus Direct component's tariff code should win over metric_octopus_import's, expected 48 got {}".format(result))
            failed = True

        # A Direct component that has not loaded its tariffs yet falls back to the entity
        my_predbat.components = _MockComponents(_MockOctopusComponent(None))
        result = my_predbat.get_octopus_slot_max()
        if result != 12:
            print("ERROR: An Octopus Direct component with no tariff code should fall back to metric_octopus_import, expected 12 got {}".format(result))
            failed = True

        # An entity with no tariff attributes stays uncapped
        my_predbat.components = None
        my_predbat.ha_interface.set_state(import_entity, 0.07, attributes={})
        result = my_predbat.get_octopus_slot_max()
        if result != 48:
            print("ERROR: Unset octopus_slot_max with no tariff attribute on metric_octopus_import should default to 48, got {}".format(result))
            failed = True

        # A literal in place of an entity is not looked up, and stays uncapped. The state wrapper must not be
        # consulted at all: PredBat.get_state_wrapper() would log a "fixed value, not an entity id" warning on
        # every call, and octopus_cap_poll() reaches this every 15 seconds
        my_predbat.args["metric_octopus_import"] = 24.5
        state_lookups = []
        real_get_state_wrapper = my_predbat.get_state_wrapper

        def spy_get_state_wrapper(entity_id=None, *args, **kwargs):
            """Record every state lookup, then delegate to the real wrapper."""
            state_lookups.append(entity_id)
            return real_get_state_wrapper(entity_id, *args, **kwargs)

        my_predbat.get_state_wrapper = spy_get_state_wrapper
        try:
            result = my_predbat.get_octopus_slot_max()
        finally:
            del my_predbat.get_state_wrapper
        if result != 48:
            print("ERROR: Unset octopus_slot_max with a literal metric_octopus_import should default to 48, got {}".format(result))
            failed = True
        if state_lookups:
            print("ERROR: A literal metric_octopus_import should not be looked up as an entity, got state lookups {}".format(state_lookups))
            failed = True
    finally:
        if saved_args == "__unset__":
            my_predbat.args.pop("octopus_slot_max", None)
        else:
            my_predbat.args["octopus_slot_max"] = saved_args
        if saved_import == "__unset__":
            my_predbat.args.pop("metric_octopus_import", None)
        else:
            my_predbat.args["metric_octopus_import"] = saved_import
        my_predbat.components = saved_components

    if failed:
        print("**** ❌ octopus_slot_max_default tests FAILED ****")
    else:
        print("**** ✅ octopus_slot_max_default tests PASSED ****")
    return failed


def run_load_octopus_slot_test(testname, my_predbat, slots, expected_slots, consider_full, car_soc, car_limit, car_loss):
    """
    Run a test for load_octopus_slot
    octopus_slots = load_octopus_slots(self, car_n, octopus_slots, octopus_intelligent_consider_full)
    """
    failed = False
    print("**** Running Test: load_octopus_slot {} ****".format(testname))
    my_predbat.octopus_slots = slots
    my_predbat.octopus_intelligent_consider_full = consider_full
    my_predbat.car_charging_soc[0] = car_soc
    my_predbat.car_charging_limit[0] = car_limit
    my_predbat.car_charging_loss = car_loss

    result = my_predbat.load_octopus_slots(0, slots, consider_full)
    if json.dumps(result) != json.dumps(expected_slots):
        print("Test: {} failed consider_full: {} car_soc: {} car_limit: {} car_loss: {} minutes_now: {}".format(testname, consider_full, car_soc, car_limit, car_loss, my_predbat.minutes_now))
        print("ERROR: Slots should be:\n\n{}\ngot:\n{}".format(expected_slots, result))
        print("\nOriginal slots {}".format(slots))
        failed = True
    return failed


def run_charger_schedule_slot_tests(my_predbat, now_utc, time_format):
    """
    A charger's own schedule (source charger-schedule, as the Ohme component publishes it off Octopus
    Intelligent - #5399) is the car's plan but earns no cheap rate: load_octopus_slots() prices it at
    the tariff, split wherever the rate changes, and rate_add_io_slots() leaves the rates alone.
    """
    failed = False
    minutes_now = my_predbat.minutes_now
    save_rate_import = my_predbat.rate_import.copy()
    save_io_adjusted = my_predbat.io_adjusted

    # A three band tariff under a two hour slot: 30p for the first 55 minutes, 15p for the next hour, then 30p
    for minute in range(minutes_now, minutes_now + 240):
        my_predbat.rate_import[minute] = 15 if minutes_now + 55 <= minute < minutes_now + 115 else 30
    start = now_utc
    end = now_utc + timedelta(minutes=120)
    slot = [{"start": start.strftime(time_format), "end": end.strftime(time_format), "energy": -12.0, "source": "charger-schedule", "location": "AT_HOME"}]
    expected = [
        {"start": minutes_now, "end": minutes_now + 55, "kwh": 5.5, "average": 30, "cost": 165.0, "soc": 0.0, "octopus": True, "tariff_rate": True},
        {"start": minutes_now + 55, "end": minutes_now + 115, "kwh": 6.0, "average": 15, "cost": 90.0, "soc": 0.0, "octopus": True, "tariff_rate": True},
        {"start": minutes_now + 115, "end": minutes_now + 120, "kwh": 0.5, "average": 30, "cost": 15.0, "soc": 0.0, "octopus": True, "tariff_rate": True},
    ]
    failed |= run_load_octopus_slot_test("charger_schedule_split_by_rate", my_predbat, slot, expected, False, 0.0, 0.0, 1.0)

    # The car pays the house rate in every part of the slot, so the prediction adds no premium for it
    for minute in range(minutes_now, minutes_now + 120, 5):
        car_rate = in_car_slot(minute, 1, [expected])[1][0]
        if car_rate != my_predbat.rate_import[minute]:
            print("ERROR: charger schedule car rate at minute {} should be the tariff rate {} got {}".format(minute, my_predbat.rate_import[minute], car_rate))
            failed = True

    # The same slot from Octopus Intelligent (no source) is still one slot at the dispatch rate
    slot_iog = [{"start": start.strftime(time_format), "end": end.strftime(time_format), "energy": -12.0, "location": "AT_HOME"}]
    expected_iog = [{"start": minutes_now, "end": minutes_now + 120, "kwh": 12.0, "average": 4, "cost": 48.0, "soc": 0.0, "octopus": True}]
    failed |= run_load_octopus_slot_test("charger_schedule_vs_dispatch", my_predbat, slot_iog, expected_iog, False, 0.0, 0.0, 1.0)

    # rate_add_io_slots: a charger schedule changes no rate and marks nothing as a dispatch, planned or completed
    completed_start = now_utc - timedelta(minutes=180)
    completed_end = now_utc - timedelta(minutes=120)
    slot_completed = {"start": completed_start.strftime(time_format), "end": completed_end.strftime(time_format), "energy": -6.0, "source": "charger-schedule", "location": "AT_HOME"}
    my_predbat.io_adjusted = {}
    rates = my_predbat.rate_import.copy()
    rates_before = rates.copy()
    rates = my_predbat.rate_add_io_slots(0, rates, slot + [slot_completed])
    if rates != rates_before:
        changed = sorted(minute for minute in rates if rates[minute] != rates_before.get(minute))
        print("ERROR: charger schedule slots should not change import rates, changed minutes {}".format(changed[:10]))
        failed = True
    if my_predbat.io_adjusted:
        print("ERROR: charger schedule slots should not be marked io_adjusted, got {}".format(sorted(my_predbat.io_adjusted)[:10]))
        failed = True

    # Whereas the Intelligent dispatch does get the cheap rate, so the test above is not vacuous
    my_predbat.io_adjusted = {}
    rates = my_predbat.rate_add_io_slots(0, my_predbat.rate_import.copy(), slot_iog)
    if rates.get(minutes_now + 60) != 4 or not my_predbat.io_adjusted:
        print("ERROR: Intelligent dispatch should be stamped at the low rate, got {} io_adjusted {}".format(rates.get(minutes_now + 60), bool(my_predbat.io_adjusted)))
        failed = True

    failed |= run_charger_schedule_reprice_tests(my_predbat, slot, slot_iog)

    my_predbat.rate_import = save_rate_import
    my_predbat.io_adjusted = save_io_adjusted
    return failed


def run_charger_schedule_reprice_tests(my_predbat, slot, slot_iog):
    """
    load_octopus_slots() runs before the cycle's rates are built, so it prices a charger schedule on
    whatever rate_import was left from the cycle before. reprice_charger_schedule_slots() prices it
    again once the rates are known - without undoing a cancellation made in between, and without
    touching an Intelligent slot.
    """
    failed = False
    minutes_now = my_predbat.minutes_now
    save_slots = my_predbat.car_charging_slots
    save_soc = my_predbat.car_charging_soc[0]
    save_limit = my_predbat.car_charging_limit[0]
    current_rates = my_predbat.rate_import.copy()
    my_predbat.car_charging_soc[0] = 10.0
    my_predbat.car_charging_limit[0] = 100.0
    my_predbat.car_charging_loss = 1.0

    def check(name, expected):
        """Compare car 0's slots with what is expected"""
        result = my_predbat.car_charging_slots[0]
        if json.dumps(result) != json.dumps(expected):
            print("ERROR: reprice {}: slots should be:\n{}\ngot:\n{}".format(name, expected, result))
            return True
        return False

    def tariff_slot(start, end, kwh, average, soc, **extra):
        """One expected charger schedule slot, starting and ending relative to now"""
        expected = {"start": minutes_now + start, "end": minutes_now + end, "kwh": kwh, "average": average, "cost": dp2(average * kwh), "soc": soc, "octopus": True, "tariff_rate": True}
        expected.update(extra)
        return expected

    # The first cycle after a restart: no rates yet, so the slot is built unpriced as one piece...
    print("**** Running Test: reprice charger schedule ****")
    my_predbat.rate_import = {}
    my_predbat.car_charging_slots = [my_predbat.load_octopus_slots(0, slot, False)]
    failed |= check("built with no rates", [tariff_slot(0, 120, 12.0, 4, 22.0)])
    # ...and is split and priced on the tariff as soon as the rates exist, the car filling up across the parts
    my_predbat.rate_import = current_rates.copy()
    my_predbat.reprice_charger_schedule_slots()
    priced = [tariff_slot(0, 55, 5.5, 30, 15.5), tariff_slot(55, 115, 6.0, 15, 21.5), tariff_slot(115, 120, 0.5, 30, 22.0)]
    failed |= check("priced once rates exist", priced)
    # Nothing moves when it is priced again on the same rates
    my_predbat.reprice_charger_schedule_slots()
    failed |= check("priced twice", priced)

    # New rates arrive: slots split on the old bands are priced on the new ones (flat 20p here)
    for minute in range(minutes_now, minutes_now + 240):
        my_predbat.rate_import[minute] = 20
    my_predbat.reprice_charger_schedule_slots()
    failed |= check("priced on new rates", [tariff_slot(0, 55, 5.5, 20, 15.5), tariff_slot(55, 115, 6.0, 20, 21.5), tariff_slot(115, 120, 0.5, 20, 22.0)])

    # A slot dynamic_load_car_check() cancelled between the build and the rates stays cancelled
    my_predbat.rate_import = {}
    my_predbat.car_charging_slots = [my_predbat.load_octopus_slots(0, slot, False)]
    cancelled = my_predbat.car_charging_slots[0][0]
    cancelled["kwh_cancelled"] = cancelled["kwh"]
    cancelled["kwh"] = 0
    cancelled["cost"] = 0
    my_predbat.rate_import = current_rates.copy()
    my_predbat.reprice_charger_schedule_slots()
    expected_cancelled = [
        tariff_slot(0, 55, 0.0, 30, 22.0, kwh_cancelled=5.5),
        tariff_slot(55, 115, 0.0, 15, 22.0, kwh_cancelled=6.0),
        tariff_slot(115, 120, 0.0, 30, 22.0, kwh_cancelled=0.5),
    ]
    failed |= check("cancelled slot", expected_cancelled)

    # An Intelligent dispatch is priced at the dispatch rate and is not touched
    my_predbat.car_charging_slots = [my_predbat.load_octopus_slots(0, slot_iog, False)]
    expected_iog = [dict(slot_dict) for slot_dict in my_predbat.car_charging_slots[0]]
    my_predbat.reprice_charger_schedule_slots()
    failed |= check("Intelligent dispatch", expected_iog)
    if len(expected_iog) != 1 or expected_iog[0]["average"] != 4 or "tariff_rate" in expected_iog[0]:
        print("ERROR: reprice: Intelligent dispatch should be one unmarked slot at the low rate, got {}".format(expected_iog))
        failed = True

    # A Happy Hour in the middle of a dispatch credits the car too. Both prediction engines read
    # in_car_slot(): leaving the original rate there adds it back as a premium on top of 0p import.
    saved_free = my_predbat.octopus_free_slots
    saved_scaling = my_predbat.load_scaling_dynamic
    saved_tags = my_predbat.rate_import_replicated
    try:
        my_predbat.rate_import_replicated = {}
        start = my_predbat.midnight_utc + timedelta(minutes=minutes_now + 30)
        my_predbat.octopus_free_slots = [{"start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat(), "rate": 0}]
        my_predbat.load_scaling_dynamic = {}
        my_predbat.rate_import = current_rates.copy()
        my_predbat.load_free_slot(my_predbat.octopus_free_slots, my_predbat.rate_import)
        for dispatch_rate in (4, 30):
            # Both a cheap dispatch and one beyond the six-hour allowance keep their price either side.
            my_predbat.car_charging_slots = [[dict(expected_iog[0], average=dispatch_rate, cost=12 * dispatch_rate)]]
            my_predbat.reprice_charger_schedule_slots()
            parts = my_predbat.car_charging_slots[0]
            actual = [(part["start"] - minutes_now, part["end"] - minutes_now, part["kwh"], part["cost"], part["soc"]) for part in parts]
            expected = [(0, 30, 3, 3 * dispatch_rate, 13), (30, 90, 6, 0, 19), (90, 120, 3, 3 * dispatch_rate, 22)]
            if actual != expected:
                print("ERROR: Happy Hour dispatch parts expected {} got {}".format(expected, actual))
                failed = True
            for offset, rate in ((29, dispatch_rate), (30, 0), (89, 0), (90, dispatch_rate)):
                load, rates = in_car_slot(minutes_now + offset, 1, my_predbat.car_charging_slots)
                if load != [6] or rates != [rate]:
                    print("ERROR: Happy Hour dispatch at +{} expected 6 kW at {}p, got {} at {}".format(offset, rate, load, rates))
                    failed = True

        # An unrelated zero price is not a free session. Respect a manual replacement and a
        # better-than-free price within the session.
        my_predbat.rate_import[minutes_now] = 0
        my_predbat.rate_import[minutes_now + 30] = -2
        my_predbat.rate_import_replicated[minutes_now + 31] = "manual"
        rates = my_predbat.free_car_rates()
        if minutes_now in rates or rates.get(minutes_now + 30) != -2 or minutes_now + 31 in rates:
            print("ERROR: unexpected free car rates for a negative price or override: {}".format(rates))
            failed = True
    finally:
        my_predbat.rate_import_replicated = saved_tags
        my_predbat.octopus_free_slots = saved_free
        my_predbat.load_scaling_dynamic = saved_scaling
        my_predbat.rate_import = current_rates

    my_predbat.car_charging_slots = save_slots
    my_predbat.car_charging_soc[0] = save_soc
    my_predbat.car_charging_limit[0] = save_limit
    return failed


def run_boost_slot_tests(my_predbat, now_utc, time_format):
    """
    A BOOST or bump-charge dispatch is billed at the tariff, not the off-peak rate
    (dispatch_billed_off_peak() returns False for both, #6048): load_octopus_slots()
    splits it wherever the import rate changes, like a charger schedule, and marks it
    tariff_rate so reprice_charger_schedule_slots() keeps it in step when rates refresh.
    Before the fix the whole slot was priced at the rate its start minute landed on,
    so a boost begun in a free or off-peak band kept a 0.00p car rate past the boundary.
    """
    failed = False
    minutes_now = my_predbat.minutes_now
    save_rate_import = my_predbat.rate_import.copy()
    save_io_adjusted = my_predbat.io_adjusted

    # A two band tariff under a two hour slot: 0.00p for the first 55 minutes, 28.38p after
    for minute in range(minutes_now, minutes_now + 240):
        my_predbat.rate_import[minute] = 0.0 if minute < minutes_now + 55 else 28.38
    start = now_utc
    end = now_utc + timedelta(minutes=120)

    def boost_slot(source):
        """A raw two hour BOOST-style dispatch starting now."""
        return [{"start": start.strftime(time_format), "end": end.strftime(time_format), "energy": -12.0, "source": source, "location": "AT_HOME"}]

    expected = [
        {"start": minutes_now, "end": minutes_now + 55, "kwh": 5.5, "average": 0.0, "cost": 0.0, "soc": 0.0, "octopus": True, "tariff_rate": True},
        {"start": minutes_now + 55, "end": minutes_now + 120, "kwh": 6.5, "average": 28.38, "cost": 184.47, "soc": 0.0, "octopus": True, "tariff_rate": True},
    ]
    failed |= run_load_octopus_slot_test("boost_split_by_rate", my_predbat, boost_slot("BOOST"), expected, False, 0.0, 0.0, 1.0)
    failed |= run_load_octopus_slot_test("bump_charge_split_by_rate", my_predbat, boost_slot("bump-charge"), expected, False, 0.0, 0.0, 1.0)

    # The car pays the house rate in every part of the slot, so the prediction adds no premium for it
    for minute in range(minutes_now, minutes_now + 120, 5):
        car_rate = in_car_slot(minute, 1, [expected])[1][0]
        if car_rate != my_predbat.rate_import[minute]:
            print("ERROR: BOOST car rate at minute {} should be the tariff rate {} got {}".format(minute, my_predbat.rate_import[minute], car_rate))
            failed = True

    # The same slot from Octopus Intelligent (smart-charge) is still one slot at the dispatch rate
    slot_iog = [{"start": start.strftime(time_format), "end": end.strftime(time_format), "energy": -12.0, "source": "smart-charge", "location": "AT_HOME"}]
    expected_iog = [{"start": minutes_now, "end": minutes_now + 120, "kwh": 12.0, "average": 4, "cost": 48.0, "soc": 0.0, "octopus": True}]
    failed |= run_load_octopus_slot_test("boost_vs_smart_charge", my_predbat, slot_iog, expected_iog, False, 0.0, 0.0, 1.0)

    # A BOOST that stays inside one rate band is still one slot, marked tariff_rate
    for minute in range(minutes_now, minutes_now + 240):
        my_predbat.rate_import[minute] = 28.38
    expected_flat = [{"start": minutes_now, "end": minutes_now + 120, "kwh": 12.0, "average": 28.38, "cost": 340.56, "soc": 0.0, "octopus": True, "tariff_rate": True}]
    failed |= run_load_octopus_slot_test("boost_single_band", my_predbat, boost_slot("BOOST"), expected_flat, False, 0.0, 0.0, 1.0)
    for minute in range(minutes_now, minutes_now + 240):
        my_predbat.rate_import[minute] = 0.0 if minute < minutes_now + 55 else 28.38

    # rate_add_io_slots: a BOOST changes no rate and marks nothing as a dispatch, planned or completed
    my_predbat.io_adjusted = {}
    rates_before = my_predbat.rate_import.copy()
    rates = my_predbat.rate_add_io_slots(0, my_predbat.rate_import.copy(), boost_slot("BOOST"))
    if rates != rates_before:
        changed = sorted(minute for minute in rates if rates[minute] != rates_before.get(minute))
        print("ERROR: BOOST slots should not change import rates, changed minutes {}".format(changed[:10]))
        failed = True
    if my_predbat.io_adjusted:
        print("ERROR: BOOST slots should not be marked io_adjusted, got {}".format(sorted(my_predbat.io_adjusted)[:10]))
        failed = True

    failed |= run_boost_reprice_tests(my_predbat, boost_slot("BOOST"), slot_iog)

    my_predbat.rate_import = save_rate_import
    my_predbat.io_adjusted = save_io_adjusted
    return failed


def run_boost_reprice_tests(my_predbat, slot, slot_iog):
    """
    A BOOST slot built before the rates exist is re-priced once they arrive, like a
    charger schedule, without touching an Intelligent dispatch priced at the dispatch rate.
    """
    failed = False
    minutes_now = my_predbat.minutes_now
    save_slots = my_predbat.car_charging_slots
    save_soc = my_predbat.car_charging_soc[0]
    save_limit = my_predbat.car_charging_limit[0]
    current_rates = my_predbat.rate_import.copy()
    my_predbat.car_charging_soc[0] = 10.0
    my_predbat.car_charging_limit[0] = 100.0
    my_predbat.car_charging_loss = 1.0

    def check(name, expected):
        """Compare car 0's slots with what is expected."""
        result = my_predbat.car_charging_slots[0]
        if json.dumps(result) != json.dumps(expected):
            print("ERROR: reprice BOOST {}: slots should be:\n{}\ngot:\n{}".format(name, expected, result))
            return True
        return False

    def tariff_slot(start, end, kwh, average, soc, **extra):
        """One expected BOOST slot, starting and ending relative to now."""
        expected = {"start": minutes_now + start, "end": minutes_now + end, "kwh": kwh, "average": average, "cost": dp2(average * kwh), "soc": soc, "octopus": True, "tariff_rate": True}
        expected.update(extra)
        return expected

    # The first cycle after a restart: no rates yet, so the slot is built unpriced as one piece...
    print("**** Running Test: reprice BOOST ****")
    my_predbat.rate_import = {}
    my_predbat.car_charging_slots = [my_predbat.load_octopus_slots(0, slot, False)]
    failed |= check("built with no rates", [tariff_slot(0, 120, 12.0, 4, 22.0)])
    # ...and is split and priced on the tariff as soon as the rates exist, the car filling up across the parts
    my_predbat.rate_import = current_rates.copy()
    my_predbat.reprice_charger_schedule_slots()
    priced = [tariff_slot(0, 55, 5.5, 0.0, 15.5), tariff_slot(55, 120, 6.5, 28.38, 22.0)]
    failed |= check("priced once rates exist", priced)
    # Nothing moves when it is priced again on the same rates
    my_predbat.reprice_charger_schedule_slots()
    failed |= check("priced twice", priced)

    # An Intelligent dispatch is priced at the dispatch rate and is not touched
    my_predbat.car_charging_slots = [my_predbat.load_octopus_slots(0, slot_iog, False)]
    expected_iog = [dict(slot_dict) for slot_dict in my_predbat.car_charging_slots[0]]
    my_predbat.reprice_charger_schedule_slots()
    failed |= check("Intelligent dispatch", expected_iog)
    if len(expected_iog) != 1 or expected_iog[0]["average"] != 4 or "tariff_rate" in expected_iog[0]:
        print("ERROR: reprice: Intelligent dispatch should be one unmarked slot at the low rate, got {}".format(expected_iog))
        failed = True

    my_predbat.car_charging_slots = save_slots
    my_predbat.car_charging_soc[0] = save_soc
    my_predbat.car_charging_limit[0] = save_limit
    return failed


def run_short_dispatch_slot_tests(my_predbat, midnight_utc, time_format):
    """
    load_octopus_slots() prices a dispatch shorter than OCTOPUS_SLOT_MIN_MINUTES at the tariff, not the
    low rate, unless dynamic load saw the car charging in its half hour - judged on the dispatch's own
    length, so the last few minutes of a long dispatch in progress keep the low rate.
    """
    failed = False
    print("**** Checking short dispatches in load_octopus_slots ****")
    saved = (my_predbat.minutes_now, my_predbat.rate_import, my_predbat.dynamic_load_car_confirmed_periods, my_predbat.args.get("octopus_slot_max"), my_predbat.args.get("octopus_slot_low_rate"))
    try:
        my_predbat.minutes_now = 845  # 14:05
        my_predbat.rate_import = {minute: 10.0 for minute in range(0, 2 * 24 * 60)}
        my_predbat.args["octopus_slot_low_rate"] = True
        my_predbat.args["octopus_slot_max"] = 12
        my_predbat.car_charging_soc[0] = 0.0
        my_predbat.car_charging_limit[0] = 100.0
        my_predbat.car_charging_loss = 1.0

        def dispatch(start_minute, end_minute, kwh=0.1):
            """A raw AT_HOME smart-charge dispatch from start_minute to end_minute past midnight."""
            start = midnight_utc + timedelta(minutes=start_minute)
            end = midnight_utc + timedelta(minutes=end_minute)
            return {"start": start.strftime(time_format), "end": end.strftime(time_format), "charge_in_kwh": kwh, "source": "smart-charge", "location": "AT_HOME"}

        def averages(slots):
            """Each emitted slot's start and rate."""
            return [(slot["start"], slot["average"]) for slot in my_predbat.load_octopus_slots(0, slots, False)]

        # 15:13-15:14, unconfirmed: still a car slot, but at the tariff rate
        my_predbat.dynamic_load_car_confirmed_periods = {}
        result = averages([dispatch(913, 914)])
        if result != [(913, 10.0)]:
            print("ERROR: unconfirmed one-minute dispatch should be priced at the tariff 10.0, got {}".format(result))
            failed = True

        # Seen charging in its half hour (15:00-15:30): the low rate
        my_predbat.dynamic_load_car_confirmed_periods = {0: {midnight_utc + timedelta(minutes=930)}}
        result = averages([dispatch(913, 914)])
        if result != [(913, my_predbat.rate_min_base)]:
            print("ERROR: confirmed one-minute dispatch should be priced at {}, got {}".format(my_predbat.rate_min_base, result))
            failed = True

        # A long dispatch 13:00-14:08 whose kWh Octopus has zeroed: trimmed to 3 minutes from now, still low rate
        my_predbat.dynamic_load_car_confirmed_periods = {}
        result = averages([dispatch(780, 848, kwh=0)])
        if result != [(845, my_predbat.rate_min_base)]:
            print("ERROR: the tail of a long dispatch should keep the low rate {}, got {}".format(my_predbat.rate_min_base, result))
            failed = True

        # An unconfirmed short dispatch does not spend the one block left for the day
        my_predbat.args["octopus_slot_max"] = 1
        result = averages([dispatch(883, 884), dispatch(900, 930)])
        if result != [(883, 10.0), (900, my_predbat.rate_min_base)]:
            print("ERROR: unconfirmed short dispatch should not spend the cap, got {}".format(result))
            failed = True
    finally:
        my_predbat.minutes_now, my_predbat.rate_import, my_predbat.dynamic_load_car_confirmed_periods, saved_slot_max, saved_low_rate = saved
        for key, value in (("octopus_slot_max", saved_slot_max), ("octopus_slot_low_rate", saved_low_rate)):
            if value is None:
                my_predbat.args.pop(key, None)
            else:
                my_predbat.args[key] = value
    return failed


def run_load_octopus_slots_tests(my_predbat):
    """
    Run the load octopus slots cases, putting octopus_slots back afterwards: the cases set it to a single
    car's flat slot list, and the daily cap now reads every car's entry in it (#5215).
    """
    saved_octopus_slots = my_predbat.octopus_slots
    try:
        return run_load_octopus_slots_cases(my_predbat)
    finally:
        my_predbat.octopus_slots = saved_octopus_slots


def run_load_octopus_slots_cases(my_predbat):
    """
    Test for load octopus slots


    slots are in format:

    - start: '2025-01-30T00:00:00+00:00'
      end: '2025-01-30T00:30:00+00:00'
      charge_in_kwh: -2.56
      source: null
      location: AT_HOME

    """
    failed = 0

    TIME_FORMAT = "%Y-%m-%dT%H:%M:%S%z"

    slots = []
    slots2 = []
    slots3 = []
    slots4 = []
    slots5 = []
    slots6 = []
    expected_slots = []
    expected_slots2 = []
    expected_slots3 = []
    expected_slots4 = []
    expected_slots5 = []
    expected_slots6 = []
    expected_slots7 = []
    expected_slots8 = []
    my_predbat.update_time()
    now_utc = my_predbat.now_utc
    now_utc = now_utc.replace(minute=5, second=0, microsecond=0, hour=14)
    my_predbat.minutes_now = int((now_utc - my_predbat.midnight_utc).total_seconds() / 60)
    midnight_utc = my_predbat.midnight_utc

    reset_rates(my_predbat, 10, 5)
    my_predbat.rate_min = 4
    my_predbat.rate_min_base = 4
    my_predbat.rate_max_base = 10
    my_predbat.car_charging_rate = [5.0]
    my_predbat.args["octopus_slot_max"] = 12
    # load_octopus_slots() short-circuits to [] when car_n >= self.num_cars - set this explicitly
    # rather than relying on whatever a previous test in the same run left num_cars as (a shared
    # my_predbat instance persists across tests within a run).
    my_predbat.num_cars = 1

    # Created 8 slots in total in the next 16 hours
    soc = 2.0
    soc2 = 2.0
    for i in range(8):
        start = now_utc + timedelta(minutes=i * 60)
        start_plus_15 = start + timedelta(minutes=15)
        start_minus_30 = start - timedelta(minutes=30)
        end = start + timedelta(minutes=60)
        prev_soc2 = soc2
        soc += 5
        soc2 += 2.5
        slots.append({"start": start.strftime(TIME_FORMAT), "end": end.strftime(TIME_FORMAT), "charge_in_kwh": -5, "source": "null", "location": "AT_HOME"})
        slots5.append({"start": start.strftime(TIME_FORMAT), "end": end.strftime(TIME_FORMAT), "source": "null", "location": "AT_HOME"})
        slots2.append({"start": start.strftime(TIME_FORMAT) if i >= 1 else start_plus_15.strftime(TIME_FORMAT), "end": end.strftime(TIME_FORMAT), "charge_in_kwh": -5, "source": "null", "location": "AT_HOME"})
        slots3.append({"start": start.strftime(TIME_FORMAT) if i >= 1 else start_minus_30.strftime(TIME_FORMAT), "end": end.strftime(TIME_FORMAT), "charge_in_kwh": -5 if i >= 1 else -5 * 1.5, "source": "null", "location": "AT_HOME"})
        slots6.append({"start": start.strftime(TIME_FORMAT) if i >= 1 else start_minus_30.strftime(TIME_FORMAT), "end": end.strftime(TIME_FORMAT), "source": "null", "location": "AT_HOME"})
        minutes_start = int((start - midnight_utc).total_seconds() / 60)
        minutes_end = int((end - midnight_utc).total_seconds() / 60)
        # Slots 7-8 (i >= 6) exceed the 6-hour cap: it is counted in the dispatches' own minutes, so six
        # 60-minute slots use it up exactly, whatever half hours their 14:05 start straddles (#5510)
        slot7_rate = 4 if i < 6 else 10
        expected_slots.append({"start": minutes_start, "end": minutes_end, "kwh": 5.0, "average": slot7_rate, "cost": 5.0 * slot7_rate, "soc": 0.0, "octopus": True})
        expected_slots7.append({"start": minutes_start, "end": minutes_end, "kwh": my_predbat.car_charging_rate[0], "average": slot7_rate, "cost": my_predbat.car_charging_rate[0] * slot7_rate, "soc": 0.0, "octopus": True})
        expected_slots2.append({"start": minutes_start, "end": minutes_end, "kwh": 0.0, "average": slot7_rate, "cost": 0.0, "soc": 0.0, "octopus": True})
        expected_slots3.append({"start": minutes_start, "end": minutes_end, "kwh": 5.0 if soc <= 12.0 else 0.0, "average": slot7_rate, "cost": (5.0 if soc <= 12.0 else 0.0) * slot7_rate, "soc": min(soc, 12.0), "octopus": True})
        if prev_soc2 < 10.0 and soc2 >= 10.0:
            extra_minutes = int(30 / (5 * 0.5) * 1)
            expected_slots4.append({"start": minutes_start, "end": minutes_start + extra_minutes, "kwh": 1.0, "average": slot7_rate, "cost": 1.0 * slot7_rate, "soc": min(soc2, 10.0), "octopus": True})
            expected_slots4.append({"start": minutes_start + extra_minutes, "end": minutes_end, "kwh": 5.0 if soc <= 20.0 else 0.0, "average": slot7_rate, "cost": (5.0 if soc <= 20.0 else 0.0) * slot7_rate, "soc": min(soc2, 10.0), "octopus": True})
        else:
            expected_slots4.append({"start": minutes_start, "end": minutes_end, "kwh": 5.0 if soc <= 20.0 else 0.0, "average": slot7_rate, "cost": (5.0 if soc <= 20.0 else 0.0) * slot7_rate, "soc": min(soc2, 10.0), "octopus": True})
        # Slots 6-8 (i >= 5) exceed the 6-hour cap for slots6 (slot 0 is 90 minutes, slots 1-4 are 60 each = 330 in total, slot 5 would be 390)
        slot5_rate = 4 if i < 5 else 10
        if i == 5:
            # This slot straddles the cap (330 of the 360 minutes already used, this slot needs 60
            # more) - split at the minute the daily budget runs out rather than the whole slot
            # flipping to the max rate (batpred#4624).
            split_minute = minutes_start + 30  # 30 minutes (360 - 330) remain in the daily budget
            # Full precision to match production - only cost is rounded (batpred#4644 review).
            low_kwh = 5.0 * (split_minute - minutes_start) / 60
            high_kwh = 5.0 - low_kwh
            for target in (expected_slots5, expected_slots8):
                target.append({"start": minutes_start, "end": split_minute, "kwh": low_kwh, "average": 4, "cost": dp2(4 * low_kwh), "soc": 10, "octopus": True})
                target.append({"start": split_minute, "end": minutes_end, "kwh": high_kwh, "average": 10, "cost": dp2(10 * high_kwh), "soc": 10, "octopus": True})
        elif i >= 1:
            expected_slots5.append({"start": minutes_start, "end": minutes_end, "kwh": 5.0, "average": slot5_rate, "cost": slot5_rate * 5.0, "soc": 10, "octopus": True})
            expected_slots8.append({"start": minutes_start, "end": minutes_end, "kwh": 5.0, "average": slot5_rate, "cost": slot5_rate * 5.0, "soc": 10, "octopus": True})
        else:
            expected_slots5.append({"start": minutes_start - 30, "end": minutes_end, "kwh": 5 * 1.5, "average": slot5_rate, "cost": slot5_rate * 5.0 * 1.5, "soc": 7.5, "octopus": True})
            expected_slots8.append({"start": minutes_start - 30, "end": minutes_end, "kwh": 5 * 1.5, "average": slot5_rate, "cost": slot5_rate * 5.0 * 1.5, "soc": 7.5, "octopus": True})

    # Extra test
    start = now_utc - timedelta(minutes=121)
    end = now_utc + timedelta(minutes=25)
    minutes_start = int((start - midnight_utc).total_seconds() / 60)
    minutes_end = int((end - midnight_utc).total_seconds() / 60)
    slots4.append({"start": start.strftime(TIME_FORMAT), "end": end.strftime(TIME_FORMAT), "charge_in_kwh": -20, "source": "null", "location": "AT_HOME"})
    expected_slots6.append({"start": minutes_start, "end": minutes_end, "kwh": 20.0, "average": 4, "cost": 20.0 * 4, "soc": 20.0, "octopus": True})

    failed |= run_load_octopus_slot_test("test1", my_predbat, slots, expected_slots, False, 2.0, 0.0, 1.0)

    # Misalign the start time by 15 minutes: the first dispatch is 15 minutes shorter, which leaves
    # 15 minutes of the budget for the start of the seventh
    expected_slots1b = [dict(slot) for slot in expected_slots]
    expected_slots1b[0]["start"] += 15
    seventh = expected_slots1b[6]
    expected_slots1b[6:7] = [
        {"start": seventh["start"], "end": seventh["start"] + 15, "kwh": 1.25, "average": 4, "cost": 5.0, "soc": 0.0, "octopus": True},
        {"start": seventh["start"] + 15, "end": seventh["end"], "kwh": 3.75, "average": 10, "cost": 37.5, "soc": 0.0, "octopus": True},
    ]
    failed |= run_load_octopus_slot_test("test1b", my_predbat, slots2, expected_slots1b, False, 2.0, 0.0, 1.0)

    failed |= run_load_octopus_slot_test("test2", my_predbat, slots, expected_slots2, True, 2.0, 0.0, 1.0)
    failed |= run_load_octopus_slot_test("test3", my_predbat, slots, expected_slots3, True, 2.0, 12.0, 1.0)
    failed |= run_load_octopus_slot_test("test4", my_predbat, slots, expected_slots4, True, 2.0, 10.0, 0.5)
    failed |= run_load_octopus_slot_test("test5", my_predbat, slots3, expected_slots5, False, 0, 10, 1.0)
    failed |= run_load_octopus_slot_test("test6", my_predbat, slots4, expected_slots6, False, 0, 100, 1.0)
    failed |= run_load_octopus_slot_test("test7", my_predbat, slots5, expected_slots7, False, 2.0, 0.0, 1.0)
    failed |= run_load_octopus_slot_test("test8", my_predbat, slots6, expected_slots8, False, 0, 10, 1.0)
    if failed:
        return failed

    today_string = my_predbat.midnight_utc.strftime("%Y-%m-%dT")
    today_tz_offset = my_predbat.midnight_utc.strftime("%z")
    today_tz_offset = today_tz_offset[:3] + ":" + today_tz_offset[3:]
    print("today tz_offset {}".format(today_tz_offset))
    sample_bad = [
        {"charge_in_kwh": -1.29, "end": today_string + "15:00:00" + today_tz_offset, "location": "AT_HOME", "source": None, "start": today_string + "14:30:00" + today_tz_offset},
        {"charge_in_kwh": -3.17, "end": today_string + "15:30:00" + today_tz_offset, "location": "AT_HOME", "source": None, "start": today_string + "15:00:00" + today_tz_offset},
        {"charge_in_kwh": -3.18, "end": today_string + "16:00:00" + today_tz_offset, "location": "AT_HOME", "source": None, "start": today_string + "15:30:00" + today_tz_offset},
        {"charge_in_kwh": -3.14, "end": today_string + "16:30:00" + today_tz_offset, "location": "AT_HOME", "source": None, "start": today_string + "16:00:00" + today_tz_offset},
        {"charge_in_kwh": -7.47, "end": today_string + "17:30:00" + today_tz_offset, "location": None, "source": "smart-charge", "start": today_string + "16:26:00" + today_tz_offset},
        {"charge_in_kwh": -3.0, "end": today_string + "18:00:00" + today_tz_offset, "location": None, "source": "smart-charge", "start": today_string + "17:30:00" + today_tz_offset},
        {"charge_in_kwh": -3.5, "end": today_string + "03:00:00" + today_tz_offset, "location": None, "source": "smart-charge", "start": today_string + "02:30:00" + today_tz_offset},
        {"charge_in_kwh": -3.5, "end": today_string + "05:30:00" + today_tz_offset, "location": None, "source": "smart-charge", "start": today_string + "05:00:00" + today_tz_offset},
        {"end": today_string + "18:00:00" + today_tz_offset, "start": today_string + "17:30:00" + today_tz_offset, "source": "null", "location": "AT_HOME"},
    ]

    loaded_slots = my_predbat.load_octopus_slots(0, sample_bad, False)
    expected_loaded = "[{'start': 870, 'end': 900, 'kwh': 1.29, 'average': 4, 'cost': 5.16, 'soc': 1.29, 'octopus': True}, {'start': 900, 'end': 930, 'kwh': 3.17, 'average': 4, 'cost': 12.68, 'soc': 4.46, 'octopus': True}, {'start': 930, 'end': 960, 'kwh': 3.18, 'average': 4, 'cost': 12.72, 'soc': 7.64, 'octopus': True}, {'start': 960, 'end': 990, 'kwh': 3.14, 'average': 4, 'cost': 12.56, 'soc': 10, 'octopus': True}, {'start': 990, 'end': 1050, 'kwh': 7.47, 'average': 4, 'cost': 29.88, 'soc': 10, 'octopus': True}, {'start': 1050, 'end': 1080, 'kwh': 3.0, 'average': 4, 'cost': 12.0, 'soc': 10, 'octopus': True}]"
    if str(loaded_slots) != expected_loaded:
        print("ERROR: Loaded slots should be {}\ngot {}".format(expected_loaded, loaded_slots))
        failed = True

    if failed:
        return failed

    # --- zero chargeKwh active-slot tests ---
    # Octopus zeros chargeKwh once it calculates the car has hit its SoC target, but the
    # dispatch window stays open. Active slots must be preserved so the "Hold for car"
    # guard in execute.py fires for the remainder of the window.

    # Currently-active slot (started 30 min ago) with chargeKwh = 0: preserved, kwh from remaining duration
    active_start = midnight_utc + timedelta(minutes=my_predbat.minutes_now - 30)
    active_end = midnight_utc + timedelta(minutes=my_predbat.minutes_now + 60)
    slot_active_zero = [{"start": active_start.strftime(TIME_FORMAT), "end": active_end.strftime(TIME_FORMAT), "charge_in_kwh": 0, "source": "null", "location": "AT_HOME"}]
    expected_active_zero = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 60, "kwh": 5.0, "average": 4, "cost": 20.0, "soc": 0.0, "octopus": True}]
    failed |= run_load_octopus_slot_test("zero_kwh_active", my_predbat, slot_active_zero, expected_active_zero, False, 0.0, 0.0, 1.0)

    # Fully-past slot with chargeKwh = 0: still dropped (end is before minutes_now)
    past_start = midnight_utc + timedelta(minutes=my_predbat.minutes_now - 120)
    past_end = midnight_utc + timedelta(minutes=my_predbat.minutes_now - 60)
    slot_past_zero = [{"start": past_start.strftime(TIME_FORMAT), "end": past_end.strftime(TIME_FORMAT), "charge_in_kwh": 0, "source": "null", "location": "AT_HOME"}]
    failed |= run_load_octopus_slot_test("zero_kwh_past", my_predbat, slot_past_zero, [], False, 0.0, 0.0, 1.0)

    # Future slot with chargeKwh = 0: still dropped (hasn't started yet)
    future_start = midnight_utc + timedelta(minutes=my_predbat.minutes_now + 60)
    future_end = midnight_utc + timedelta(minutes=my_predbat.minutes_now + 120)
    slot_future_zero = [{"start": future_start.strftime(TIME_FORMAT), "end": future_end.strftime(TIME_FORMAT), "charge_in_kwh": 0, "source": "null", "location": "AT_HOME"}]
    failed |= run_load_octopus_slot_test("zero_kwh_future", my_predbat, slot_future_zero, [], False, 0.0, 0.0, 1.0)

    failed |= run_charger_schedule_slot_tests(my_predbat, now_utc, TIME_FORMAT)
    failed |= run_boost_slot_tests(my_predbat, now_utc, TIME_FORMAT)

    # --- containment overlap: completed dispatch inside a longer planned dispatch (#4497) ---
    # The HA Octopus Energy integration's completed_dispatches are merged ahead of
    # planned_dispatches (fetch.py). A short completed historical interval sitting inside a much
    # longer still-active planned interval must not truncate away the planned interval's future
    # remainder - the overlap dedup previously only ever trimmed one edge of a slot, never split
    # it around a fully-contained earlier slot.
    print("**** Checking containment overlap (completed dispatch inside planned dispatch) ****")
    saved_minutes_now = my_predbat.minutes_now
    # This test is about overlap/containment handling specifically, not the daily low-rate block
    # cap (batpred#4624's split logic) - the 540-960 remainder is 14 blocks, which would otherwise
    # get split again by the still-active octopus_slot_max=12 from earlier in this test, coupling
    # two independent behaviours together. Lift the cap for just this check.
    saved_octopus_slot_max = my_predbat.args.get("octopus_slot_max")
    my_predbat.args["octopus_slot_max"] = 999
    containment_now = midnight_utc + timedelta(hours=10, minutes=37)
    my_predbat.minutes_now = int((containment_now - midnight_utc).total_seconds() / 60)

    containment_slots = [
        # completed_dispatches (merged first, per fetch.py)
        {"start": (midnight_utc + timedelta(hours=8)).strftime(TIME_FORMAT), "end": (midnight_utc + timedelta(hours=8, minutes=30)).strftime(TIME_FORMAT), "charge_in_kwh": 5.45, "source": "null", "location": "AT_HOME"},
        {"start": (midnight_utc + timedelta(hours=8, minutes=30)).strftime(TIME_FORMAT), "end": (midnight_utc + timedelta(hours=9)).strftime(TIME_FORMAT), "charge_in_kwh": 5.66, "source": "null", "location": "AT_HOME"},
        # planned_dispatches (merged second) - the first one fully contains both completed slots above
        {"start": (midnight_utc + timedelta(hours=7, minutes=59)).strftime(TIME_FORMAT), "end": (midnight_utc + timedelta(hours=16)).strftime(TIME_FORMAT), "charge_in_kwh": 40.0, "source": "SMART", "location": "AT_HOME"},
        {"start": (midnight_utc + timedelta(hours=17, minutes=30)).strftime(TIME_FORMAT), "end": (midnight_utc + timedelta(hours=18)).strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "SMART", "location": "AT_HOME"},
    ]

    my_predbat.car_charging_soc[0] = 0.0
    my_predbat.car_charging_limit[0] = 0.0
    my_predbat.car_charging_loss = 1.0
    result = my_predbat.load_octopus_slots(0, containment_slots, False)

    # The 09:00-16:00 (540-960) future remainder of the contained planned dispatch must survive
    if not result or result[0]["end"] != 960:
        print("ERROR: Future remainder of contained planned dispatch was lost - expected the earliest surviving slot to end at 960 (16:00), got {}\nSlots: {}".format(result[0]["end"] if result else None, result))
        failed = True
    else:
        # kwh for that remainder is the 40.0kWh original scaled by its 420-of-481-minute share
        # (479-960 minus the 480-540 carved out by the two completed slots) - must not have been
        # lost (the reported bug) nor duplicated across the split pieces
        expected_kwh = 40.0 * (960 - 540) / (960 - 479)
        if abs(result[0]["kwh"] - expected_kwh) > 0.01:
            print("ERROR: Future remainder kwh should be {:.2f}, got {}\nSlots: {}".format(expected_kwh, result[0]["kwh"], result))
            failed = True

    # The second planned dispatch (17:30-18:00), which never overlapped anything, is untouched
    if len(result) < 2 or result[1]["start"] != 1050 or result[1]["end"] != 1080 or result[1]["kwh"] != 2.5:
        print("ERROR: Non-overlapping planned dispatch should be unchanged (1050-1080, 2.5kWh), got {}\nSlots: {}".format(result[1] if len(result) > 1 else None, result))
        failed = True

    my_predbat.minutes_now = saved_minutes_now
    if saved_octopus_slot_max is None:
        my_predbat.args.pop("octopus_slot_max", None)
    else:
        my_predbat.args["octopus_slot_max"] = saved_octopus_slot_max

    # --- completed non-home dispatch consumes the daily low-rate budget (#4946) ---
    # rate_add_io_slots() prices a completed dispatch off-peak whatever location it ends up
    # reported at, because Octopus bills it that way and the label is not stable. This function's
    # cap counter shares that predicate (dispatch_billed_off_peak) so the two agree: a completed
    # AWAY dispatch must spend its minutes here too, otherwise the planner's rate_import would show
    # a later planned slot at the day rate while car_charging_slots priced it off-peak.
    print("**** Checking completed AWAY dispatch consumes the low-rate cap ****")
    saved_minutes_now = my_predbat.minutes_now
    saved_octopus_slot_max = my_predbat.args.get("octopus_slot_max")
    my_predbat.args["octopus_slot_max"] = 2

    # Both slots are in the same midday-to-midday period (the cap is keyed on the slot start)
    cap_slots = [
        # completed_dispatches, merged first by fetch.py: 12:30-13:30 yesterday relative to a
        # 14:05 "now", i.e. fully in the past and spending the whole of the period's hour (two 30-minute slots)
        {"start": (midnight_utc + timedelta(hours=12, minutes=30)).strftime(TIME_FORMAT), "end": (midnight_utc + timedelta(hours=13, minutes=30)).strftime(TIME_FORMAT), "charge_in_kwh": 5.0, "source": "smart-charge", "location": "AWAY"},
        # planned_dispatch still to come, at home - over the cap, so it must be priced at rate_max_base
        {"start": (midnight_utc + timedelta(hours=15)).strftime(TIME_FORMAT), "end": (midnight_utc + timedelta(hours=15, minutes=30)).strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "smart-charge", "location": "AT_HOME"},
    ]

    my_predbat.car_charging_soc[0] = 0.0
    my_predbat.car_charging_limit[0] = 100.0
    my_predbat.car_charging_loss = 1.0
    result = my_predbat.load_octopus_slots(0, cap_slots, False)

    if len(result) != 1 or result[0]["start"] != 900 or result[0]["end"] != 930:
        print("ERROR: Only the future planned slot (900-930) should be emitted, got {}".format(result))
        failed = True
    elif result[0]["average"] != my_predbat.rate_max_base:
        print("ERROR: Planned slot should be over the cap at {} (the completed AWAY dispatch spent the whole hour), got {}".format(my_predbat.rate_max_base, result[0]["average"]))
        failed = True

    my_predbat.minutes_now = saved_minutes_now
    if saved_octopus_slot_max is None:
        my_predbat.args.pop("octopus_slot_max", None)
    else:
        my_predbat.args["octopus_slot_max"] = saved_octopus_slot_max

    failed |= run_short_dispatch_slot_tests(my_predbat, midnight_utc, TIME_FORMAT)

    if failed:
        return failed

    print("**** Checking car_charge_slot_kwh ****")
    my_predbat.car_charging_slots[0] = expected_slots5
    my_predbat.num_cars = 1

    print("Test car_charge_slot_kwh test1")
    charge = my_predbat.car_charge_slot_kwh(my_predbat.minutes_now, my_predbat.minutes_now + 30)
    expected_charge = dp2(5 / 60 * 30)
    if charge != expected_charge:
        print("ERROR: Car charge slot kWh should be {} got {}".format(expected_charge, charge))
        failed = True
    print("Test car_charge_slot_kwh test2")

    expected_charge = dp2(5 / 60 * 30)
    charge = my_predbat.car_charge_slot_kwh(my_predbat.minutes_now + 30, my_predbat.minutes_now + 60)
    if charge != expected_charge:
        print("ERROR: Car charge slot kWh should be {} got {}".format(expected_charge, charge))
        failed = True

    print("Test car_charge_slot_kwh test3")
    expected_charge = dp2(5 / 60 * 15)
    charge = my_predbat.car_charge_slot_kwh(my_predbat.minutes_now + 15, my_predbat.minutes_now + 30)
    if charge != expected_charge:
        print("ERROR: Car charge slot kWh should be {} got {}".format(expected_charge, charge))
        failed = True

    print("Test car_charge_slot_kwh test4")
    my_predbat.car_charging_slots[0] = expected_slots6
    expected_charge = dp2((20 / (121 + 25)) * 25)
    charge = my_predbat.car_charge_slot_kwh(my_predbat.minutes_now, my_predbat.minutes_now + 25)
    if charge != expected_charge:
        print("ERROR: Car charge slot kWh should be {} got {}".format(expected_charge, charge))
        print("Slots {} start {} end {}".format(my_predbat.car_charging_slots[0], my_predbat.minutes_now, my_predbat.minutes_now + 25))
        failed = True

    print("Test car_charge_slot_kwh test5")
    my_predbat.car_charging_slots[0] = expected_slots5
    expected_charge = dp2(25 * 5.0 / 60)
    charge = my_predbat.car_charge_slot_kwh(my_predbat.minutes_now, my_predbat.minutes_now + 25)
    if charge != expected_charge:
        print("ERROR: Car charge slot kWh should be {} got {}".format(expected_charge, charge))
        print("Slots {} start {} end {}".format(my_predbat.car_charging_slots[0], my_predbat.minutes_now, my_predbat.minutes_now + 25))
        failed = True

    print("Test car_charge_slot_kwh test6")
    my_predbat.car_charging_slots[0] = expected_slots5
    expected_charge = dp2(5 * 5.0 / 60)
    charge = my_predbat.car_charge_slot_kwh(my_predbat.minutes_now + 25, my_predbat.minutes_now + 30)
    if charge != expected_charge:
        print("ERROR: Car charge slot kWh should be {} got {}".format(expected_charge, charge))
        print("Slots {} start {} end {}".format(my_predbat.car_charging_slots[0], my_predbat.minutes_now, my_predbat.minutes_now + 25))
        failed = True

    my_predbat.car_charging_slots[0] = []
    my_predbat.num_cars = 0

    # --- in_car_slot rate-gating tests ---
    # A plain (non-octopus) slot must return rate_amount = 0 so the premium
    # calculation is not applied to non-IOG charging.
    print("**** Checking in_car_slot rate gating ****")
    plain_slot = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 60, "kwh": 5.0, "average": 20}]
    octopus_slot = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 60, "kwh": 5.0, "average": 20, "octopus": True}]
    test_minute = my_predbat.minutes_now + 30

    load_plain, rate_plain = in_car_slot(test_minute, 1, [plain_slot])
    if rate_plain[0] != 0:
        print("ERROR: in_car_slot rate for non-octopus slot should be 0, got {}".format(rate_plain[0]))
        failed = True

    load_octopus, rate_octopus = in_car_slot(test_minute, 1, [octopus_slot])
    if rate_octopus[0] != 20:
        print("ERROR: in_car_slot rate for octopus slot should be 20, got {}".format(rate_octopus[0]))
        failed = True

    if load_plain[0] != load_octopus[0]:
        print("ERROR: load_amount should be the same regardless of octopus flag ({} vs {})".format(load_plain[0], load_octopus[0]))
        failed = True

    return failed
