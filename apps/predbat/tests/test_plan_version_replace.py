# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""Tests that a plan made by another Predbat version, or before an Intelligent dispatch was cancelled or withdrawn, is replaced on the next recompute.

Plan selection keeps the incumbent unless the new plan beats it by metric_min_improvement_plan, and it scores
both on their pre-clip snapshots. An incumbent restored after an upgrade was clipped and pruned by the old
code, but its snapshot can tie with the new plan's, so without this rule the old code's decisions stay in
force until something else moves the metric.
"""

from tests.test_infra import reset_inverter
from tests.test_random_scenarios import load_scenarios, run_scenario


def plant_incumbent(my_predbat, preclip, made_by_version):
    """Make the plan in force a sentinel with no charge windows whose pre-clip snapshot ties with a fresh plan.

    On a tie the incumbent's executed plan is kept, so the sentinel survives the recompute exactly when the
    incumbent is kept.
    """
    my_predbat.plan_valid = True
    my_predbat.charge_window_best = []
    my_predbat.charge_limit_best = []
    my_predbat.plan_preclip = (list(preclip[0]), [dict(w) for w in preclip[1]], [dict(w) for w in preclip[2]], list(preclip[3]))
    my_predbat.plan_made_by_version = made_by_version


def run_plan_version_replace_tests(my_predbat):
    """Run the plan version replacement tests. Returns True on failure."""
    print("**** Running plan version replacement tests ****")
    failed = False

    # read_debug_yaml reconfigures the instance wholesale, so work on a throwaway one rather than leaving the
    # shared fixture holding this debug case for every test that runs after
    from unit_test import create_predbat

    my_predbat = create_predbat()

    reset_inverter(my_predbat)
    my_predbat.read_debug_yaml("cases/predbat_debug_agile1.yaml")
    my_predbat.config_root = "./"
    my_predbat.save_restore_dir = "./"
    my_predbat.load_user_config()

    scenario = [s for s in load_scenarios("cases/random_scenarios.yaml") if s["id"] == 10][0]
    run_scenario(my_predbat, scenario)
    preclip = my_predbat.plan_preclip
    if preclip is None or not my_predbat.charge_window_best:
        print("ERROR: the first recompute should leave a pre-clip snapshot and charge windows to compare against")
        return True

    lines = []
    io_adjusted = dict(my_predbat.io_adjusted)
    real_log = my_predbat.log
    my_predbat.log = lambda message, *args, **kwargs: (lines.append(str(message)), real_log(message, *args, **kwargs))[1]
    try:
        # Control: an incumbent from this version that ties is kept - so the sentinel survives, which is what
        # gives the version case below its teeth
        plant_incumbent(my_predbat, preclip, my_predbat.running_version)
        my_predbat.calculate_plan(recompute=True)
        if my_predbat.charge_window_best:
            print("ERROR: control - a tying incumbent from this version should be kept, got charge windows {}".format(my_predbat.charge_window_best))
            failed = True
        if not any(line.startswith("Previous plan best metric") for line in lines):
            print("ERROR: control - an incumbent from this version should be compared on its metric")
            failed = True

        # An incumbent from another version is replaced without being compared, even though it ties
        for label, version in (("another version", "v0.0.0 (older build)"), ("an unknown version", None)):
            lines.clear()
            plant_incumbent(my_predbat, preclip, version)
            my_predbat.calculate_plan(recompute=True)
            if not my_predbat.charge_window_best:
                print("ERROR: an incumbent made by {} should be replaced by the new plan, but it was kept".format(label))
                failed = True
            if any(line.startswith("Previous plan best metric") for line in lines):
                print("ERROR: an incumbent made by {} should be replaced unconditionally, not compared".format(label))
                failed = True
            if my_predbat.plan_made_by_version != my_predbat.running_version:
                print("ERROR: the new plan should be marked as made by {}, got {}".format(my_predbat.running_version, my_predbat.plan_made_by_version))
                failed = True

        # A cancelled Intelligent dispatch (plan_replace_forced) replaces a tying incumbent from this version once,
        # then the flag is spent so the next recompute competes on its metric again (#6361)
        lines.clear()
        plant_incumbent(my_predbat, preclip, my_predbat.running_version)
        my_predbat.plan_replace_forced = True
        my_predbat.calculate_plan(recompute=True)
        if not my_predbat.charge_window_best:
            print("ERROR: a forced replan after a cancelled dispatch should replace the incumbent, but it was kept")
            failed = True
        if not any(line.startswith("Octopus Intelligent dispatch was cancelled") for line in lines):
            print("ERROR: a forced replan should log why the incumbent was replaced")
            failed = True
        if my_predbat.plan_replace_forced:
            print("ERROR: plan_replace_forced should be spent by the recompute that used it")
            failed = True
        lines.clear()
        plant_incumbent(my_predbat, preclip, my_predbat.running_version)
        my_predbat.calculate_plan(recompute=True)
        if my_predbat.charge_window_best:
            print("ERROR: once spent, a tying incumbent should be kept again, got charge windows {}".format(my_predbat.charge_window_best))
            failed = True

        # A dispatch the supplier withdraws under a charge the incumbent holds replaces it the same way, with the
        # flag armed by io_dispatch_withdrawn_update() itself. The incumbent is the tying plan plus a charge in the
        # dispatch, which no fresh plan can contain once the dispatch has gone
        start = (my_predbat.minutes_now // 30 + 2) * 30
        while my_predbat.in_iog_fixed_window(start) or my_predbat.in_iog_fixed_window(start + 29):
            start += 30
        stale = {"start": start, "end": start + 30, "average": 0}
        dispatch = dict(io_adjusted)
        dispatch.update({minute: True for minute in range(start, start + 30)})

        def plant_charging_incumbent(listed_now):
            """Plant the incumbent with its charge in the dispatch, then run two fetch cycles' worth of the dispatch check."""
            plant_incumbent(my_predbat, preclip, my_predbat.running_version)
            my_predbat.charge_window_best = [dict(stale)]
            my_predbat.charge_limit_best = [my_predbat.soc_max]
            my_predbat.io_dispatch_minutes_prev = None
            my_predbat.io_adjusted = dict(dispatch)
            my_predbat.io_dispatch_withdrawn_update()
            my_predbat.io_adjusted = dict(dispatch if listed_now else io_adjusted)
            armed = my_predbat.io_dispatch_withdrawn_update()
            # Both cases are planned on the same rates and dispatch minutes, so only the flag differs
            my_predbat.io_adjusted = dict(io_adjusted)
            return armed

        lines.clear()
        if plant_charging_incumbent(listed_now=True) or my_predbat.plan_replace_forced:
            print("ERROR: control - a dispatch that is still listed should not arm the forced replan")
            failed = True
        my_predbat.calculate_plan(recompute=True)
        if my_predbat.charge_window_best != [stale]:
            print("ERROR: control - with its dispatch still listed a tying incumbent should be kept, got charge windows {}".format(my_predbat.charge_window_best))
            failed = True

        lines.clear()
        if not plant_charging_incumbent(listed_now=False) or not my_predbat.plan_replace_forced:
            print("ERROR: a dispatch withdrawn under the incumbent's charge should arm the forced replan")
            failed = True
        my_predbat.calculate_plan(recompute=True)
        if not my_predbat.charge_window_best or stale in my_predbat.charge_window_best:
            print("ERROR: after a withdrawn dispatch the incumbent's stale charge should be replaced, got charge windows {}".format(my_predbat.charge_window_best))
            failed = True
        if not any(line.startswith("Octopus Intelligent dispatch was cancelled or withdrawn") for line in lines):
            print("ERROR: a replan forced by a withdrawn dispatch should log why the incumbent was replaced")
            failed = True
        if my_predbat.plan_replace_forced:
            print("ERROR: plan_replace_forced should be spent by the recompute that followed the withdrawal")
            failed = True
    finally:
        my_predbat.plan_replace_forced = False
        my_predbat.io_dispatch_minutes_prev = None
        my_predbat.io_adjusted = io_adjusted
        my_predbat.log = real_log

    if not failed:
        print("**** Plan version replacement tests passed ****")
    return failed
