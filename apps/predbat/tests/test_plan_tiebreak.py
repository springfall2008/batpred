# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""Tests for the near-tie plan fragmentation tie-break used in calculate_plan().

When a freshly optimised plan is not better than the incumbent by metric_min_improvement_plan,
Predbat keeps the incumbent. Under flat export rates that locks in a fragmented (split) export
schedule even though the fresh plan is a cleaner single block. The tie-break lets the cleaner
plan win a near-tie provided it is no worse on cost.
"""

from datetime import timedelta


def _check(cond, message, failures):
    """Record a failure message if the condition is not met."""
    if not cond:
        print("ERROR: {}".format(message))
        failures.append(message)


def _fragmentation_tests(my_predbat, failures):
    """plan_fragmentation counts contiguous active (charge/export) segments split by gaps/mode changes."""
    my_predbat.reserve = 0.4

    # Three adjacent 30-minute export windows all discharging = one contiguous block = 1 segment.
    ew = [{"start": 0, "end": 30}, {"start": 30, "end": 60}, {"start": 60, "end": 90}]
    _check(my_predbat.plan_fragmentation([], [], ew, [0.0, 0.0, 0.0]) == 1, "contiguous export block should be 1 segment", failures)

    # Same span but the middle slot is off (100) -> a time gap -> two separate export runs = 2 segments.
    _check(my_predbat.plan_fragmentation([], [], ew, [0.0, 100.0, 0.0]) == 2, "export split by an idle slot should be 2 segments", failures)

    # Staircase targets (all discharging, all adjacent) is still one block - differing depth is not a split.
    _check(my_predbat.plan_fragmentation([], [], ew, [28.0, 7.0, 6.0]) == 1, "adjacent discharge windows are one segment regardless of depth", failures)

    # Freeze (99) and off (100) are not battery export, so they are inactive -> 0 segments.
    _check(my_predbat.plan_fragmentation([], [], ew, [99.0, 100.0, 99.0]) == 0, "freeze/off export windows are inactive", failures)

    # A charge window (target above reserve) adjacent to an export window is a mode change = 2 segments.
    cw = [{"start": 0, "end": 30}]
    ew2 = [{"start": 30, "end": 60}]
    _check(my_predbat.plan_fragmentation(cw, [5.0], ew2, [0.0]) == 2, "adjacent charge then export is a mode change = 2 segments", failures)

    # A charge window at/below reserve is not charging -> inactive.
    _check(my_predbat.plan_fragmentation([{"start": 0, "end": 30}], [0.4], [], []) == 0, "charge target at reserve is inactive", failures)

    # The real scenario: split evening (3 runs with gaps) must be more fragmented than the merged block (1 run).
    split_ew = [{"start": 1250, "end": 1350}, {"start": 1370, "end": 1410}, {"start": 1425, "end": 1440}]
    merged_ew = [{"start": 1250, "end": 1410}]
    frag_split = my_predbat.plan_fragmentation([], [], split_ew, [28.0, 7.0, 6.0])
    frag_merged = my_predbat.plan_fragmentation([], [], merged_ew, [0.0])
    _check(frag_split > frag_merged, "split evening ({}) should be more fragmented than merged ({})".format(frag_split, frag_merged), failures)


def _tiebreak_decision_tests(my_predbat, failures):
    """should_replace_plan: adopt new on a clear win, or on a near-tie if no worse and strictly cleaner."""
    my_predbat.metric_min_improvement_plan = 2.0

    # Clearly better (gap >= threshold) always adopts the new plan, regardless of fragmentation.
    _check(my_predbat.should_replace_plan(-100.0, -103.0, 1, 5) is True, "clear improvement adopts new plan", failures)

    # Real near-tie from the trefor2 case: prev split -224.78, new merged -226.57 (1.79p better), cleaner.
    _check(my_predbat.should_replace_plan(-224.78, -226.57, 5, 1) is True, "near-tie cleaner+cheaper plan adopts new", failures)

    # Near-tie but equally fragmented -> keep previous (preserves anti-jitter hysteresis).
    _check(my_predbat.should_replace_plan(-224.78, -226.57, 3, 3) is False, "near-tie equal fragmentation keeps previous", failures)

    # Near-tie, new is cleaner but MORE expensive (gap < 0) -> keep previous (never raise cost).
    _check(my_predbat.should_replace_plan(-226.57, -224.78, 5, 1) is False, "cleaner but costlier plan is rejected", failures)

    # Near-tie, new is cheaper but MORE fragmented -> keep previous.
    _check(my_predbat.should_replace_plan(-224.78, -225.0, 1, 4) is False, "cheaper but more fragmented plan is rejected", failures)

    # Exactly cost-neutral (gap == 0) but cleaner -> adopt new.
    _check(my_predbat.should_replace_plan(-200.0, -200.0, 4, 2) is True, "cost-neutral cleaner plan adopts new", failures)


def _boost_tiebreak_tests(my_predbat, failures):
    """should_replace_plan: on the first replan of a boosted dispatch run, a plan that scores better and costs no more wins a near-tie."""
    my_predbat.metric_min_improvement_plan = 2.0
    saved_tiebreak = my_predbat.io_confirmed_tiebreak
    try:
        my_predbat.io_confirmed_tiebreak = False
        # No fresh boost (none, or later in the run): a same-cost plan ahead only by a fraction of a penny keeps the incumbent, as before
        _check(my_predbat.should_replace_plan(217.889, 217.739, 3, 3, cost_prev=237.425, cost_new=237.425) is False, "no fresh boost, same-cost near-tie keeps previous", failures)

        my_predbat.io_confirmed_tiebreak = True
        # Boosted: the same cost and a better score - the bird-in-hand credit - adopts the new plan
        _check(my_predbat.should_replace_plan(217.889, 217.739, 3, 3, cost_prev=237.425, cost_new=237.425) is True, "boosted same-cost better-scoring plan adopts new", failures)
        # Cheaper and better scoring adopts too
        _check(my_predbat.should_replace_plan(217.889, 217.739, 3, 3, cost_prev=237.425, cost_new=237.0) is True, "boosted cheaper better-scoring plan adopts new", failures)
        # A real cost increase is never bought with the credit
        _check(my_predbat.should_replace_plan(217.889, 217.739, 3, 3, cost_prev=237.425, cost_new=237.5) is False, "boosted costlier plan keeps previous", failures)
        # An equal score is no reason to change
        _check(my_predbat.should_replace_plan(217.889, 217.889, 3, 3, cost_prev=237.425, cost_new=237.425) is False, "boosted equal-score plan keeps previous", failures)
        # Without the costs (any other caller) the rule does not apply
        _check(my_predbat.should_replace_plan(217.889, 217.739, 3, 3) is False, "boosted without costs keeps previous", failures)
    finally:
        my_predbat.io_confirmed_tiebreak = saved_tiebreak


def _forced_replace_tests(my_predbat, failures):
    """should_replace_plan: after a dispatch is cancelled the new plan wins however the incumbent scores (#6361)."""
    my_predbat.metric_min_improvement_plan = 1.0
    saved_forced = my_predbat.plan_replace_forced
    try:
        # The log's own numbers: incumbent metric 1732.65 (cost 1198.37) against a cheaper new plan scoring 1890.16 (cost 1146.78)
        my_predbat.plan_replace_forced = False
        _check(my_predbat.should_replace_plan(1732.65, 1890.16, 3, 3, cost_prev=1198.37, cost_new=1146.78) is False, "without a cancelled dispatch the better-scoring incumbent is kept", failures)
        my_predbat.plan_replace_forced = True
        _check(my_predbat.should_replace_plan(1732.65, 1890.16, 3, 3, cost_prev=1198.37, cost_new=1146.78) is True, "after a cancelled dispatch the new plan replaces a better-scoring incumbent", failures)
        # Also without costs, as other callers pass none
        _check(my_predbat.should_replace_plan(1732.65, 1890.16, 3, 3) is True, "forced replace does not need the costs", failures)
    finally:
        my_predbat.plan_replace_forced = saved_forced


def _withdrawn_dispatch_tests(my_predbat, failures):
    """io_dispatch_withdrawn_update: a dispatch the supplier withdraws from under a charge the plan holds forces the next replan."""
    saved = {name: getattr(my_predbat, name) for name in ("io_adjusted", "rate_import", "io_dispatch_minutes_prev", "plan_replace_forced", "plan_valid", "minutes_now", "midnight_utc", "charge_window_best", "charge_limit_best")}

    def cycle(minutes_now, dispatch, save=True, rates=True):
        """One fetch at minutes_now with the dispatch minutes given as (start, end) runs, and no import rates if rates is False."""
        my_predbat.minutes_now = minutes_now
        my_predbat.rate_import = {minute: 39.05 for minute in range(0, 2880)} if rates else {}
        my_predbat.io_adjusted = {minute: True for start, end in dispatch for minute in range(start, end)}
        return my_predbat.io_dispatch_withdrawn_update(save=save)

    def restart(charge_window, charge_limit):
        """A plan in force with nothing remembered from an earlier cycle."""
        my_predbat.io_dispatch_minutes_prev = None
        my_predbat.plan_replace_forced = False
        my_predbat.plan_valid = True
        my_predbat.charge_window_best = charge_window
        my_predbat.charge_limit_best = charge_limit

    try:
        # The case from the log: a dispatch 14:43-15:30 has the battery charging 14:30-15:30, then at 14:58 Octopus ends it at 15:00
        restart([{"start": 870, "end": 930}, {"start": 1410, "end": 1770}], [10.0, 10.0])
        _check(cycle(895, [(870, 930)]) is False and not my_predbat.plan_replace_forced, "the first cycle has nothing to compare with", failures)
        _check(cycle(895, [(870, 930)]) is False and not my_predbat.plan_replace_forced, "an unchanged dispatch does not force a replan", failures)
        _check(cycle(898, [(870, 900)]) is True and my_predbat.plan_replace_forced, "a dispatch shortened under the charge in force forces the next replan", failures)
        my_predbat.plan_replace_forced = False
        _check(cycle(900, [(870, 900)]) is False and not my_predbat.plan_replace_forced, "the withdrawal is acted on once, not every cycle", failures)

        # A dispatch that simply runs its course gives up no minutes from now onwards
        restart([{"start": 870, "end": 930}], [10.0])
        cycle(925, [(870, 930)])
        _check(cycle(930, []) is False and not my_predbat.plan_replace_forced, "a dispatch that ends on time does not force a replan", failures)

        # Dropped altogether while still ahead, with a charge planned in it
        restart([{"start": 1200, "end": 1260}], [10.0])
        cycle(900, [(1200, 1260)])
        _check(cycle(905, []) is True and my_predbat.plan_replace_forced, "a future dispatch dropped under a planned charge forces the next replan", failures)

        # The plan does not charge in the withdrawn minutes: no window there, or one that is off
        restart([{"start": 1410, "end": 1770}], [10.0])
        cycle(895, [(870, 930)])
        _check(cycle(898, [(870, 900)]) is False and not my_predbat.plan_replace_forced, "a withdrawal the plan does not charge in keeps the hysteresis", failures)
        restart([{"start": 870, "end": 930}], [0.0])
        cycle(895, [(870, 930)])
        _check(cycle(898, [(870, 900)]) is False and not my_predbat.plan_replace_forced, "a withdrawal under a charge window that is off keeps the hysteresis", failures)

        # Inside the fixed off-peak window a dispatch never changes the rate
        restart([{"start": 1410, "end": 1770}], [10.0])
        cycle(900, [(1500, 1560)])
        _check(cycle(905, []) is False and not my_predbat.plan_replace_forced, "a dispatch withdrawn inside the fixed off-peak window does not force a replan", failures)

        # No plan in force to protect, and a tariff comparison (save False) neither compares nor advances the state
        restart([{"start": 870, "end": 930}], [10.0])
        cycle(895, [(870, 930)])
        my_predbat.plan_valid = False
        _check(cycle(898, [(870, 900)]) is False and not my_predbat.plan_replace_forced, "without a valid plan there is nothing to replace", failures)
        restart([{"start": 870, "end": 930}], [10.0])
        cycle(895, [(870, 930)])
        remembered = my_predbat.io_dispatch_minutes_prev
        _check(cycle(898, [(870, 900)], save=False) is False and not my_predbat.plan_replace_forced and my_predbat.io_dispatch_minutes_prev is remembered, "a comparison run leaves the state alone", failures)
        _check(cycle(898, [(870, 900)]) is True and my_predbat.plan_replace_forced, "and the live cycle after it still sees the withdrawal", failures)

        # A cycle whose import rates did not load marks no dispatch at all, which is not a withdrawal (#6813)
        restart([{"start": 870, "end": 930}], [10.0])
        cycle(885, [(870, 930)])
        _check(cycle(890, [], rates=False) is False and not my_predbat.plan_replace_forced, "a cycle with no import rates is not read as a withdrawal", failures)
        _check(cycle(895, [(870, 930)]) is False and not my_predbat.plan_replace_forced, "the dispatch still listed once the rates return does not force a replan", failures)
        cycle(895, [], rates=False)
        _check(cycle(898, [(870, 900)]) is True and my_predbat.plan_replace_forced, "a dispatch shortened while the rates were missing is seen once they return", failures)

        # Over midnight the minutes are counted from a new midnight: 06:00-06:30 was 1800-1830 and is now 360-390
        midnight = my_predbat.midnight_utc
        restart([{"start": 360, "end": 390}], [10.0])
        my_predbat.midnight_utc = midnight - timedelta(days=1)
        cycle(1435, [(1800, 1830)])
        my_predbat.midnight_utc = midnight
        _check(cycle(0, [(360, 390)]) is False and not my_predbat.plan_replace_forced, "a dispatch carried over midnight is not read as withdrawn", failures)
        my_predbat.midnight_utc = midnight - timedelta(days=1)
        cycle(1435, [(1800, 1830)])
        my_predbat.midnight_utc = midnight
        _check(cycle(0, []) is True and my_predbat.plan_replace_forced, "a dispatch withdrawn over midnight is still seen", failures)
    finally:
        for name, value in saved.items():
            setattr(my_predbat, name, value)


def _scoring_pair_tests(my_predbat, failures):
    """plan_scoring_pair: selection scores the pre-clip plans, and never mixes a clipped side with a pre-clip one.

    Clipping sets the percentage actually sent to the inverter. It is a no-op in the expected case but moves the
    metric through the PV10 branch by an amount that depends on plan shape, so comparing post-clip decides
    between plans on a difference clipping invented rather than one the plans really have.
    """
    clipped_new = ([1.0], [{"start": 0, "end": 30}], [{"start": 30, "end": 60}], [100.0])
    clipped_prev = ([2.0], [{"start": 0, "end": 30}], [{"start": 30, "end": 60}], [100.0])
    preclip_new = ([3.0], [{"start": 0, "end": 30}], [{"start": 30, "end": 60}], [0.0])
    preclip_prev = ([4.0], [{"start": 0, "end": 30}], [{"start": 30, "end": 60}], [0.0])

    # Both pre-clip snapshots available: score the plans as optimised
    pair = my_predbat.plan_scoring_pair(clipped_new, clipped_prev, preclip_new, preclip_prev)
    _check(pair == (preclip_new, preclip_prev), "with both snapshots the pre-clip plans are scored", failures)

    # No incumbent snapshot (first recompute after a restart): fall back to clipped on BOTH sides, never a mix,
    # otherwise the new plan is scored untaxed against a taxed incumbent and wins on the difference
    pair = my_predbat.plan_scoring_pair(clipped_new, clipped_prev, preclip_new, None)
    _check(pair == (clipped_new, clipped_prev), "without an incumbent snapshot both sides fall back to clipped", failures)

    pair = my_predbat.plan_scoring_pair(clipped_new, clipped_prev, None, preclip_prev)
    _check(pair == (clipped_new, clipped_prev), "without a new snapshot both sides fall back to clipped", failures)


def run_plan_tiebreak_tests(my_predbat):
    """Run the plan fragmentation tie-break tests. Returns True on failure."""
    print("**** Running plan tie-break tests ****")
    failures = []
    _fragmentation_tests(my_predbat, failures)
    _tiebreak_decision_tests(my_predbat, failures)
    _boost_tiebreak_tests(my_predbat, failures)
    _forced_replace_tests(my_predbat, failures)
    _withdrawn_dispatch_tests(my_predbat, failures)
    _scoring_pair_tests(my_predbat, failures)
    return len(failures) > 0
