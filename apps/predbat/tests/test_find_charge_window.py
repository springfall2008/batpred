# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init


def _assert_window(name, start, end, average, expected_start, expected_end, expected_average=None):
    """Helper: assert window fields and return 0/1 failed."""
    failed = 0
    if start != expected_start:
        print("ERROR: {}: expected start={}, got start={}".format(name, expected_start, start))
        failed = 1
    if end != expected_end:
        print("ERROR: {}: expected end={}, got end={}".format(name, expected_end, end))
        failed = 1
    if expected_average is not None and average != expected_average:
        print("ERROR: {}: expected average={}, got average={}".format(name, expected_average, average))
        failed = 1
    return failed


def test_find_charge_window(my_predbat):
    """
    Comprehensive tests for find_charge_window covering all code paths:

      Path A - mixed rate exceeds combine_rate_threshold → window closed early
      Path B - combine_export_slots=False hits export_slot_split → split
      Path C - combine_charge_slots=False hits charge_slot_split → split
      Path D - manual_all_times slot split at plan_interval_minutes
      Path E - alt_rates alternate_rate_boundary terminates export window;
               also 24-hour export cap
      Path J - pv_light_dark boundary splits a charge window (#4557)
      Path K - a confirmed Intelligent dispatch run splits the plan's charge windows after the scan (#6158)
      Path F - window start (rate_low_start set for first time)
      Path G - window continuation and correct average calculation
      Path H - rate outside threshold while window in progress → closes window
      Path I - gap in rates while window in progress → closes window (regression
               for previous break-too-early bug)
      Misc  - no qualifying rates, find_high=False, find_high=True, zero rate
               excluded for find_high, scan from non-zero minute, scan stops at
               forecast boundary
    """
    failed = 0
    low_rate = 5.0
    high_rate = 20.0
    thresh_lo = 10.0   # threshold for charge (find_high=False)
    thresh_hi = 15.0   # threshold for export (find_high=True)

    # Preserve ALL settings we may temporarily change, and set known baselines
    # so the test is independent of whatever previous tests may have modified.
    old_forecast_minutes = my_predbat.forecast_minutes
    old_minutes_now = my_predbat.minutes_now
    old_combine_charge = my_predbat.combine_charge_slots
    old_combine_export = my_predbat.combine_export_slots
    old_combine_thresh = my_predbat.combine_rate_threshold
    old_manual_charge_times = my_predbat.manual_charge_times
    old_manual_export_times = my_predbat.manual_export_times
    old_charge_slot_split = my_predbat.charge_slot_split
    old_export_slot_split = my_predbat.export_slot_split
    old_plan_interval = my_predbat.plan_interval_minutes

    # Fix known-good baseline values
    my_predbat.forecast_minutes = 24 * 60
    my_predbat.minutes_now = 12 * 60
    my_predbat.combine_charge_slots = True
    my_predbat.combine_export_slots = True

    scan_end = my_predbat.forecast_minutes + my_predbat.minutes_now + 12 * 60

    # -----------------------------------------------------------------------
    # Test: no rates → no window found
    # -----------------------------------------------------------------------
    print("Test find_charge_window: empty rates dict returns no window")
    s, e, avg = my_predbat.find_charge_window({}, 0, thresh_lo, find_high=False)
    if s != -1 or e != -1:
        print("ERROR: empty rates: expected (-1,-1), got ({},{})".format(s, e))
        failed = 1

    # -----------------------------------------------------------------------
    # Test: simple charge window (find_high=False) — Path F + G
    # Rates start at 0, low for 120 min, high after → window [0, 120]
    # -----------------------------------------------------------------------
    print("Test find_charge_window: simple charge window (find_high=False)")
    rates = {}
    for m in range(0, 120, 5):
        rates[m] = low_rate
    for m in range(120, scan_end, 5):
        rates[m] = high_rate

    s, e, avg = my_predbat.find_charge_window(rates, 0, thresh_lo, find_high=False)
    failed |= _assert_window("simple charge", s, e, avg, 0, 120, low_rate)

    # -----------------------------------------------------------------------
    # Test: simple export window (find_high=True) — Path F + G
    # Rates start at 0, high for 120 min, low after → window [0, 120]
    # -----------------------------------------------------------------------
    print("Test find_charge_window: simple export window (find_high=True)")
    rates2 = {}
    for m in range(0, 120, 5):
        rates2[m] = high_rate
    for m in range(120, scan_end, 5):
        rates2[m] = low_rate

    s, e, avg = my_predbat.find_charge_window(rates2, 0, thresh_hi, find_high=True)
    failed |= _assert_window("simple export", s, e, avg, 0, 120, high_rate)

    # -----------------------------------------------------------------------
    # Test: find_high=True with zero rate — zero should NOT qualify
    # -----------------------------------------------------------------------
    print("Test find_charge_window: find_high with zero rate excluded")
    rates_zero = {0: 0.0, 5: 0.0, 10: 0.0}
    s, e, _ = my_predbat.find_charge_window(rates_zero, 0, thresh_hi, find_high=True)
    if s != -1:
        print("ERROR: zero rate for find_high should not qualify, got start={}".format(s))
        failed = 1

    # -----------------------------------------------------------------------
    # Test: rate goes ABOVE threshold while window in progress — Path H
    # Low rates 0..59, high rate at 60.. → window closes at 60
    # -----------------------------------------------------------------------
    print("Test find_charge_window: rate above threshold closes window (Path H)")
    rates_h = {}
    for m in range(0, 60, 5):
        rates_h[m] = low_rate
    for m in range(60, scan_end, 5):
        rates_h[m] = high_rate

    s, e, avg = my_predbat.find_charge_window(rates_h, 0, thresh_lo, find_high=False)
    failed |= _assert_window("path H charge close", s, e, avg, 0, 60, low_rate)

    # -----------------------------------------------------------------------
    # Test: Path A — combine_rate_threshold: second rate too different
    # Low rate 5 for 0..55, then rate 8 at 60 (diff = 3 > threshold 1.0)
    # → window closes at 60 due to combine_rate_threshold
    # -----------------------------------------------------------------------
    print("Test find_charge_window: combine_rate_threshold closes mixed window (Path A)")
    my_predbat.combine_rate_threshold = 2.0   # allow up to 2p difference
    rates_a = {}
    for m in range(0, 60, 5):
        rates_a[m] = 5.0
    for m in range(60, scan_end, 5):
        rates_a[m] = 8.5  # diff = 3.5 > 2.0

    s, e, _ = my_predbat.find_charge_window(rates_a, 0, thresh_lo, find_high=False)
    failed |= _assert_window("path A combine_rate_threshold", s, e, _, 0, 60)
    my_predbat.combine_rate_threshold = old_combine_thresh

    # -----------------------------------------------------------------------
    # Test: Path C — combine_charge_slots=False splits charge at charge_slot_split
    # Low rates from 0 to 120, charge_slot_split=30 → window [0, 30]
    # -----------------------------------------------------------------------
    print("Test find_charge_window: combine_charge_slots=False splits slot (Path C)")
    my_predbat.combine_charge_slots = False
    my_predbat.charge_slot_split = 30
    rates_c = {m: low_rate for m in range(0, 120, 5)}

    s, e, _ = my_predbat.find_charge_window(rates_c, 0, thresh_lo, find_high=False)
    failed |= _assert_window("path C charge slot split", s, e, _, 0, 30)
    my_predbat.combine_charge_slots = True

    # -----------------------------------------------------------------------
    # Test: Path B — combine_export_slots=False splits export at export_slot_split
    # High rates from 0 to 120, export_slot_split=30 → window [0, 30]
    # -----------------------------------------------------------------------
    print("Test find_charge_window: combine_export_slots=False splits slot (Path B)")
    my_predbat.combine_export_slots = False
    my_predbat.export_slot_split = 30
    rates_b = {m: high_rate for m in range(0, 120, 5)}

    s, e, _ = my_predbat.find_charge_window(rates_b, 0, thresh_hi, find_high=True)
    failed |= _assert_window("path B export slot split", s, e, _, 0, 30)
    my_predbat.combine_export_slots = True

    # -----------------------------------------------------------------------
    # Test: Path D — manual_all_times slot split at plan_interval_minutes
    # rate_low_start=0 is in manual_all_times; low rates from 0 to 120;
    # plan_interval_minutes=30 → window closes at minute 30
    # -----------------------------------------------------------------------
    print("Test find_charge_window: manual_all_times split at plan_interval_minutes (Path D)")
    my_predbat.plan_interval_minutes = 30
    my_predbat.charge_slot_split = 30
    my_predbat.manual_charge_times = [0]   # start minute is a manual time
    rates_d = {m: low_rate for m in range(0, 120, 5)}

    s, e, _ = my_predbat.find_charge_window(rates_d, 0, thresh_lo, find_high=False)
    failed |= _assert_window("path D manual split", s, e, _, 0, 30)
    my_predbat.manual_charge_times = []

    # -----------------------------------------------------------------------
    # Test: Path D — a rate step inside a manual slot does not cut the slot short (#6399)
    # Manual charge at 16:30 and 17:00, combine_rate_threshold=0 (its default), threshold 8p.
    # The 16:30 slot steps rate at 16:40 (e.g. an Intelligent dispatch cancelled mid-slot):
    # the window must still run 16:30-17:00, priced at the slot's average rate.
    # -----------------------------------------------------------------------
    print("Test find_charge_window: rate step inside a manual slot keeps the whole slot (Path D, #6399)")
    my_predbat.plan_interval_minutes = 30
    my_predbat.combine_rate_threshold = 0.0
    my_predbat.manual_charge_times = [990, 1020]
    peak = 36.51
    split_cases = [
        ("uniform peak", peak, peak, peak),
        ("cheap then peak from 16:40", 8.0, peak, round((8.0 * 2 + peak * 4) / 6, 2)),
        ("peak then cheap from 16:40", peak, 8.0, round((peak * 2 + 8.0 * 4) / 6, 2)),
    ]
    for label, first_rate, second_rate, expected_average in split_cases:
        rates_m = {m: high_rate for m in range(0, 990, 5)}
        for m in range(990, 1000, 5):
            rates_m[m] = first_rate
        for m in range(1000, 1020, 5):
            rates_m[m] = second_rate
        for m in range(1020, scan_end, 5):
            rates_m[m] = peak

        s, e, avg = my_predbat.find_charge_window(rates_m, 990, 8.0, find_high=False)
        failed |= _assert_window("manual slot {} (16:30)".format(label), s, e, avg, 990, 1020, expected_average)
        s, e, avg = my_predbat.find_charge_window(rates_m, 1020, 8.0, find_high=False)
        failed |= _assert_window("manual slot {} (17:00)".format(label), s, e, avg, 1020, 1050, peak)

        # Once now is past the step the 16:30 slot must still be a live window, not dropped by rate_scan_window
        my_predbat.minutes_now = 1005
        found_m, _, _ = my_predbat.rate_scan_window(rates_m, 5, 8.0, find_high=False)
        my_predbat.minutes_now = 12 * 60
        found_spans = [(w["start"], w["end"]) for w in found_m]
        if found_spans[:2] != [(990, 1020), (1020, 1050)]:
            print("ERROR: manual slot {}: rate_scan_window expected [(990, 1020), (1020, 1050)] first, got {}".format(label, found_spans))
            failed = 1

    # Without a manual slot the same step still splits the window as before
    my_predbat.manual_charge_times = []
    rates_n = {m: high_rate for m in range(0, scan_end, 5)}
    for m in range(990, 1000, 5):
        rates_n[m] = 4.0
    for m in range(1000, 1020, 5):
        rates_n[m] = 6.0
    s, e, avg = my_predbat.find_charge_window(rates_n, 990, 8.0, find_high=False)
    failed |= _assert_window("rate step without a manual slot still splits", s, e, avg, 990, 1000, 4.0)

    # The same rule applies to the export scan (find_high=True): a manual export slot at 16:30 whose export
    # rate drops from 50p to 10p at 16:40 stays one 16:30-17:00 window at the slot average. Before #6399 it
    # ended at 16:40, and once now passed 16:40 rate_scan_window dropped it, ending the forced export early.
    print("Test find_charge_window: export rate step inside a manual export slot keeps the whole slot (Path D, #6399)")
    my_predbat.manual_export_times = [990]
    rates_x = {m: 1.0 for m in range(0, scan_end, 5)}
    for m in range(990, 1000, 5):
        rates_x[m] = 50.0
    for m in range(1000, 1020, 5):
        rates_x[m] = 10.0
    s, e, avg = my_predbat.find_charge_window(rates_x, 990, 30.0, find_high=True)
    failed |= _assert_window("manual export slot with a rate step", s, e, avg, 990, 1020, round((50.0 * 2 + 10.0 * 4) / 6, 2))
    my_predbat.minutes_now = 1005
    found_x, _, _ = my_predbat.rate_scan_window(rates_x, 5, 30.0, find_high=True)
    my_predbat.minutes_now = 12 * 60
    found_spans = [(w["start"], w["end"]) for w in found_x]
    if found_spans[:1] != [(990, 1020)]:
        print("ERROR: manual export slot with a rate step: rate_scan_window expected [(990, 1020)] first, got {}".format(found_spans))
        failed = 1

    # Without the manual export slot the export window still ends at the step
    my_predbat.manual_export_times = []
    s, e, avg = my_predbat.find_charge_window(rates_x, 990, 30.0, find_high=True)
    failed |= _assert_window("export rate step without a manual slot still splits", s, e, avg, 990, 1000, 50.0)
    my_predbat.manual_export_times = old_manual_export_times
    my_predbat.combine_rate_threshold = old_combine_thresh

    # -----------------------------------------------------------------------
    # Test: Path E — alternate_rate_boundary splits export window
    # find_high=True; alt_rates changes significantly between minutes 25→30;
    # high export rates throughout; plan_interval_minutes=30;
    # → export window should end at 30 (boundary reached after plan_interval)
    # -----------------------------------------------------------------------
    print("Test find_charge_window: alternate_rate_boundary splits export window (Path E)")
    my_predbat.plan_interval_minutes = 30
    my_predbat.export_slot_split = 30
    # alt_rates min=0, max=20 → alt_rate_threshold=2.0; jump of 10 qualifies
    alt_rates_e = {}
    for m in range(0, 30, 5):
        alt_rates_e[m] = 0.0      # low alt rate
    for m in range(30, scan_end, 5):
        alt_rates_e[m] = 20.0     # high alt rate (diff=20 >= threshold=2.0)

    rates_e = {m: high_rate for m in range(0, scan_end, 5)}  # all qualify

    # Window starts at 0; alternate_rate_boundary is set at minute 30;
    # at minute 30, (30 - 0) = 30 >= plan_interval_minutes=30 → break
    s, e, _ = my_predbat.find_charge_window(rates_e, 0, thresh_hi, find_high=True, alt_rates=alt_rates_e)
    failed |= _assert_window("path E alt rate boundary", s, e, _, 0, 30)

    # -----------------------------------------------------------------------
    # Test: Path J — pv_light_dark boundary splits a charge window at the light/dark
    # transition (regression test for #4557: a single long cheap-rate period
    # spanning sunrise was built as one charge window, which made low power
    # charging get abandoned for the whole thing - including the still-dark
    # hours - just because the tail overlapped PV later on).
    # find_high=False; pv_light_dark goes dark (0) -> light (1) at minute 30;
    # cheap import rate throughout; combine_charge_slots left True so only
    # the pv_light_dark boundary - not charge_slot_split - is under test.
    # -----------------------------------------------------------------------
    print("Test find_charge_window: pv_light_dark boundary splits charge window (Path J)")
    my_predbat.plan_interval_minutes = 30
    my_predbat.combine_charge_slots = True
    pv_light_dark_j = {}
    for m in range(0, 30, 5):
        pv_light_dark_j[m] = 0  # dark
    for m in range(30, scan_end, 5):
        pv_light_dark_j[m] = 1  # light

    rates_j = {m: low_rate for m in range(0, scan_end, 5)}  # cheap throughout

    s, e, _ = my_predbat.find_charge_window(rates_j, 0, thresh_lo, find_high=False, pv_light_dark=pv_light_dark_j)
    failed |= _assert_window("path J pv boundary (dark window)", s, e, _, 0, 30)

    # Scanning onward from the split should then pick up the light portion as its own window
    s2, e2, _ = my_predbat.find_charge_window(rates_j, 30, thresh_lo, find_high=False, pv_light_dark=pv_light_dark_j)
    if s2 != 30:
        print("ERROR: path J pv boundary (light window): expected start=30, got start={}".format(s2))
        failed = 1

    # No pv_light_dark supplied at all → behaves exactly as before, one uninterrupted window
    s3, e3, _ = my_predbat.find_charge_window(rates_j, 0, thresh_lo, find_high=False)
    if e3 != scan_end:
        print("ERROR: path J no pv_light_dark: expected window to run uninterrupted to {}, got end={}".format(scan_end, e3))
        failed = 1

    # Light -> dark is not dawn. calc_dawn latches each day light from dawn to midnight, then resets to
    # dark, so an overnight cheap window (e.g. 23:30-05:30) sees a light -> dark step at 00:00. Splitting
    # there cut the window in two in the dark, and an export slot covering the whole 23:30-00:00 piece
    # was then allowed into the cheap period despite combine_charge_slots. Only the dark -> light step
    # at dawn may split the window.
    print("Test find_charge_window: light -> dark at the midnight latch reset does not split (Path J)")
    pv_light_dark_mid = {}
    for m in range(0, 60, 5):
        pv_light_dark_mid[m] = 1  # previous day, latched light until midnight
    for m in range(60, 120, 5):
        pv_light_dark_mid[m] = 0  # after midnight, dark until dawn
    for m in range(120, scan_end, 5):
        pv_light_dark_mid[m] = 1  # dawn
    s4, e4, _ = my_predbat.find_charge_window(rates_j, 0, thresh_lo, find_high=False, pv_light_dark=pv_light_dark_mid)
    failed |= _assert_window("path J midnight reset (no split in the dark, split at dawn)", s4, e4, _, 0, 120)

    # -----------------------------------------------------------------------
    # Test: Path K - a car charging in its Intelligent dispatch (io_confirmed_credit) splits the plan's
    # charge windows at the end of the current half hour and at the end of the dispatch run (#6158), after
    # the scan: find_charge_window() itself, which also feeds the low rate sensors, the car plan and
    # yesterday's baseline, does not split. Dispatch 20:00-23:30 and the off-peak period after it both at
    # one cheap rate, so they scan as one window.
    # -----------------------------------------------------------------------
    print("Test split_confirmed_dispatch_windows: confirmed dispatch run splits at the half hour and the run end (Path K)")
    old_credit = my_predbat.io_confirmed_credit
    old_rate_import = my_predbat.rate_import
    my_predbat.minutes_now = 20 * 60 + 10
    run_end = 23 * 60 + 30
    rates_k = {m: low_rate for m in range(0, scan_end, 5)}
    my_predbat.rate_import = rates_k
    my_predbat.io_confirmed_credit = {m: 0.1 for m in range(my_predbat.minutes_now, run_end)}
    s, e, avg = my_predbat.find_charge_window(rates_k, 20 * 60, thresh_lo, find_high=False)
    failed |= _assert_window("path K scan is not split", s, e, avg, 20 * 60, scan_end, low_rate)
    split = my_predbat.split_confirmed_dispatch_windows([{"start": s, "end": e, "average": avg}])
    expected = [(20 * 60, 20 * 60 + 30), (20 * 60 + 30, run_end), (run_end, scan_end)]
    if [(w["start"], w["end"]) for w in split] != expected or any(w["average"] != low_rate for w in split):
        print("ERROR: path K split: expected {} at {}, got {}".format(expected, low_rate, split))
        failed = 1

    # Through find_low_rate_windows(): the plan's windows are split, the sensors' and car plan's are not
    saved_scan = {name: getattr(my_predbat, name, None) for name in ("low_rates", "low_rates_tariff", "rate_import_cost_threshold", "rate_import_pre_event_end")}
    my_predbat.rate_import_cost_threshold = thresh_lo
    my_predbat.rate_import_pre_event_end = None
    my_predbat.find_low_rate_windows()
    tariff_now = [(w["start"], w["end"]) for w in my_predbat.low_rates_tariff if w["end"] > my_predbat.minutes_now]
    plan_now = [(w["start"], w["end"]) for w in my_predbat.low_rates if w["end"] > my_predbat.minutes_now]
    if tariff_now != [(0, scan_end)]:
        print("ERROR: path K low_rates_tariff should keep one window to {}, got {}".format(scan_end, tariff_now))
        failed = 1
    if plan_now != [(0, 20 * 60 + 30), (20 * 60 + 30, run_end), (run_end, scan_end)]:
        print("ERROR: path K low_rates should be split at {} and {}, got {}".format(20 * 60 + 30, run_end, plan_now))
        failed = 1
    for name, value in saved_scan.items():
        setattr(my_predbat, name, value)

    # Each part is priced at its own rates
    rates_mixed = dict(rates_k)
    for m in range(run_end, scan_end, 5):
        rates_mixed[m] = low_rate + 1.0
    my_predbat.rate_import = rates_mixed
    split = my_predbat.split_confirmed_dispatch_windows([{"start": 20 * 60, "end": scan_end, "average": low_rate + 0.5}])
    if [w["average"] for w in split] != [low_rate, low_rate, low_rate + 1.0]:
        print("ERROR: path K split prices: expected each part at its own rate, got {}".format(split))
        failed = 1

    # A window clear of both splits is passed through as it is
    window = {"start": 2 * 24 * 60, "end": 2 * 24 * 60 + 60, "average": 3.21}
    split = my_predbat.split_confirmed_dispatch_windows([window])
    if split != [window]:
        print("ERROR: path K window without a split should be unchanged, got {}".format(split))
        failed = 1

    # No confirmed run: the windows come back unchanged
    my_predbat.io_confirmed_credit = {}
    windows = [{"start": 20 * 60, "end": scan_end, "average": low_rate}]
    if my_predbat.split_confirmed_dispatch_windows(windows) != windows:
        print("ERROR: path K no confirmed run: windows should be unchanged")
        failed = 1
    my_predbat.io_confirmed_credit = old_credit
    my_predbat.rate_import = old_rate_import
    my_predbat.minutes_now = 12 * 60

    # -----------------------------------------------------------------------
    # Test: 24-hour export cap (Path E first condition)
    # find_high=True with high rates spanning >24h; window must cap at 24*60
    # -----------------------------------------------------------------------
    print("Test find_charge_window: 24-hour export cap (Path E)")
    rates_24h = {m: high_rate for m in range(0, scan_end, 5)}
    s, e, _ = my_predbat.find_charge_window(rates_24h, 0, thresh_hi, find_high=True)
    if e - s != 24 * 60:
        print("ERROR: 24h cap: expected window length={}, got length={}".format(24 * 60, e - s))
        failed = 1

    # -----------------------------------------------------------------------
    # Test: correct average over varying rates (Path G)
    # Three rate bands: 4, 6, 8 each for 1 slot (5 min) → average = (4+6+8)/3 = 6
    # Raise combine_rate_threshold so all three rates are combined into one window.
    # -----------------------------------------------------------------------
    print("Test find_charge_window: correct average calculation (Path G)")
    my_predbat.combine_rate_threshold = 10.0   # allow wide mix for this test
    rates_avg = {0: 4.0, 5: 6.0, 10: 8.0}
    for m in range(15, scan_end, 5):
        rates_avg[m] = high_rate   # end the window

    s, e, avg = my_predbat.find_charge_window(rates_avg, 0, thresh_lo, find_high=False)
    expected_avg = round((4.0 + 6.0 + 8.0) / 3, 2)
    failed |= _assert_window("path G average", s, e, avg, 0, 15, expected_avg)
    my_predbat.combine_rate_threshold = old_combine_thresh

    # -----------------------------------------------------------------------
    # Test: scan from non-zero starting minute
    # Low rates start at minute 60 but scanning begins from minute 0 (gap
    # before window), versus starting scan at minute 60 directly
    # -----------------------------------------------------------------------
    print("Test find_charge_window: scan from non-zero start minute")
    rates_nz = {}
    for m in range(60, 180, 5):
        rates_nz[m] = low_rate
    for m in range(180, scan_end, 5):
        rates_nz[m] = high_rate

    s, e, _ = my_predbat.find_charge_window(rates_nz, 60, thresh_lo, find_high=False)
    failed |= _assert_window("non-zero scan start", s, e, _, 60, 180)

    # -----------------------------------------------------------------------
    # Test (regression — gap handling): gap BEFORE the qualifying window
    # Rates absent for 0..55, low 60..175, high 180+
    # Scan must continue past missing entries and find window at 60
    # -----------------------------------------------------------------------
    print("Test find_charge_window: gap before qualifying window (regression)")
    rates_gap_before = {}
    for m in range(60, 180, 5):
        rates_gap_before[m] = low_rate
    for m in range(180, scan_end, 5):
        rates_gap_before[m] = high_rate

    s, e, avg = my_predbat.find_charge_window(rates_gap_before, 0, thresh_lo, find_high=False)
    failed |= _assert_window("gap before window", s, e, avg, 60, 180, low_rate)

    # -----------------------------------------------------------------------
    # Test (regression — gap handling): gap WITHIN an active window (Path I)
    # Low 0..115, gap 120..175, high 180+
    # Open window must close at first missing entry = 120
    # -----------------------------------------------------------------------
    print("Test find_charge_window: gap within active window closes it (Path I)")
    rates_gap_within = {}
    for m in range(0, 120, 5):
        rates_gap_within[m] = low_rate
    for m in range(180, scan_end, 5):
        rates_gap_within[m] = high_rate  # gap 120..175

    s, e, _ = my_predbat.find_charge_window(rates_gap_within, 0, thresh_lo, find_high=False)
    failed |= _assert_window("gap within window", s, e, _, 0, 120)

    # -----------------------------------------------------------------------
    # Test (regression): rate_scan_window finds window when initial gap precedes it
    # -----------------------------------------------------------------------
    print("Test find_charge_window: rate_scan_window finds window past initial gap")
    gap_start = my_predbat.minutes_now + 60
    window_start = gap_start + 60
    window_end = window_start + 120

    rates_rsw = {}
    for m in range(window_start, window_end, 5):
        rates_rsw[m] = low_rate
    for m in range(window_end, scan_end, 5):
        rates_rsw[m] = high_rate

    found_rates, _, _ = my_predbat.rate_scan_window(rates_rsw, 5, thresh_lo, find_high=False)
    if not found_rates:
        print("ERROR: rate_scan_window found no windows when gap precedes qualifying rates")
        failed = 1
    elif found_rates[0]["start"] != window_start:
        print("ERROR: rate_scan_window expected first window start={}, got {}".format(window_start, found_rates[0]["start"]))
        failed = 1

    # Restore all settings
    my_predbat.forecast_minutes = old_forecast_minutes
    my_predbat.minutes_now = old_minutes_now
    my_predbat.combine_charge_slots = old_combine_charge
    my_predbat.combine_export_slots = old_combine_export
    my_predbat.combine_rate_threshold = old_combine_thresh
    my_predbat.manual_charge_times = old_manual_charge_times
    my_predbat.charge_slot_split = old_charge_slot_split
    my_predbat.export_slot_split = old_export_slot_split
    my_predbat.plan_interval_minutes = old_plan_interval

    failed |= test_calc_dawn(my_predbat)
    failed |= test_calc_pv_light_dark(my_predbat)
    failed |= test_fetch_pv_forecast_and_dawn(my_predbat)
    return failed


def test_calc_dawn(my_predbat):
    """
    Tests for calc_dawn (#4557, absolute threshold #4699 follow-up): classifies pv_forecast_minute into
    light/dark buckets of plan_interval_minutes, used to split a charge window at the light/dark
    boundary. Dawn is the first bucket whose average power crosses the user-configured
    low_power_pv_threshold_w - an absolute Watts figure, not a fraction of this forecast's own peak (a
    fraction-of-peak threshold would call a trickle of PV "light" on a heavily overcast day, since that
    day's own peak is low too - see calc_dawn's docstring).

      - no PV forecast at all -> empty dict
      - no PV output at all (every value zero) -> all dark
      - noise straddling the threshold within a single bucket does not flip that bucket's
        classification (regression: a raw per-minute threshold would chop the window into several
        small pieces on a noisy forecast)
      - a clean dawn confirms immediately on the first bucket that crosses the threshold
      - once confirmed, a later cloud dip (dark again) does not revert the latch - a dawn detector,
        not a rise/fall tracker
      - the latch resets at each calendar day boundary so the next day's dawn is found independently
      - the same absolute PV value classifies the same regardless of what else (a much higher peak
        elsewhere) is in the forecast - the whole point of an absolute threshold
    """
    failed = 0
    old_pv_forecast_minute = my_predbat.pv_forecast_minute
    old_plan_interval = my_predbat.plan_interval_minutes
    old_low_power = my_predbat.set_charge_low_power
    old_threshold_w = my_predbat.low_power_pv_threshold_w
    my_predbat.plan_interval_minutes = 30
    my_predbat.set_charge_low_power = True
    my_predbat.low_power_pv_threshold_w = 150

    def set_buckets(bucket_values):
        """Fill pv_forecast_minute with one value per plan_interval_minutes bucket, from minute 0."""
        interval = my_predbat.plan_interval_minutes
        my_predbat.pv_forecast_minute = {}
        for bucket_index, value in enumerate(bucket_values):
            for m in range(bucket_index * interval, bucket_index * interval + interval, 5):
                my_predbat.pv_forecast_minute[m] = value

    threshold = my_predbat.low_power_pv_threshold_w / 60000  # kWh/min equivalent of low_power_pv_threshold_w
    peak = threshold * 20  # an arbitrary "midday" peak, well above the threshold
    light = threshold * 1.5  # above the threshold
    dark = threshold * 0.5  # below it
    dawn_bucket_index = 2  # bucket where dawn happens in most scenarios below; peak sits after it

    print("Test calc_dawn: no PV forecast")
    my_predbat.pv_forecast_minute = {}
    result = my_predbat.calc_dawn()
    if result != {}:
        print("ERROR: calc_dawn: expected empty dict for no PV forecast, got {}".format(result))
        failed = 1

    print("Test calc_dawn: no PV output at all classifies everything dark, no divide-by-zero")
    set_buckets([0.0, 0.0, 0.0])
    result = my_predbat.calc_dawn()
    if any(v != 0 for v in result.values()):
        print("ERROR: calc_dawn: an all-zero forecast should classify everything dark, got {}".format(result))
        failed = 1

    print("Test calc_dawn: noise straddling the threshold within one bucket stays stable")
    my_predbat.pv_forecast_minute = {}
    # Average across the bucket is just below threshold, but individual minutes swing both sides of
    # it - a raw per-minute comparison would flip-flop within this single bucket. A late peak bucket
    # establishes what "threshold" means without affecting the noisy bucket's own average.
    noisy_values = [dark * 1.3, dark * 0.6, dark * 1.2, dark * 0.5, dark * 0.9, dark * 0.7]
    for i, m in enumerate(range(0, 30, 5)):
        my_predbat.pv_forecast_minute[m] = noisy_values[i]
    my_predbat.pv_forecast_minute[30] = peak
    result = my_predbat.calc_dawn()
    classifications = {result[m] for m in range(0, 30, 5)}
    if len(classifications) != 1:
        print("ERROR: calc_dawn: noisy bucket should have a single stable classification, got {}".format({m: result[m] for m in range(0, 30, 5)}))
        failed = 1

    print("Test calc_dawn: clean dawn confirms immediately on the first crossed bucket")
    set_buckets([dark, dark, light, peak])
    result = my_predbat.calc_dawn()
    if result.get(0) != 0 or result.get(30) != 0:
        print("ERROR: calc_dawn: dark buckets before dawn should classify 0, got {}".format({m: result.get(m) for m in (0, 30)}))
        failed = 1
    if result.get(dawn_bucket_index * 30) != 1:
        print("ERROR: calc_dawn: first crossed bucket should confirm dawn immediately, got {}".format(result.get(dawn_bucket_index * 30)))
        failed = 1

    print("Test calc_dawn: a later cloud dip after confirmed dawn stays latched light")
    set_buckets([dark, dark, light, dark, light, peak])
    result = my_predbat.calc_dawn()
    if result.get(60) != 1:
        print("ERROR: calc_dawn: dawn should be confirmed at minute 60, got {}".format(result.get(60)))
        failed = 1
    if result.get(90) != 1:
        print("ERROR: calc_dawn: bucket after a cloud dip should stay latched at 1, got {}".format(result.get(90)))
        failed = 1
    if result.get(120) != 1:
        print("ERROR: calc_dawn: bucket after the dip should classify 1, got {}".format(result.get(120)))
        failed = 1

    print("Test calc_dawn: latch resets at the next calendar day boundary")
    my_predbat.pv_forecast_minute = {}
    day_minutes = 24 * 60
    # Day 1: dawn at minute 60, light for the rest of the day.
    for m in range(0, day_minutes, 5):
        my_predbat.pv_forecast_minute[m] = light if m >= 60 else dark
    my_predbat.pv_forecast_minute[day_minutes - 30] = peak
    # Day 2: dark again until its own dawn at minute 90 into the day.
    for m in range(day_minutes, day_minutes + 150, 5):
        my_predbat.pv_forecast_minute[m] = light if (m - day_minutes) >= 90 else dark
    result = my_predbat.calc_dawn()
    if result.get(day_minutes - 5) != 1:
        print("ERROR: calc_dawn: end of day 1 should still be latched light, got {}".format(result.get(day_minutes - 5)))
        failed = 1
    if result.get(day_minutes) != 0:
        print("ERROR: calc_dawn: start of day 2 should reset to dark, got {}".format(result.get(day_minutes)))
        failed = 1
    if result.get(day_minutes + 60) != 0:
        print("ERROR: calc_dawn: day 2 should stay dark before its own dawn, got {}".format(result.get(day_minutes + 60)))
        failed = 1
    if result.get(day_minutes + 90) != 1:
        print("ERROR: calc_dawn: day 2 should reach its own dawn at minute 90, got {}".format(result.get(day_minutes + 90)))
        failed = 1

    print("Test calc_dawn: threshold is absolute, independent of the forecast's own peak elsewhere (#4699 follow-up)")
    fixed_pv_value = dark
    # A heavily overcast day's own peak is low too, but the same absolute fixed_pv_value must still
    # classify dark against it, exactly as it does against a much higher clear-sky peak.
    set_buckets([fixed_pv_value, threshold * 1.1])
    result = my_predbat.calc_dawn()
    if result.get(0) != 0:
        print("ERROR: calc_dawn: {}kWh/min should be dark against a low (overcast-day) peak, got {}".format(fixed_pv_value, result.get(0)))
        failed = 1
    set_buckets([fixed_pv_value, 10.0])
    result = my_predbat.calc_dawn()
    if result.get(0) != 0:
        print("ERROR: calc_dawn: {}kWh/min should be dark against a high (clear-sky) peak, got {}".format(fixed_pv_value, result.get(0)))
        failed = 1

    my_predbat.pv_forecast_minute = old_pv_forecast_minute
    my_predbat.plan_interval_minutes = old_plan_interval
    my_predbat.set_charge_low_power = old_low_power
    my_predbat.low_power_pv_threshold_w = old_threshold_w
    return failed


def test_calc_pv_light_dark(my_predbat):
    """
    Tests for calc_pv_light_dark: always returns calc_dawn's result.

    calc_dawn is computed regardless of combine_charge_slots or set_charge_low_power -
    binary_sensor.predbat_dawn (published from this same result) is a useful standalone light/dark
    signal even when neither feature is enabled, and used to read permanently "off" whenever
    combine_charge_slots was off (the default), which is not what the sensor is meant to mean. The
    combine_charge_slots gate on window-splitting itself lives in find_charge_window instead, where it
    is moot anyway (a break every charge_slot_split minutes already happens there regardless).
    """
    failed = 0
    old_pv_forecast_minute = my_predbat.pv_forecast_minute
    old_plan_interval = my_predbat.plan_interval_minutes
    old_combine_charge = my_predbat.combine_charge_slots
    old_low_power = my_predbat.set_charge_low_power

    my_predbat.plan_interval_minutes = 30
    my_predbat.pv_forecast_minute = {}
    for m in range(0, 30, 5):
        my_predbat.pv_forecast_minute[m] = 0.0  # dark
    for m in range(30, 60, 5):
        my_predbat.pv_forecast_minute[m] = 1.0  # light, crosses the threshold

    for combine_charge, low_power in ((True, False), (True, True), (False, True), (False, False)):
        print("Test calc_pv_light_dark: combine_charge_slots={}, set_charge_low_power={} -> dawn split always runs".format(combine_charge, low_power))
        my_predbat.combine_charge_slots = combine_charge
        my_predbat.set_charge_low_power = low_power
        result = my_predbat.calc_pv_light_dark()
        if result != my_predbat.calc_dawn():
            print("ERROR: calc_pv_light_dark: expected calc_dawn's result, got {}".format(result))
            failed = 1
        if result.get(0) != 0 or result.get(30) != 1:
            print("ERROR: calc_pv_light_dark: expected a dark->light split at minute 30, got {}".format({m: result.get(m) for m in (0, 30)}))
            failed = 1

    my_predbat.pv_forecast_minute = old_pv_forecast_minute
    my_predbat.plan_interval_minutes = old_plan_interval
    my_predbat.combine_charge_slots = old_combine_charge
    my_predbat.set_charge_low_power = old_low_power
    return failed


def test_fetch_pv_forecast_and_dawn(my_predbat):
    """
    Regression test for #4699: calc_pv_light_dark() must see the freshly-fetched PV forecast, not
    whatever pv_forecast_minute held before it (an empty dict when #4699 was fixed; last cycle's
    forecast since #4317 stopped fetch_sensor_data() resetting it). The original bug was an ordering mistake between two separate lines in fetch_sensor_data() - the
    forecast was fetched further down, after the dawn split had already run against the stale
    reset. fetch_pv_forecast_and_dawn() now does both as one call, so this test exercises that real
    method (mocking only fetch_pv_forecast, its one external dependency) rather than reimplementing
    the sequence by hand, which would not have caught the original ordering bug.
    """
    failed = 0
    old_pv_forecast_minute = my_predbat.pv_forecast_minute
    old_pv_forecast_minute10 = my_predbat.pv_forecast_minute10
    old_pv_forecast_minute90 = my_predbat.pv_forecast_minute90
    old_plan_interval = my_predbat.plan_interval_minutes
    old_combine_charge = my_predbat.combine_charge_slots
    old_minutes_now = my_predbat.minutes_now
    old_fetch_pv_forecast = my_predbat.fetch_pv_forecast

    my_predbat.plan_interval_minutes = 30
    my_predbat.combine_charge_slots = True
    my_predbat.minutes_now = 30
    # Last cycle's forecast, all dark, so a split computed from it instead of the fetch shows up
    my_predbat.pv_forecast_minute = {m: 0.0 for m in range(0, 60, 5)}

    fetched_forecast = {}
    for m in range(0, 30, 5):
        fetched_forecast[m] = 0.0  # dark
    for m in range(30, 60, 5):
        fetched_forecast[m] = 1.0  # light, well past the low_power_pv_threshold_w threshold

    def mock_fetch_pv_forecast():
        return dict(fetched_forecast), {"mock10": True}, {"mock90": True}

    my_predbat.fetch_pv_forecast = mock_fetch_pv_forecast

    print("Test fetch_pv_forecast_and_dawn: forecast is fetched before the dawn split reads it")
    result = my_predbat.fetch_pv_forecast_and_dawn()

    if my_predbat.pv_forecast_minute != fetched_forecast:
        print("ERROR: fetch_pv_forecast_and_dawn: pv_forecast_minute was not populated from fetch_pv_forecast()")
        failed = 1
    if my_predbat.pv_forecast_minute10 != {"mock10": True} or my_predbat.pv_forecast_minute90 != {"mock90": True}:
        print("ERROR: fetch_pv_forecast_and_dawn: pv_forecast_minute10/90 were not populated from fetch_pv_forecast()")
        failed = 1
    if result.get(0) != 0 or result.get(30) != 1:
        print("ERROR: fetch_pv_forecast_and_dawn: expected a dark->light split at minute 30 (the #4699 regression - an empty forecast at this point would give {{}}), got {}".format(result))
        failed = 1
    if my_predbat.pv_light_dark != result:
        print("ERROR: fetch_pv_forecast_and_dawn: self.pv_light_dark was not set to the returned result")
        failed = 1

    dawn_state = my_predbat.get_state_wrapper("binary_sensor." + my_predbat.prefix + "_dawn")
    if dawn_state != "on":
        print("ERROR: fetch_pv_forecast_and_dawn: expected the dawn binary_sensor to be published 'on' at minute 30 (past dawn), got {}".format(dawn_state))
        failed = 1

    print("Test fetch_pv_forecast_and_dawn: dawn sensor still published when minutes_now is before dawn")
    my_predbat.minutes_now = 0
    my_predbat.pv_forecast_minute = {}
    my_predbat.fetch_pv_forecast_and_dawn()
    dawn_state = my_predbat.get_state_wrapper("binary_sensor." + my_predbat.prefix + "_dawn")
    if dawn_state != "off":
        print("ERROR: fetch_pv_forecast_and_dawn: expected the dawn binary_sensor to be published 'off' before dawn, got {}".format(dawn_state))
        failed = 1

    my_predbat.pv_forecast_minute = old_pv_forecast_minute
    my_predbat.pv_forecast_minute10 = old_pv_forecast_minute10
    my_predbat.pv_forecast_minute90 = old_pv_forecast_minute90
    my_predbat.plan_interval_minutes = old_plan_interval
    my_predbat.combine_charge_slots = old_combine_charge
    my_predbat.minutes_now = old_minutes_now
    my_predbat.fetch_pv_forecast = old_fetch_pv_forecast
    return failed
