# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""With calculate_export_oncharge off, no plan slot both charges and exports (#6553).

remove_intersecting_windows used to clip a charge window only where an export covered it. A charge cut to 18:00-18:15
by an export from 18:15 then survived, and the half hour was planned and run as charge-then-export - reached when an
optimiser pass trimmed an export's start past the charge it had replaced, or when a charge pass enabled a fragment left
beside an export. With the switch off, each active export now clips charges out to whole plan slots, in the Python
engine, the C++ kernel (kept equal by the clipping parity sweep) and the plan's own windows, so every route is closed
in one place and the optimiser prices the plan the inverter will actually run.
"""

from utils import remove_intersecting_windows, pack_export_limit, export_mode_of
from const import EXPORT_MODE_TARGET, EXPORT_MODE_IDLE, EXPORT_MODE_FREEZE
from prediction import Prediction
from tests.test_infra import reset_inverter
from tests.test_random_scenarios import load_scenarios, run_scenario

EXPORTING = pack_export_limit(EXPORT_MODE_TARGET, 4)
FREEZE = pack_export_limit(EXPORT_MODE_FREEZE)
IDLE = pack_export_limit(EXPORT_MODE_IDLE)


def clip(charges, exports, slot_minutes):
    """Clip (start, end, limit) charges against (start, end, export limit) exports; returns the (start, end, limit) left."""
    charge_window = [{"start": start, "end": end, "average": 10.0} for start, end, _ in charges]
    charge_limit = [limit for _, _, limit in charges]
    export_window = [{"start": start, "end": end, "average": 20.0} for start, end, _ in exports]
    export_limits = [limit for _, _, limit in exports]
    limits, windows = remove_intersecting_windows(charge_limit, charge_window, export_limits, export_window, slot_minutes)
    return [(window["start"], window["end"], limit) for window, limit in zip(windows, limits)]


def test_slot_clipping():
    """Charges sharing a slot with an active export are cut back to the slot boundary; other slots are untouched."""
    print("**** test_slot_clipping ****")
    failed = False
    cases = [
        # (name, charges, exports, slot minutes, expected charges)
        ("#6553 abutting charge then export", [(1080, 1095, 5.0)], [(1095, 1110, EXPORTING)], 30, []),
        ("export covering a whole charge slot replaces the charge", [(1080, 1110, 5.0)], [(1080, 1110, EXPORTING)], 30, []),
        ("export-on-charge on keeps the abutting charge", [(1080, 1095, 5.0)], [(1095, 1110, EXPORTING)], 0, [(1080, 1095, 5.0)]),
        ("charge from an earlier slot is cut back to the slot start", [(1050, 1095, 5.0)], [(1095, 1110, EXPORTING)], 30, [(1050, 1080, 5.0)]),
        ("charge after an export in the same slot starts at the next slot", [(1090, 1140, 5.0)], [(1080, 1090, EXPORTING)], 30, [(1110, 1140, 5.0)]),
        ("charge and export in separate slots both stand", [(1080, 1110, 5.0)], [(1110, 1140, EXPORTING)], 30, [(1080, 1110, 5.0)]),
        ("multi-slot charge keeps its slots before the export", [(1080, 1140, 5.0)], [(1110, 1140, EXPORTING)], 30, [(1080, 1110, 5.0)]),
        ("mid-slot export splits a long charge at slot boundaries", [(1080, 1200, 5.0)], [(1120, 1130, EXPORTING)], 30, [(1080, 1110, 5.0), (1140, 1200, 5.0)]),
        ("freeze export also clips", [(1080, 1095, 5.0)], [(1095, 1110, FREEZE)], 30, []),
        ("idle export clips nothing", [(1080, 1095, 5.0)], [(1095, 1110, IDLE)], 30, [(1080, 1095, 5.0)]),
        ("disabled charge passes through", [(1080, 1095, 0.0)], [(1095, 1110, EXPORTING)], 30, [(1080, 1095, 0.0)]),
    ]
    for name, charges, exports, slot_minutes, expected in cases:
        got = clip(charges, exports, slot_minutes)
        if got != expected:
            print("ERROR: {}: charges {} exports {} slot {} should leave {}, got {}".format(name, charges, exports, slot_minutes, expected, got))
            failed = True
    return failed


def test_slot_minutes_follows_switch(my_predbat):
    """export_charge_slot_minutes is the plan slot with export-on-charge off and 0 with it on, and Prediction copies it."""
    print("**** test_slot_minutes_follows_switch ****")
    failed = False
    saved = (my_predbat.calculate_export_oncharge, my_predbat.plan_interval_minutes)
    try:
        my_predbat.plan_interval_minutes = 30
        for oncharge, expected in ((False, 30), (True, 0)):
            my_predbat.calculate_export_oncharge = oncharge
            got = my_predbat.export_charge_slot_minutes()
            if got != expected:
                print("ERROR: export_charge_slot_minutes with export-on-charge {} should be {}, got {}".format(oncharge, expected, got))
                failed = True
            prediction = Prediction(my_predbat, {}, {}, {}, {})
            if prediction.export_charge_slot_minutes != expected:
                print("ERROR: Prediction.export_charge_slot_minutes with export-on-charge {} should be {}, got {}".format(oncharge, expected, prediction.export_charge_slot_minutes))
                failed = True
    finally:
        my_predbat.calculate_export_oncharge, my_predbat.plan_interval_minutes = saved
    return failed


def shared_slots(my_predbat):
    """Pairs of (charge, export) windows in the plan that share a plan slot, for enabled charges and active exports."""
    slot_minutes = my_predbat.plan_interval_minutes
    charges = [(w["start"], w["end"]) for w, limit in zip(my_predbat.charge_window_best, my_predbat.charge_limit_best) if limit > 0.0]
    exports = [(w["start"], w["end"]) for w, limit in zip(my_predbat.export_window_best, my_predbat.export_limits_best) if export_mode_of(limit) != EXPORT_MODE_IDLE]

    def slots(start, end):
        """The slot numbers a window touches."""
        return set(range(start // slot_minutes, -(-end // slot_minutes)))

    return [(charge, export) for charge in charges for export in exports if slots(*charge) & slots(*export)]


def test_plan_has_no_shared_slot(my_predbat):
    """A whole plan (random scenario 0, which shared the 18:30 slot before the fix) leaves no slot charging and exporting.

    This loads the agile1 template over the test's own PredBat (each test gets a fresh one), so it runs last.
    """
    print("**** test_plan_has_no_shared_slot ****")
    failed = False
    reset_inverter(my_predbat)
    my_predbat.read_debug_yaml("cases/predbat_debug_agile1.yaml")
    my_predbat.config_root = "./"
    my_predbat.save_restore_dir = "./"
    my_predbat.load_user_config()
    scenario = [s for s in load_scenarios("cases/random_scenarios.yaml") if s["id"] == 0][0]
    result = run_scenario(my_predbat, scenario)
    if result["failed"]:
        print("ERROR: random scenario 0 failed to plan: {}".format(result["error"]))
        return True
    if my_predbat.calculate_export_oncharge:
        print("ERROR: the agile1 template should have export-on-charge off")
        failed = True
    shared = shared_slots(my_predbat)
    if shared:
        print("ERROR: the plan has charges sharing a slot with an export: {}".format([(my_predbat.time_abs_str(c[0]), my_predbat.time_abs_str(e[0])) for c, e in shared]))
        failed = True
    return failed


def run_export_oncharge_slot_tests(my_predbat):
    """Run the export-on-charge slot tests (#6553)."""
    failed = False
    failed |= test_slot_clipping()
    failed |= test_slot_minutes_follows_switch(my_predbat)
    failed |= test_plan_has_no_shared_slot(my_predbat)
    return failed
