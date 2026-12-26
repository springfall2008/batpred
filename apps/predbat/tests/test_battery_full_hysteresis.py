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
Tests for the battery_soc_full_hysteresis feature.

Some inverters clamp their real max charge current to (near) zero once SoC reaches 100%, and will
not resume accepting charge current until SoC has dropped a few percent below full. These tests
cover:
  - find_charge_rate()'s clamp to 0.0 for scheduled charging. The plan simulation's PV and export
    charging paths apply the same latch themselves (prediction.py, prediction_kernel.cpp) and are
    covered by the kernel parity test.
  - Inverter.update_full_hysteresis()'s per-inverter state tracking (each inverter's own BMS clamps
    independently, so this cannot be tracked as one fleet-wide flag) and its restart persistence.
  - Kernel vs Python engine parity for the hysteresis-active scenario.

Every test that mutates the shared my_predbat/ha_interface fixture restores what it changed in a
finally block, since the test runner passes the same fixture instance to every test in sequence.
"""

from utils import find_charge_rate, dp3
from const import MINUTE_WATT
from types import SimpleNamespace
from inverter import Inverter


def test_find_charge_rate_hysteresis_clamps_to_zero(my_predbat):
    """
    When full_hysteresis_active is True, find_charge_rate must return (0.0, 0.0) immediately,
    regardless of target SoC, current SoC, low power mode, or any other input - this is what stops
    Predbat commanding a charge rate the inverter has already indicated it will not deliver.

    The floor is 0.0, not battery_rate_min: battery_rate_min models a different, unrelated inverter
    quirk (some inverters still trickle-charge a little even when commanded to 0), the opposite of
    what full_hysteresis_active represents (the inverter accepts nothing at all).
    """
    failed = 0
    log_to = print
    minutes_now = my_predbat.minutes_now
    window = {"start": minutes_now - 60, "end": minutes_now + 50}
    battery_rate_min = 200 / MINUTE_WATT  # deliberately nonzero, to prove it is NOT what gets returned

    for set_charge_low_power in (True, False):
        best_rate, best_rate_real = find_charge_rate(
            minutes_now,
            9.7,  # soc, kWh - within a 3% hysteresis band of a 10kWh soc_max
            window,
            10.0,  # target_soc - still asking to charge to full
            2500 / MINUTE_WATT,  # max_rate
            10.0,  # soc_max
            {},  # battery_charge_power_curve
            set_charge_low_power,
            10,  # charge_low_power_margin
            battery_rate_min,
            1.0,  # battery_rate_max_scaling
            0.96,  # battery_loss
            log_to,
            current_charge_rate=2500 / MINUTE_WATT,
            full_hysteresis_active=True,
        )
        if best_rate != 0.0 or best_rate_real != 0.0:
            print("**** ERROR: full_hysteresis_active should clamp to 0.0 (not battery_rate_min={}), got best_rate {} best_rate_real {} (set_charge_low_power={}) ****".format(battery_rate_min, best_rate, best_rate_real, set_charge_low_power))
            failed = 1

    # Sanity check: with the flag False (the default, matching every pre-existing caller) the same
    # inputs charge normally rather than being clamped - the feature must be strictly opt-in.
    best_rate, best_rate_real = find_charge_rate(
        minutes_now,
        9.7,
        window,
        10.0,
        2500 / MINUTE_WATT,
        10.0,
        {},
        False,
        10,
        battery_rate_min,
        1.0,
        0.96,
        log_to,
        current_charge_rate=2500 / MINUTE_WATT,
    )
    if best_rate == 0.0:
        print("**** ERROR: find_charge_rate should not clamp when full_hysteresis_active is not passed (default False) ****")
        failed = 1

    return failed


def test_inverter_full_hysteresis_state_machine(my_predbat):
    """
    Exercise Inverter.update_full_hysteresis()'s state transitions directly against a real Inverter
    instance's soc_kw/soc_max, independent of PredBat or any other inverter in a fleet.
    """
    failed = 0
    inv = Inverter(my_predbat, 0)

    def check(label, expected):
        if inv.full_hysteresis_active != expected:
            print("**** ERROR: {} - expected full_hysteresis_active={}, got {} ****".format(label, expected, inv.full_hysteresis_active))
            return 1
        return 0

    original_hysteresis = my_predbat.battery_soc_full_hysteresis
    try:
        # Disabled (default: hysteresis=0) must never activate, however full the battery is.
        my_predbat.battery_soc_full_hysteresis = 0
        inv.full_hysteresis_active = None
        inv.soc_max = 10.0
        inv.soc_kw = 10.0
        inv.update_full_hysteresis()
        failed |= check("disabled at 100%", False)

        # Enabled with a 3% band: 100% -> active
        my_predbat.battery_soc_full_hysteresis = 3.0
        inv.full_hysteresis_active = False
        inv.soc_kw = 10.0
        inv.update_full_hysteresis()
        failed |= check("reaches 100%", True)

        # Still within the band (down to 9.8kWh = 98%, band floor is 97%) -> stays active
        inv.soc_kw = 9.8
        inv.update_full_hysteresis()
        failed |= check("98% still within 3% band", True)

        # Exactly at the floor (97%) -> clears
        inv.soc_kw = 9.7
        inv.update_full_hysteresis()
        failed |= check("97% at the floor of the band", False)

        # Re-enter the band from below (e.g. solar tops it back up to 99%) without touching 100% ->
        # must NOT reactivate, since the inverter is genuinely happy to accept current at 99% when it
        # was not sitting at 100% a moment ago.
        inv.soc_kw = 9.9
        inv.update_full_hysteresis()
        failed |= check("99% approached from below, never hit 100%", False)

        # Reaches 100% again -> active once more
        inv.soc_kw = 10.0
        inv.update_full_hysteresis()
        failed |= check("reaches 100% a second time", True)

        # Drops straight past the band in one step (e.g. a big load spike) -> clears
        inv.soc_kw = 8.0
        inv.update_full_hysteresis()
        failed |= check("drops straight through the band", False)

        # Fractional threshold precision: 0.5% band must not be swallowed by whole-percent rounding.
        my_predbat.battery_soc_full_hysteresis = 0.5
        inv.full_hysteresis_active = True
        inv.soc_kw = 9.949  # 99.49% - below a 99.5% floor -> should clear
        inv.update_full_hysteresis()
        failed |= check("0.5% band: 99.49% is below a 99.5% floor", False)
        inv.full_hysteresis_active = True
        inv.soc_kw = 9.951  # 99.51% - above a 99.5% floor -> should stay active
        inv.update_full_hysteresis()
        failed |= check("0.5% band: 99.51% is above a 99.5% floor", True)

        # The inverter's own reported 100% counts as full even when soc_max sits above the capacity it
        # reports (soc_kw = 97% of a too-large soc_max here), otherwise the setting would silently do nothing
        my_predbat.battery_soc_full_hysteresis = 3.0
        inv.full_hysteresis_active = False
        inv.soc_max = 10.0
        inv.soc_kw = 9.75
        inv.soc_percent_reported = None
        inv.update_full_hysteresis()
        failed |= check("97.5% with no reported percent is not full", False)
        inv.soc_percent_reported = 100.0
        inv.update_full_hysteresis()
        failed |= check("reported 100% latches although soc_kw/soc_max is 97.5%", True)
        inv.soc_percent_reported = 99.0
        inv.soc_kw = 9.7
        inv.update_full_hysteresis()
        failed |= check("reported 99%, computed 97%: clears at the floor", False)
        inv.soc_percent_reported = None

        # soc_kw is rounded to 3 decimals, so a soc_max at finer precision must still latch when truly full
        inv.full_hysteresis_active = False
        inv.soc_max = 9.5664
        inv.soc_kw = dp3(9.5664)  # 9.566, 0.4Wh under soc_max
        inv.update_full_hysteresis()
        failed |= check("full battery with a soc_max finer than 3 decimals", True)
        inv.full_hysteresis_active = False
        inv.soc_kw = 9.565  # 1.4Wh under: genuinely not full
        inv.update_full_hysteresis()
        failed |= check("1.4Wh under soc_max is not full", False)
    finally:
        my_predbat.battery_soc_full_hysteresis = original_hysteresis

    return failed


def test_inverter_full_hysteresis_restores_after_restart(my_predbat):
    """
    full_hysteresis_active starts as None on a freshly constructed Inverter (a fresh process has no
    memory of whether the battery was previously at 100% and hasn't yet dropped through the hysteresis
    band) - the very first call must restore this inverter's own entry from the predbat.status sensor's
    per-inverter dict attribute rather than assuming not-active, since the real battery may already be
    sitting inside the hysteresis band when Predbat restarts and has no other way to know that.
    """
    failed = 0
    status_entity = my_predbat.prefix + ".status"
    original_status = my_predbat.ha_interface.dummy_items.get(status_entity)
    original_hysteresis = my_predbat.battery_soc_full_hysteresis

    try:
        my_predbat.battery_soc_full_hysteresis = 3.0
        inv = Inverter(my_predbat, 0)
        inv.soc_max = 10.0
        inv.soc_kw = 9.8  # inside the band either way, so the restored value is what decides

        # Simulate a previous run having published "active" for THIS inverter's id before this
        # process started, plus a different (inactive) state for a second inverter, to confirm each
        # inverter restores only its own entry rather than a shared/fleet-wide value.
        my_predbat.ha_interface.dummy_items[status_entity] = {"state": "Idle", "battery_full_hysteresis_active": {"0": True, "1": False}}
        inv.full_hysteresis_active = None
        inv.update_full_hysteresis()
        if inv.full_hysteresis_active is not True:
            print("**** ERROR: expected restored state True from predbat.status attribute for inverter 0, got {} ****".format(inv.full_hysteresis_active))
            failed = 1

        inv2 = Inverter(my_predbat, 0)  # construct safely (the fixture is only configured for
        # num_inverters=1, so __init__ with id=1 would fail on unconfigured per-inverter args lists);
        # override id afterwards purely to exercise update_full_hysteresis()'s per-id dict lookup,
        # which is all that's needed to prove restoration is keyed by id and not shared across inverters
        inv2.id = 1
        inv2.soc_max = 10.0
        inv2.soc_kw = 9.8
        inv2.full_hysteresis_active = None
        inv2.update_full_hysteresis()
        if inv2.full_hysteresis_active is not False:
            print("**** ERROR: expected restored state False from predbat.status attribute for inverter 1, got {} ****".format(inv2.full_hysteresis_active))
            failed = 1

        # And the case with nothing published before (fresh install) -> defaults to not-active rather
        # than assuming the worst.
        my_predbat.ha_interface.dummy_items.pop(status_entity, None)
        inv.full_hysteresis_active = None
        inv.update_full_hysteresis()
        if inv.full_hysteresis_active is not False:
            print("**** ERROR: expected default False with no prior published state, got {} ****".format(inv.full_hysteresis_active))
            failed = 1
    finally:
        my_predbat.battery_soc_full_hysteresis = original_hysteresis
        if original_status is None:
            my_predbat.ha_interface.dummy_items.pop(status_entity, None)
        else:
            my_predbat.ha_interface.dummy_items[status_entity] = original_status

    return failed


def test_multi_inverter_full_hysteresis_independence(my_predbat):
    """
    Critical multi-inverter case: each inverter's own BMS clamps independently at its own 100%, so a
    fleet-wide combined SoC percentage cannot represent this correctly (a 2x10kWh fleet at 10kWh+8kWh
    is 90% combined, which would never trip a 3% fleet-wide check even though inverter 0 has already
    hit its own real clamp). Confirms inverter 0 activates while inverter 1 - on the same PredBat,
    same hysteresis setting, but with plenty of headroom - does not.
    """
    failed = 0
    original_hysteresis = my_predbat.battery_soc_full_hysteresis
    try:
        my_predbat.battery_soc_full_hysteresis = 3.0

        inv0 = Inverter(my_predbat, 0)
        inv0.soc_max = 10.0
        inv0.soc_kw = 10.0  # full - this inverter's BMS has clamped
        inv0.full_hysteresis_active = False
        inv0.update_full_hysteresis()

        inv1 = Inverter(my_predbat, 0)  # constructed with id=0 (the fixture is only configured for
        # num_inverters=1); id is overridden below purely as a label, not exercised for restoration
        # here - what this test proves is that two separate Inverter INSTANCES track full_hysteresis_
        # active independently from their own soc_kw, which is the actual multi-inverter divergence bug
        inv1.id = 1
        inv1.soc_max = 10.0
        inv1.soc_kw = 8.0  # 80% - well clear of the band, unaffected
        inv1.full_hysteresis_active = False
        inv1.update_full_hysteresis()

        if inv0.full_hysteresis_active is not True:
            print("**** ERROR: inverter 0 at 100% should be hysteresis-active, got {} ****".format(inv0.full_hysteresis_active))
            failed = 1
        if inv1.full_hysteresis_active is not False:
            print("**** ERROR: inverter 1 at 80% should NOT be hysteresis-active (must not be affected by inverter 0's state), got {} ****".format(inv1.full_hysteresis_active))
            failed = 1
    finally:
        my_predbat.battery_soc_full_hysteresis = original_hysteresis

    return failed


def test_battery_full_hysteresis_kernel_parity(my_predbat):
    """
    The C++ kernel mirrors the hysteresis clamp independently (prediction_kernel.cpp), since the
    kernel does not call the Python utils.py functions. Run a hysteresis-active scenario through both
    engines via the existing dual_run parity harness and confirm they agree bit-for-bit, AND that the
    clamp is genuinely doing something (soc barely moves) rather than both engines just happening to
    agree on an unrelated no-op.

    This seeds the simulation's fleet-wide aggregate flag directly (battery_full_hysteresis_active),
    matching how update_battery_full_hysteresis_aggregate() derives it from the per-inverter flags in
    real use - the aggregate itself is exercised here, per-inverter tracking is covered above.

    Skips (rather than fails) if the kernel is not available in this environment, matching the
    skip/require convention of tests/test_kernel_parity.py.
    """
    import os as _os

    from prediction_kernel import load_kernel
    from prediction import Prediction
    from tests.test_kernel_parity import dual_run, make_step_data
    from tests.test_infra import reset_inverter, reset_rates
    from const import PV_SCENARIO_NOMINAL

    lib = load_kernel(print)
    if not lib:
        if _os.environ.get("PREDBAT_KERNEL_REQUIRED") == "1":
            print("**** ERROR: kernel required (PREDBAT_KERNEL_REQUIRED=1) but not available ****")
            return 1
        print("Kernel not available in this environment - skipping kernel parity check (Python-only coverage above still applies)")
        return 0

    failed = 0
    try:
        reset_inverter(my_predbat)
        reset_rates(my_predbat, 10.0, 5.0)
        my_predbat.battery_rate_max_export = my_predbat.battery_rate_max_discharge
        my_predbat.battery_soc_full_hysteresis = 3.0
        my_predbat.battery_full_hysteresis_active = True  # still within the band from a previous 100%, per the scenario below
        # Start WITHIN the hysteresis band (98% of a 10kWh battery, 3% band -> floor is 97%), not
        # exactly at soc_max: a target of soc_max is always <= soc_max in real use, so "soc <
        # charge_limit_n" (the force-charge trigger) is never true exactly at 100% regardless of
        # hysteresis - the real scenario hysteresis has to defend against is soc sitting just below
        # 100% with a still-unmet 100% target, which is exactly what would otherwise resume charging.
        my_predbat.soc_kw = my_predbat.soc_max - 0.2
        starting_soc = my_predbat.soc_kw
        pv_step, pv10_step, load_step, load10_step = make_step_data(my_predbat, pv_kw=0.0, load_kw=0.0)

        # One charge window covering the whole forecast at full (100%) target - soc(98%) < charge_limit_n
        # (100%) is true, so this genuinely enters the force-charge branch in both engines; if hysteresis
        # were not applied identically in both, this would charge straight back up to 100%.
        charge_window = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + my_predbat.forecast_minutes, "average": 10.0}]
        charge_limit = [my_predbat.soc_max]
        export_window = []
        export_limits = []
        end_record = my_predbat.forecast_minutes

        failed |= dual_run("battery_full_hysteresis", my_predbat, pv_step, pv10_step, load_step, load10_step, charge_limit, charge_window, export_window, export_limits, PV_SCENARIO_NOMINAL, end_record)

        # Confirm the clamp actually suppressed charging in the Python engine (dual_run already proved the
        # kernel matches it bit-for-bit, so checking one side is enough): soc should not have grown AT ALL
        # from its 98% starting point in the entire window run with pv/load both zero and battery_rate_min
        # 0 (reset_inverter()) - if it grew even slightly the force-charge branch charged despite hysteresis.
        my_predbat.prediction_kernel_enable = False
        prediction = Prediction(my_predbat, pv_step, pv10_step, load_step, load10_step)
        result = prediction.run_prediction(charge_limit, charge_window, export_window, export_limits, PV_SCENARIO_NOMINAL, end_record, save=None, cache=False)
        final_soc = result[5]
        if abs(final_soc - starting_soc) > 1e-6:
            print("**** ERROR: expected soc to stay at its starting point ({}, within the hysteresis band) with hysteresis active and battery_rate_min=0, got {} - the clamp may not be suppressing charge ****".format(starting_soc, final_soc))
            failed = 1
    finally:
        my_predbat.battery_soc_full_hysteresis = 0
        my_predbat.battery_full_hysteresis_active = False
        my_predbat.prediction_kernel_enable = True

    return failed


def test_battery_full_hysteresis_seed_cleared_below_band(my_predbat):
    """
    The plan models ONE combined battery, so the fleet-wide seed (any inverter latched) is re-evaluated
    from the combined SoC on the first simulated minute. With one inverter full and the other low, the
    combined SoC is well below the floor, so the seed is cleared at minute 0 and the plan charges normally
    (live control still clamps the full inverter). Python and the C++ kernel must agree on that, and the
    plan must really charge, not stay clamped.
    """
    import os as _os

    from prediction_kernel import load_kernel
    from prediction import Prediction
    from tests.test_kernel_parity import dual_run, make_step_data
    from tests.test_infra import reset_inverter, reset_rates
    from const import PV_SCENARIO_NOMINAL

    lib = load_kernel(print)
    if not lib:
        if _os.environ.get("PREDBAT_KERNEL_REQUIRED") == "1":
            print("**** ERROR: kernel required (PREDBAT_KERNEL_REQUIRED=1) but not available ****")
            return 1
        print("Kernel not available in this environment - skipping seed-cleared parity check")
        return 0

    failed = 0
    try:
        reset_inverter(my_predbat)
        reset_rates(my_predbat, 10.0, 5.0)
        my_predbat.battery_rate_max_export = my_predbat.battery_rate_max_discharge
        my_predbat.battery_soc_full_hysteresis = 3.0
        my_predbat.battery_full_hysteresis_active = True  # one inverter latched full...
        my_predbat.soc_kw = my_predbat.soc_max * 0.6  # ...but the combined battery is at 60%
        starting_soc = my_predbat.soc_kw
        pv_step, pv10_step, load_step, load10_step = make_step_data(my_predbat, pv_kw=0.0, load_kw=0.0)
        charge_window = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + my_predbat.forecast_minutes, "average": 10.0}]
        charge_limit = [my_predbat.soc_max]
        end_record = my_predbat.forecast_minutes

        failed |= dual_run("battery_full_hysteresis_seed_cleared", my_predbat, pv_step, pv10_step, load_step, load10_step, charge_limit, charge_window, [], [], PV_SCENARIO_NOMINAL, end_record)

        my_predbat.prediction_kernel_enable = False
        prediction = Prediction(my_predbat, pv_step, pv10_step, load_step, load10_step)
        result = prediction.run_prediction(charge_limit, charge_window, [], [], PV_SCENARIO_NOMINAL, end_record, save=None, cache=False)
        final_soc = result[5]
        if final_soc <= starting_soc + 1.0:
            print("**** ERROR: the seed should be cleared at minute 0 when the combined SoC is 60% (below the 97% floor) so the plan charges, soc stayed {} -> {} ****".format(starting_soc, final_soc))
            failed = 1
    finally:
        my_predbat.battery_soc_full_hysteresis = 0
        my_predbat.battery_full_hysteresis_active = False
        my_predbat.prediction_kernel_enable = True

    return failed


def test_record_status_preserves_hysteresis_when_no_inverters(my_predbat):
    """
    record_status() can be called from several early-startup error paths (e.g. "Template
    Configuration" or "components failed to start") before fetch_inverter_data() has ever run, when
    self.inverters is still empty. Since dashboard_item() replaces the whole attributes dict each
    call, naively computing the per-inverter hysteresis dict from an empty self.inverters would wipe
    out whatever was persisted from a previous run. Confirms record_status() preserves the existing
    persisted value in that situation, and still updates it normally once inverters are present.
    """
    failed = 0
    status_entity = my_predbat.prefix + ".status"
    original_status = my_predbat.ha_interface.dummy_items.get(status_entity)
    original_inverters = my_predbat.inverters

    try:
        # Simulate a previous run having persisted real per-inverter state.
        my_predbat.ha_interface.dummy_items[status_entity] = {"state": "Idle", "battery_full_hysteresis_active": {"0": True}}

        # An early-startup error path: no inverters fetched yet.
        my_predbat.inverters = []
        my_predbat.record_status("Error: Some components failed to start (phase0)", had_errors=True)
        preserved = my_predbat.ha_interface.dummy_items[status_entity].get("battery_full_hysteresis_active")
        if preserved != {"0": True}:
            print("**** ERROR: record_status() with no inverters should preserve the prior persisted dict, got {} ****".format(preserved))
            failed = 1

        # Once a real inverter exists, record_status() should reflect its actual current state, not
        # the stale preserved value forever.
        inv = Inverter(my_predbat, 0)
        inv.full_hysteresis_active = False
        my_predbat.inverters = [inv]
        my_predbat.record_status("Idle")
        updated = my_predbat.ha_interface.dummy_items[status_entity].get("battery_full_hysteresis_active")
        if updated != {"0": False}:
            print("**** ERROR: record_status() with a real inverter present should publish its current state, got {} ****".format(updated))
            failed = 1
    finally:
        my_predbat.inverters = original_inverters
        if original_status is None:
            my_predbat.ha_interface.dummy_items.pop(status_entity, None)
        else:
            my_predbat.ha_interface.dummy_items[status_entity] = original_status

    return failed


def test_dashboard_display_reflects_hysteresis_band(my_predbat):
    """
    get_charge_rate_kw() (the dashboard's per-window planned-rate display) must agree with the latch the
    plan simulation used, not with a spatial test of the SoC:
      - nothing changes when the feature is disabled (hysteresis=0), even with soc at soc_max
      - a window at 100% SoC shows 0, and so does a later slot still inside the band after the latch set
      - a charge that is only passing up through the band (never reached 100%) shows its real rate
      - once SoC has fallen to 100% minus the band the latch has cleared and the rate is real again
      - a live seed of active holds the latch while SoC sits inside the band
    """
    failed = 0
    from tests.test_infra import reset_inverter

    original_hysteresis = my_predbat.battery_soc_full_hysteresis
    original_active = my_predbat.battery_full_hysteresis_active
    original_soc_best = my_predbat.predict_soc_best
    try:
        reset_inverter(my_predbat)
        my_predbat.soc_max = 10.0
        my_predbat.battery_rate_max_charge = 2500 / MINUTE_WATT
        my_predbat.charge_window_best = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 60}]
        my_predbat.charge_limit_best = [my_predbat.soc_max]
        my_predbat.set_charge_low_power = False
        my_predbat.battery_full_hysteresis_active = False

        def rate_at(minute, soc_by_minute, hysteresis=3.0):
            my_predbat.battery_soc_full_hysteresis = hysteresis
            my_predbat.predict_soc_best = soc_by_minute
            return my_predbat.get_charge_rate_kw(0, my_predbat.minutes_now + minute, minute, {})

        checks = [
            ("disabled: soc at soc_max is unaffected", rate_at(0, {0: 10.0}, hysteresis=0), True),
            ("soc at 100% latches", rate_at(0, {0: 10.0}), False),
            ("held inside the band after reaching 100%", rate_at(10, {0: 10.0, 5: 9.9, 10: 9.8}), False),
            ("charging up through the band never latches", rate_at(5, {0: 9.0, 5: 9.8}), True),
            ("cleared once soc is at 100% minus the band", rate_at(15, {0: 10.0, 5: 9.8, 10: 8.0, 15: 7.0}), True),
        ]
        my_predbat.battery_full_hysteresis_active = True
        checks.append(("live seed active holds the latch inside the band", rate_at(0, {0: 9.8}), False))
        checks.append(("live seed is cleared once soc is below the band", rate_at(5, {0: 9.8, 5: 6.5}), True))
        for name, rate, expect_nonzero in checks:
            if (rate > 0) != expect_nonzero:
                print("**** ERROR: dashboard rate - {}: expected {}, got {} ****".format(name, "nonzero" if expect_nonzero else "0", rate))
                failed = 1
    finally:
        my_predbat.battery_soc_full_hysteresis = original_hysteresis
        my_predbat.battery_full_hysteresis_active = original_active
        my_predbat.predict_soc_best = original_soc_best

    return failed


def test_record_status_keeps_persisted_latch_for_unread_inverter(my_predbat):
    """
    An inverter's full_hysteresis_active is None until its first update_status() has run. If record_status()
    is called in that window (the first cycle raised before update_status) it must carry the persisted entry
    forward, not publish None or False over the latch the feature exists to keep across a restart. An
    inverter whose flag has been computed publishes that value.
    """
    failed = 0
    status_entity = my_predbat.prefix + ".status"
    original_status = my_predbat.ha_interface.dummy_items.get(status_entity)
    original_inverters = my_predbat.inverters

    try:
        my_predbat.ha_interface.dummy_items[status_entity] = {"state": "Idle", "battery_full_hysteresis_active": {"0": True, "1": True}}
        # Only .id and .full_hysteresis_active are read, so light stand-ins avoid needing a second configured inverter
        unread = SimpleNamespace(id=0, full_hysteresis_active=None)
        computed = SimpleNamespace(id=1, full_hysteresis_active=False)
        my_predbat.inverters = [unread, computed]
        my_predbat.record_status("Error: Exception raised", had_errors=True)
        published = my_predbat.ha_interface.dummy_items[status_entity].get("battery_full_hysteresis_active")
        if published != {"0": True, "1": False}:
            print("**** ERROR: unread inverter should keep its persisted latch and a computed one publish its own, got {} ****".format(published))
            failed = 1

        # No persisted entry for an unread inverter: not active.
        my_predbat.ha_interface.dummy_items[status_entity] = {"state": "Idle"}
        my_predbat.record_status("Error: Exception raised", had_errors=True)
        published = my_predbat.ha_interface.dummy_items[status_entity].get("battery_full_hysteresis_active")
        if published != {"0": False, "1": False}:
            print("**** ERROR: unread inverter with nothing persisted should publish False, got {} ****".format(published))
            failed = 1
    finally:
        my_predbat.inverters = original_inverters
        if original_status is None:
            my_predbat.ha_interface.dummy_items.pop(status_entity, None)
        else:
            my_predbat.ha_interface.dummy_items[status_entity] = original_status

    return failed


def test_battery_full_hysteresis_aggregate(my_predbat):
    """
    update_battery_full_hysteresis_aggregate() seeds the single combined simulated battery: active if ANY
    inverter's latch is set. One inverter full and one at 50% is active; both clear is not; an inverter whose
    flag has not been computed yet (None) does not count as active.
    """
    failed = 0
    original_inverters = my_predbat.inverters
    original_active = my_predbat.battery_full_hysteresis_active
    try:
        full = SimpleNamespace(id=0, full_hysteresis_active=True)
        half = SimpleNamespace(id=1, full_hysteresis_active=False)
        unread = SimpleNamespace(id=2, full_hysteresis_active=None)

        for name, inverters, expect in (
            ("one full, one at 50%", [full, half], True),
            ("both clear", [half, half], False),
            ("an unread inverter is not active", [half, unread], False),
            ("full alongside an unread one", [unread, full], True),
            ("no inverters", [], False),
        ):
            my_predbat.inverters = inverters
            my_predbat.update_battery_full_hysteresis_aggregate()
            if my_predbat.battery_full_hysteresis_active is not expect:
                print("**** ERROR: hysteresis aggregate - {}: expected {}, got {} ****".format(name, expect, my_predbat.battery_full_hysteresis_active))
                failed = 1
    finally:
        my_predbat.inverters = original_inverters
        my_predbat.battery_full_hysteresis_active = original_active

    return failed


def test_battery_soc_full_hysteresis_config_registered(my_predbat):
    """
    battery_soc_full_hysteresis must be a registered CONFIG_ITEMS entry, not just a class attribute
    with a Python-level default. Without a config.py entry, get_arg("battery_soc_full_hysteresis")
    (fetch.py) returns None instead of the intended default of 0 - which every other test in this file
    masks by setting my_predbat.battery_soc_full_hysteresis directly, bypassing config loading
    entirely. A None here has no effect on the pure-Python engine (falsy, same as 0), but crashes
    ctypes marshalling into the C++ kernel context ("must be real number, not NoneType") the moment
    any scenario tries to route through the kernel - silently, since nothing here fails until that
    specific code path runs. This regressed once already (the config.py entry was silently dropped by
    a merge that also added unrelated entries at the same spot) without any other test catching it.
    """
    failed = 0
    from config import CONFIG_ITEMS

    names = [item.get("name") for item in CONFIG_ITEMS]
    if "battery_soc_full_hysteresis" not in names:
        print("**** ERROR: battery_soc_full_hysteresis is not a registered CONFIG_ITEMS entry in config.py - get_arg() will return None instead of a real default ****")
        failed = 1

    if my_predbat.battery_soc_full_hysteresis is None:
        print("**** ERROR: my_predbat.battery_soc_full_hysteresis is None (expected a numeric default, e.g. 0) - this will crash C++ kernel context marshalling the moment a kernel-routed scenario runs ****")
        failed = 1
    elif not isinstance(my_predbat.battery_soc_full_hysteresis, (int, float)):
        print("**** ERROR: my_predbat.battery_soc_full_hysteresis is {} ({}), expected a plain number ****".format(my_predbat.battery_soc_full_hysteresis, type(my_predbat.battery_soc_full_hysteresis)))
        failed = 1

    return failed
