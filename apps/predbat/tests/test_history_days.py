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
Unit tests for the History view replay (Output.replay_history_day) and the 7-day History.

The History view is a replay of what was recorded (SoC, cost, status), rendered through the
plan table, not a simulation. calculate_yesterday() builds yesterday + today from it, and the
older days in the picker are built from the same replay, one day at a time.
"""

from datetime import datetime, timedelta, timezone

from output import Output
from tests.test_calculate_yesterday import _setup_base, _apply_mocks, _restore_methods, _make_constant_history


def _test_replay_called_by_calculate_yesterday(my_predbat, failed):
    """calculate_yesterday() builds the History view through replay_history_day() and publishes what it returns."""
    print("history_days: replay_history_day builds the yesterday + today History view")
    now_utc = _setup_base(my_predbat, minutes_now=360)
    captured_load, original_run_pred = _apply_mocks(my_predbat, now_utc)
    published_rows = [{"time": "Thu 00:00", "slot_minute": 0, "cost_change": 0.12}]
    my_predbat.publish_html_plan = lambda *a, **kw: ("<table></table>", {"rows": list(published_rows)})

    calls = []
    if not hasattr(Output, "replay_history_day"):
        print("ERROR: Output.replay_history_day does not exist")
        _restore_methods(my_predbat, original_run_pred)
        my_predbat.savings_last_updated = None
        return True

    def _spy(*args, **kwargs):
        """Record the call and pass it through to the real replay."""
        result = Output.replay_history_day(my_predbat, *args, **kwargs)
        calls.append((args, kwargs, result))
        return result

    my_predbat.replay_history_day = _spy
    try:
        my_predbat.calculate_yesterday()
    finally:
        del my_predbat.replay_history_day
        _restore_methods(my_predbat, original_run_pred)
        my_predbat.savings_last_updated = None

    if len(calls) != 1:
        print("ERROR: expected replay_history_day to be called once, got {}".format(len(calls)))
        return True
    args, kwargs, result = calls[0]
    view_minutes = kwargs.get("view_minutes", args[0] if args else None)
    status_offset = kwargs.get("status_offset", args[1] if len(args) > 1 else None)
    if view_minutes != 24 * 60 + 360 or status_offset != 24 * 60 + 360:
        print("ERROR: yesterday replay should cover 24h + minutes_now with the matching status offset, got view_minutes {} status_offset {}".format(view_minutes, status_offset))
        failed = True
    plan_html, plan_json = result
    published = my_predbat.get_state_wrapper(my_predbat.prefix + ".cost_yesterday", attribute="json")
    if not isinstance(published, dict) or published.get("rows") != published_rows or published is not plan_json:
        print("ERROR: cost_yesterday json should be the plan JSON replay_history_day returned, got {}".format(published))
        failed = True
    if plan_json.get("refresh_minutes") != my_predbat.history_refresh_minutes():
        print("ERROR: replay JSON should carry refresh_minutes {}, got {}".format(my_predbat.history_refresh_minutes(), plan_json.get("refresh_minutes")))
        failed = True
    return failed


def _history_mock(my_predbat, now_utc, missing=(), days=9, rate=25.0):
    """get_history_wrapper replacement: constant histories for every entity the History view reads."""
    prefix = my_predbat.prefix
    values = {".cost_today": 100.0, ".cost_today_import": 80.0, ".soc_kw_h0": 5.0, ".rates": rate, ".rates_export": 5.0}

    def _get_history_wrapper(entity_id, days=30, required=True, tracked=True):
        """Return a constant history, or None for the entities listed as missing."""
        for suffix, value in values.items():
            if entity_id == prefix + suffix:
                return None if suffix in missing else _make_constant_history(value, now_utc, days=days)
        return None

    return _get_history_wrapper


def _spy_replay(my_predbat, calls):
    """Replace replay_history_day with a recorder that captures the rates it was run with."""

    def _replay(*args, **kwargs):
        """Record the call, the faked import rate at minute 0 and the midnight it ran at."""
        calls.append({"kwargs": kwargs, "rate0": my_predbat.rate_import.get(0), "midnight": my_predbat.midnight_utc})
        return "", {"rows": [{"slot_minute": 600, "cost_change": 0.0}]}

    my_predbat.replay_history_day = _replay


def _prepare_history_days(my_predbat, max_days_previous=8, missing=()):
    """Base state + mocks for calculate_history_days; returns (now_utc, calls, original_run_pred)."""
    now_utc = _setup_base(my_predbat, minutes_now=360)
    captured_load, original_run_pred = _apply_mocks(my_predbat, now_utc)
    my_predbat.get_history_wrapper = _history_mock(my_predbat, now_utc, missing=missing)
    my_predbat.max_days_previous = max_days_previous
    my_predbat.history_days_built_for = None
    my_predbat.history_days_billing_mark = None
    my_predbat.history_days_retry_at = None
    calls = []
    _spy_replay(my_predbat, calls)
    return now_utc, calls, original_run_pred


def _cleanup_history_days(my_predbat, original_run_pred):
    """Undo _prepare_history_days."""
    for name in ("replay_history_day",):
        if name in my_predbat.__dict__:
            del my_predbat.__dict__[name]
    _restore_methods(my_predbat, original_run_pred)
    my_predbat.savings_last_updated = None


def _test_history_days_built_once_per_day(my_predbat, failed):
    """The six older days are built once per local date, not on every run."""
    print("history_days: older days built once per day")
    now_utc, calls, original_run_pred = _prepare_history_days(my_predbat)
    try:
        my_predbat.calculate_history_days()
        first = len(calls)
        my_predbat.calculate_history_days()
        second = len(calls) - first
        my_predbat.now_utc = now_utc + timedelta(days=1)
        my_predbat.midnight_utc = my_predbat.midnight_utc + timedelta(days=1)
        my_predbat.calculate_history_days()
        third = len(calls) - first - second
    finally:
        _cleanup_history_days(my_predbat, original_run_pred)
    if first != 6 or second != 0 or third != 6:
        print("ERROR: expected 6 replays, then none on the same day, then 6 the next day; got {}, {}, {}".format(first, second, third))
        failed = True
    return failed


def _test_history_days_rebuild_on_new_billing(my_predbat, failed):
    """New billing arriving the same day rebuilds the older days so it shows straight away."""
    print("history_days: rebuilt when billing moves on")
    now_utc, calls, original_run_pred = _prepare_history_days(my_predbat)
    try:
        my_predbat.dashboard_item(
            "sensor." + my_predbat.prefix + "_billing",
            state=1.0,
            attributes={"complete_until": "2024-10-02T00:00:00Z", "slots": {"import": {"2024-10-01T10:00:00Z": {"kwh": 1.0, "cost": 1.0, "standing": 0.0, "buckets": {}}}}, "legs": {"import": True, "export": None}, "supplier": "octopus"},
        )
        my_predbat.calculate_history_days()
        first = len(calls)
        my_predbat.dashboard_item(
            "sensor." + my_predbat.prefix + "_billing",
            state=1.0,
            attributes={
                "complete_until": "2024-10-03T00:00:00Z",
                "slots": {"import": {"2024-10-01T10:00:00Z": {"kwh": 1.0, "cost": 1.0, "standing": 0.0, "buckets": {}}, "2024-10-01T10:30:00Z": {"kwh": 1.0, "cost": 1.0, "standing": 0.0, "buckets": {}}}},
                "legs": {"import": True, "export": None},
                "supplier": "octopus",
            },
        )
        my_predbat.calculate_history_days()
        second = len(calls) - first
    finally:
        _cleanup_history_days(my_predbat, original_run_pred)
        my_predbat.dashboard_item("sensor." + my_predbat.prefix + "_billing", state=None, attributes={})
    if first != 6 or second != 6:
        print("ERROR: new billing should rebuild the older days, got {} then {}".format(first, second))
        failed = True
    return failed


def _test_history_days_limited_by_history(my_predbat, failed):
    """Only days the loaded history reaches are built and published."""
    print("history_days: limited by max_days_previous")
    now_utc, calls, original_run_pred = _prepare_history_days(my_predbat, max_days_previous=4)
    try:
        my_predbat.calculate_history_days()
        days = my_predbat.get_state_wrapper(my_predbat.prefix + ".plan_history", attribute="days") or {}
    finally:
        _cleanup_history_days(my_predbat, original_run_pred)
    if sorted(days) != ["2024-10-01", "2024-10-02"] or len(calls) != 2:
        print("ERROR: with max_days_previous 4 only 2 and 3 days back should be published, got {} ({} replays)".format(sorted(days), len(calls)))
        failed = True
    return failed


def _test_history_days_rates_from_history(my_predbat, failed):
    """Older days take their rates from the recorded predbat.rates history, and are left out without it."""
    print("history_days: rates from predbat.rates history")
    now_utc, calls, original_run_pred = _prepare_history_days(my_predbat)
    try:
        my_predbat.calculate_history_days()
    finally:
        _cleanup_history_days(my_predbat, original_run_pred)
    if not calls or any(call["rate0"] != 25.0 for call in calls):
        print("ERROR: each older day should be replayed with the recorded 25p rate, got {}".format([call["rate0"] for call in calls]))
        failed = True
    expected_midnight = my_predbat.local_tz.localize(datetime(2024, 10, 2)).astimezone(timezone.utc)
    if calls and calls[0]["midnight"] != expected_midnight:
        print("ERROR: the first older day should replay at local midnight on 2 Oct ({}), got {}".format(expected_midnight, calls[0]["midnight"]))
        failed = True
    now_utc, calls, original_run_pred = _prepare_history_days(my_predbat, missing=(".rates",))
    try:
        my_predbat.calculate_history_days()
        days = my_predbat.get_state_wrapper(my_predbat.prefix + ".plan_history", attribute="days") or {}
    finally:
        _cleanup_history_days(my_predbat, original_run_pred)
    if calls or days:
        print("ERROR: without predbat.rates history no older day should be built, got {} replays, days {}".format(len(calls), sorted(days)))
        failed = True
    return failed


def _yesterday_billing(my_predbat, legs):
    """Publish a sensor.predbat_billing covering yesterday 10:00-10:30 UTC (the _setup_base day)."""
    slot = {"kwh": 1.0, "cost": 10.0, "standing": 1.0, "buckets": {"Home Low Rate": {"kwh": 1.0, "cost": 10.0}}}
    my_predbat.dashboard_item("sensor." + my_predbat.prefix + "_billing", state=10.0, attributes={"complete_until": "2024-10-03T10:30:00Z", "slots": {"import": {"2024-10-03T10:00:00Z": slot}}, "legs": legs, "supplier": "octopus"})


def _run_yesterday_with_rows(my_predbat, missing=(), events=None):
    """Run calculate_yesterday with a renderer that returns one row at 10:00 and return the published json; events adds recorded event entity histories."""
    now_utc = _setup_base(my_predbat, minutes_now=360)
    captured_load, original_run_pred = _apply_mocks(my_predbat, now_utc)
    my_predbat.get_history_wrapper = _with_event_histories(_history_mock(my_predbat, now_utc, missing=missing), events or {})
    my_predbat.plan_interval_minutes = 30
    my_predbat.publish_html_plan = lambda *a, **kw: ("", {"rows": [{"slot_minute": 600, "cost_change": 0.0}]})
    my_predbat.rate_import_replicated = {600 - 24 * 60: "saving"}
    try:
        my_predbat.calculate_yesterday()
        return my_predbat.get_state_wrapper(my_predbat.prefix + ".cost_yesterday", attribute="json") or {}
    finally:
        _restore_methods(my_predbat, original_run_pred)
        my_predbat.savings_last_updated = None
        my_predbat.rate_import_replicated = {}


def _test_yesterday_json_has_billing(my_predbat, failed):
    """Yesterday's History view carries the billing, with known events labelled."""
    print("history_days: yesterday json has billing")
    _yesterday_billing(my_predbat, {"import": True, "export": None})
    try:
        plan = _run_yesterday_with_rows(my_predbat)
    finally:
        my_predbat.dashboard_item("sensor." + my_predbat.prefix + "_billing", state=None, attributes={})
    row = (plan.get("rows") or [{}])[0]
    if "billing_summary" not in plan or row.get("billed") != 0.1 or row.get("billing_event") != "Saving event":
        print("ERROR: yesterday's 10:00 row should be billed 0.1 and labelled Saving event, got {} / {}".format(row, plan.get("billing_summary")))
        failed = True
    return failed


def _test_import_only_when_export_leg_missing(my_predbat, failed):
    """With an export meter whose billing can't be read, no net comparison is made: the row shows its import flagged as waiting for export, with no Diff or summary."""
    print("history_days: import-only when the export leg failed")
    _yesterday_billing(my_predbat, {"import": True, "export": False})
    try:
        plan = _run_yesterday_with_rows(my_predbat)
        plan_without = _run_yesterday_with_rows(my_predbat, missing=(".cost_today_import",))
    finally:
        my_predbat.dashboard_item("sensor." + my_predbat.prefix + "_billing", state=None, attributes={})
    row = (plan.get("rows") or [{}])[0]
    if "billing_summary" in plan or row.get("billed") != 0.1 or row.get("billing_diff") is not None or row.get("billing_pending_export") is not True:
        print("ERROR: with an export meter whose billing failed to read, the row should show its import flagged as waiting for export, with no Diff or summary, got {} / {}".format(row, plan.get("billing_summary")))
        failed = True
    if "billing_summary" in plan_without:
        print("ERROR: import-only with no cost_today_import history should show no billing, got {}".format(plan_without.get("billing_summary")))
        failed = True
    return failed


def _test_yesterday_rebuilds_on_new_billing(my_predbat, failed):
    """Within one slot the yesterday + today view is built once, unless new billing arrives, which rebuilds it straight away."""
    print("history_days: yesterday view rebuilds when new billing arrives")
    now_utc = _setup_base(my_predbat, minutes_now=360)
    captured_load, original_run_pred = _apply_mocks(my_predbat, now_utc)
    my_predbat.get_history_wrapper = _history_mock(my_predbat, now_utc)
    my_predbat.plan_interval_minutes = 30
    my_predbat.publish_html_plan = lambda *a, **kw: ("", {"rows": [{"slot_minute": 600, "cost_change": 0.0}]})
    my_predbat.yesterday_billing_mark = None
    builds = []
    my_predbat.replay_history_day = lambda *a, **kw: builds.append(1) or ("", {"rows": [{"slot_minute": 600, "cost_change": 0.0}]})
    try:
        my_predbat.calculate_yesterday()
        my_predbat.calculate_yesterday()
        if len(builds) != 1:
            print("ERROR: a second run in the same slot with no new billing should not rebuild, built {} times".format(len(builds)))
            failed = True
        _yesterday_billing(my_predbat, {"import": True, "export": None})
        my_predbat.calculate_yesterday()
        if len(builds) != 2:
            print("ERROR: billing arriving should rebuild the yesterday view within the slot, built {} times".format(len(builds)))
            failed = True
        my_predbat.calculate_yesterday()
        if len(builds) != 2:
            print("ERROR: the same billing again should not rebuild, built {} times".format(len(builds)))
            failed = True
    finally:
        del my_predbat.replay_history_day
        my_predbat.dashboard_item("sensor." + my_predbat.prefix + "_billing", state=None, attributes={})
        _restore_methods(my_predbat, original_run_pred)
        my_predbat.savings_last_updated = None
        my_predbat.yesterday_billing_mark = None
    return failed


def _test_history_days_real_replay(my_predbat, failed):
    """With the real replay and renderer, each older day is a full table of slot rows, with billing attached."""
    print("history_days: real replay of the older days")
    from tests.test_calculate_yesterday import _make_mock_step_data

    now_utc = _setup_base(my_predbat, minutes_now=360)
    my_predbat.step_data_history = _make_mock_step_data(my_predbat.pv_today)
    my_predbat.get_history_wrapper = _history_mock(my_predbat, now_utc)
    my_predbat.max_days_previous = 8
    my_predbat.plan_interval_minutes = 30
    my_predbat.history_days_built_for = None
    my_predbat.history_days_billing_mark = None
    rate_import_before = my_predbat.rate_import
    midnight_before = my_predbat.midnight_utc
    day_start = my_predbat.local_tz.localize(datetime(2024, 10, 2)).astimezone(timezone.utc)
    slot = {"kwh": 0.4, "cost": 10.0, "standing": 1.0, "buckets": {"Home Low Rate": {"kwh": 0.4, "cost": 10.0}}}
    slots = {(day_start + timedelta(minutes=30 * n)).strftime("%Y-%m-%dT%H:%M:%SZ"): dict(slot) for n in range(48)}
    my_predbat.dashboard_item("sensor." + my_predbat.prefix + "_billing", state=0.0, attributes={"complete_until": "2024-10-03T00:00:00Z", "slots": {"import": slots}, "legs": {"import": True, "export": None}, "supplier": "octopus"})
    try:
        my_predbat.calculate_history_days()
        days = my_predbat.get_state_wrapper(my_predbat.prefix + ".plan_history", attribute="days") or {}
    finally:
        del my_predbat.step_data_history
        del my_predbat.get_history_wrapper
        my_predbat.dashboard_item("sensor." + my_predbat.prefix + "_billing", state=None, attributes={})
    if len(days) != 6 or any(len(day.get("rows") or []) != 48 for day in days.values()):
        print("ERROR: expected 6 older days of 48 rows, got {}".format({name: len(day.get("rows") or []) for name, day in days.items()}))
        failed = True
    elif "billing_summary" not in days["2024-10-02"] or "billing_summary" in days["2024-10-01"]:
        print("ERROR: only 2 Oct has billing and only it should carry a billing summary")
        failed = True
    elif not str(days["2024-10-02"]["rows"][0].get("time", "")).startswith("2024-10-02T00:00:00+01"):
        print("ERROR: an older day's first row should be local midnight 2024-10-02T00:00:00+0100, got {}".format(days["2024-10-02"]["rows"][0].get("time")))
        failed = True
    elif days["2024-10-02"]["rows"][0].get("import_rate") != 25.0:
        print("ERROR: older-day rows should show the recorded 25p rate, got {}".format(days["2024-10-02"]["rows"][0].get("import_rate")))
        failed = True
    # Older days are rebuilt once a local day (25 hours at a clock change), on a re-plan that can land a slot and a run later than the day
    # before, so the web page's stale warning must allow that. Checked on its own so it reports alongside any failure above
    if any(day.get("refresh_minutes") != 25 * 60 + my_predbat.history_refresh_minutes() for day in days.values()):
        print("ERROR: each older day should carry a refresh_minutes of 25 hours plus the history's own, got {}".format({name: day.get("refresh_minutes") for name, day in days.items()}))
        failed = True
    if my_predbat.rate_import is not rate_import_before or my_predbat.midnight_utc != midnight_before:
        print("ERROR: the plan's rates and midnight must be put back after building the older days")
        failed = True
    return failed


def _test_history_row_costs_strip_standing_at_midnight(my_predbat, failed):
    """Each day's running total starts at 0 at its midnight, so the row that starts there carries its standing charge and it is taken off there."""
    print("history_days: standing charge stripped from the row that starts at midnight")
    my_predbat.plan_interval_minutes = 30
    # 0 at midnight, then the standing charge and 0.1p a minute
    array = {minute: (55.52 + minute * 0.1 if minute else 0.0) for minute in range(0, 24 * 60 + 1)}
    costs = my_predbat.history_row_costs(array, 24 * 60, 55.52, [0, 24 * 60])
    if abs(costs[0] - 3.0) > 0.001 or abs(costs[1410] - 3.0) > 0.001:
        print("ERROR: 00:00 and 23:30 should both cost 3p once the day's standing is taken off 00:00, got {} and {}".format(costs[0], costs[1410]))
        failed = True
    yesterday = {minute: (0.0 if minute in (0, 1440) else 55.52 + (minute % 1440) * 0.1 + (199.52 if minute > 1440 else 0.0)) for minute in range(0, 1440 + 360 + 1)}
    yesterday[1440] = 55.52 + 144.0
    costs = my_predbat.history_row_costs(yesterday, 1440 + 360, 55.52, [0, 24 * 60])
    if abs(costs[1410] - 3.0) > 0.001 or abs(costs[1440] - 3.0) > 0.001:
        print("ERROR: across midnight in the yesterday + today view the 23:30 and 00:00 rows should both be 3p, got {} and {}".format(costs[1410], costs[1440]))
        failed = True
    import_only = my_predbat.history_row_costs(array, 24 * 60, 0.0, [0, 24 * 60])
    if abs(import_only[0] - (3.0 + 55.52)) > 0.001:
        print("ERROR: with no standing charge to strip, the row cost is left as it is")
        failed = True
    return failed


def _test_cumulative_array_late_standing(my_predbat, failed):
    """cost_today is published as 0 at midnight and takes in the standing charge minutes later: the new day still starts from 0, and the old day ends on its final value."""
    print("history_days: running total pinned to 0 at midnight")
    # Keyed by minutes ago; the view's minute 0 is status_offset minutes ago and its midnight is minute 1440
    status_offset = 1440 + 60
    data = {}
    for minute in range(0, status_offset + 1):
        if minute < 1440:
            data[status_offset - minute] = 10.0 + minute * 0.1
        elif minute < 1440 + 7:
            data[status_offset - minute] = 0.0
        else:
            data[status_offset - minute] = 55.52 + (minute - 1440) * 0.1
    array = my_predbat.history_cumulative_array(data, status_offset, 1440 + 60, [0, 1440])
    if array[0] != 0.0 or abs(array[1440] - (10.0 + 1439 * 0.1)) > 0.001:
        print("ERROR: the view should start at 0 and carry the old day's final value at midnight, got {} and {}".format(array[0], array[1440]))
        failed = True
    if abs(array[1470] - array[1440] - (55.52 + 34 * 0.1)) > 0.001:
        print("ERROR: the standing charge should land in the row that starts at midnight, got {}".format(array[1470] - array[1440]))
        failed = True
    return failed


def _test_older_day_late_standing(my_predbat, failed):
    """Live cost_today publishes 0 at midnight and only takes in the standing charge at the next full update: the 00:00 and 23:30 Diffs stay ~0."""
    from datetime import date

    print("history_days: older day with the standing charge recorded minutes after midnight")
    late_failed, _ = _older_clock_change_day(my_predbat, datetime(2026, 11, 11, 6, 0), date(2026, 11, 9), 48, standing_delay_minutes=10, with_export=True)
    return failed or late_failed


def _iog_rate(my_predbat, when):
    """IOG-style import rate at a UTC instant: 6.6p 23:30-05:30 local, 36.28p otherwise."""
    local = when.astimezone(my_predbat.local_tz)
    minutes = local.hour * 60 + local.minute
    return 6.6 if (minutes >= 23 * 60 + 30 or minutes < 5 * 60 + 30) else 36.28


def _realistic_histories(my_predbat, now_utc, days=10, standing_delay_minutes=0):
    """Recorder-like histories every 5 minutes: cost_today accrues 0.4 kWh per half-hour at the IOG rate and resets (to the standing charge) at local midnight.

    With standing_delay_minutes, cost_today is published without the standing charge for that long after midnight, as live
    Predbat does when it resets to 0 and only adds the standing charge at its next full update.
    """
    start = (now_utc - timedelta(days=days)).replace(minute=0, second=0, microsecond=0)
    cost, import_cost, rates, socs = [], [], [], []
    total = 0.0
    import_total = 0.0
    when = start
    local_day = when.astimezone(my_predbat.local_tz).date()
    day_start = None
    while when <= now_utc:
        this_day = when.astimezone(my_predbat.local_tz).date()
        if this_day != local_day:
            local_day = this_day
            day_start = when
            total = 55.52
            import_total = 0.0
        stamp = when.strftime("%Y-%m-%dT%H:%M:%S+00:00")
        published = total - 55.52 if day_start is not None and when - day_start < timedelta(minutes=standing_delay_minutes) else total
        cost.append({"state": str(round(published, 4)), "last_updated": stamp, "attributes": {}})
        import_cost.append({"state": str(round(import_total, 4)), "last_updated": stamp, "attributes": {}})
        rates.append({"state": str(_iog_rate(my_predbat, when)), "last_updated": stamp, "attributes": {}})
        socs.append({"state": "5.0", "last_updated": stamp, "attributes": {}})
        for minute in range(5):
            total += _iog_rate(my_predbat, when + timedelta(minutes=minute)) * 0.4 / 30.0
            import_total += _iog_rate(my_predbat, when + timedelta(minutes=minute)) * 0.4 / 30.0
        when += timedelta(minutes=5)
    histories = {".cost_today": [cost], ".cost_today_import": [import_cost], ".rates": [rates], ".rates_export": [[dict(point, state="15.0") for point in rates]], ".soc_kw_h0": [socs]}
    prefix = my_predbat.prefix
    return lambda entity_id, days=30, required=True, tracked=True: histories.get(entity_id[len(prefix) :] if entity_id.startswith(prefix) else entity_id)


def _matching_billing(my_predbat, start_utc, end_utc, with_export=False):
    """Billing that matches the realistic cost_today exactly: 0.4 kWh per half-hour at the IOG rate.

    The standing charge is spread over each London day's real half-hours, as Octopus does (1.11047p a slot on 25 Oct's 50).
    with_export adds an export leg with nothing exported, so Billed is compared with Predbat's net cost, standing charge and all.
    """
    from billing import _half_hours_in_day

    slots = {}
    day_half_hours = {}
    when = start_utc
    while when < end_utc:
        rate = _iog_rate(my_predbat, when)
        key = when.strftime("%Y-%m-%dT%H:%M:%SZ")
        standing = round(55.52 / _half_hours_in_day(key, day_half_hours), 5)
        slots[key] = {"kwh": 0.4, "cost": round(0.4 * rate, 4), "standing": standing, "buckets": {"Rate": {"kwh": 0.4, "cost": round(0.4 * rate, 4)}}}
        when += timedelta(minutes=30)
    if with_export:
        exports = {key: {"kwh": 0.0, "cost": 0.0, "standing": 0.0, "buckets": {}} for key in slots}
        return {"complete_until": end_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), "slots": {"import": slots, "export": exports}, "legs": {"import": True, "export": True}, "supplier": "octopus"}
    return {"complete_until": end_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), "slots": {"import": slots}, "legs": {"import": True, "export": None}, "supplier": "octopus"}


def _set_clock(my_predbat, local_now):
    """Put the base's clock at a local time (pytz-aware), as update_time() does."""
    now_local = my_predbat.local_tz.localize(local_now)
    my_predbat.now_utc = now_local
    my_predbat.midnight_utc = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    my_predbat.minutes_now = int((now_local - my_predbat.midnight_utc).total_seconds() // 60)
    return now_local.astimezone(timezone.utc)


def _older_clock_change_day(my_predbat, local_now, day, expected_rows, standing_delay_minutes=0, with_export=False):
    """Build the older days around a clock change (or any day) and return (failed, rows) for day."""
    from tests.test_calculate_yesterday import _make_mock_step_data

    _setup_base(my_predbat, minutes_now=360)
    now_utc = _set_clock(my_predbat, local_now)
    my_predbat.step_data_history = _make_mock_step_data(my_predbat.pv_today)
    my_predbat.get_history_wrapper = _realistic_histories(my_predbat, now_utc, standing_delay_minutes=standing_delay_minutes)
    my_predbat.max_days_previous = 8
    my_predbat.plan_interval_minutes = 30
    my_predbat.metric_standing_charge = 55.52
    my_predbat.history_days_built_for = None
    my_predbat.history_days_billing_mark = None
    day_start = my_predbat.local_midnight_utc(day).astimezone(timezone.utc)
    day_end = my_predbat.local_midnight_utc(day + timedelta(days=1)).astimezone(timezone.utc)
    my_predbat.dashboard_item("sensor." + my_predbat.prefix + "_billing", state=0.0, attributes=_matching_billing(my_predbat, day_start, day_end, with_export=with_export))
    try:
        my_predbat.calculate_history_days()
        days = my_predbat.get_state_wrapper(my_predbat.prefix + ".plan_history", attribute="days") or {}
    finally:
        del my_predbat.step_data_history
        del my_predbat.get_history_wrapper
        my_predbat.dashboard_item("sensor." + my_predbat.prefix + "_billing", state=None, attributes={})
    rows = (days.get(day.isoformat()) or {}).get("rows") or []
    if len(rows) != expected_rows:
        print("ERROR: {} should have {} rows, got {}".format(day, expected_rows, len(rows)))
        return True, rows
    bad = [(row.get("time"), row.get("billing_diff")) for row in rows if row.get("billing_diff") is None or abs(row["billing_diff"]) > 0.01]
    if bad:
        print("ERROR: {} billing matches Predbat's cost, so every Diff should be ~0, got {}".format(day, bad[:6]))
        return True, rows
    summary = days[day.isoformat()].get("billing_summary") or {}
    if abs(summary.get("diff", 1)) > 0.02 or summary.get("standing_predbat") != summary.get("standing_billed"):
        print("ERROR: {} summary should match, got {}".format(day, summary))
        return True, rows
    return False, rows


def _test_clock_change_older_days(my_predbat, failed):
    """Older days of 50 and 46 half-hours compare cleanly and are labelled in local time."""
    from datetime import date

    print("history_days: clock-change older days")
    autumn_failed, rows = _older_clock_change_day(my_predbat, datetime(2026, 10, 27, 6, 0), date(2026, 10, 25), 50)
    failed = failed or autumn_failed
    if rows and (not str(rows[0]["time"]).startswith("2026-10-25T00:00:00+01") or not str(rows[-1]["time"]).startswith("2026-10-25T23:30:00+00")):
        print("ERROR: 25 Oct rows should run 00:00 BST to 23:30 GMT, got {} to {}".format(rows[0]["time"], rows[-1]["time"]))
        failed = True
    spring_failed, rows = _older_clock_change_day(my_predbat, datetime(2026, 3, 31, 6, 0), date(2026, 3, 29), 46)
    failed = failed or spring_failed
    if rows and (not str(rows[0]["time"]).startswith("2026-03-29T00:00:00+00") or not str(rows[-1]["time"]).startswith("2026-03-29T23:30:00+01")):
        print("ERROR: 29 Mar rows should run 00:00 GMT to 23:30 BST, got {} to {}".format(rows[0]["time"], rows[-1]["time"]))
        failed = True
    return failed


def _yesterday_view(my_predbat, local_now, standing_delay_minutes=0, with_export=False):
    """Build the yesterday + today view from realistic histories; return (plan JSON, the Cost column's running array, its midnight minutes)."""
    _setup_base(my_predbat, minutes_now=360)
    now_utc = _set_clock(my_predbat, local_now)
    captured_load, original_run_pred = _apply_mocks(my_predbat, now_utc)
    my_predbat.get_history_wrapper = _realistic_histories(my_predbat, now_utc, standing_delay_minutes=standing_delay_minutes)
    my_predbat.plan_interval_minutes = 30
    my_predbat.metric_standing_charge = 55.52
    view_minutes = 24 * 60 + my_predbat.minutes_now
    captured = {}

    replay = my_predbat.replay_history_day

    def capture_replay(*args, **kwargs):
        """Keep the Cost column's running array, then replay as normal."""
        captured["cost_array"] = kwargs.get("cost_array")
        return replay(*args, **kwargs)

    my_predbat.publish_html_plan = lambda *a, **kw: ("", {"rows": [{"slot_minute": minute, "cost_change": 0.0} for minute in range(0, view_minutes, 30)]})
    my_predbat.replay_history_day = capture_replay
    view_start = (my_predbat.midnight_utc - timedelta(days=1)).astimezone(timezone.utc)
    boundaries = my_predbat.history_day_boundaries(my_predbat.midnight_utc - timedelta(days=1), view_minutes)
    my_predbat.dashboard_item("sensor." + my_predbat.prefix + "_billing", state=0.0, attributes=_matching_billing(my_predbat, view_start, now_utc - timedelta(hours=1), with_export=with_export))
    try:
        my_predbat.calculate_yesterday()
        plan = my_predbat.get_state_wrapper(my_predbat.prefix + ".cost_yesterday", attribute="json") or {}
    finally:
        del my_predbat.replay_history_day
        _restore_methods(my_predbat, original_run_pred)
        my_predbat.savings_last_updated = None
        my_predbat.dashboard_item("sensor." + my_predbat.prefix + "_billing", state=None, attributes={})
    return plan, captured.get("cost_array") or {}, boundaries


def _test_clock_change_yesterday_view(my_predbat, failed):
    """The day after the clocks go forward, yesterday + today compares cleanly across the shifted midnight."""
    print("history_days: clock-change yesterday + today view")
    plan, _, _ = _yesterday_view(my_predbat, datetime(2026, 3, 30, 6, 0))
    billed = [row for row in plan.get("rows") or [] if row.get("billed") is not None]
    bad = [(row["slot_minute"], row.get("billing_diff")) for row in billed if row.get("billing_diff") is None or abs(row["billing_diff"]) > 0.01]
    if len(billed) < 40 or bad:
        print("ERROR: across the 29 Mar clock change every billed row should match, got {} billed, mismatches {}".format(len(billed), bad[:6]))
        failed = True
    return failed


def _test_yesterday_view_late_standing(my_predbat, failed):
    """With the standing charge recorded minutes after midnight, the yesterday + today view's Diffs stay ~0 and its Cost column shows the charge in the row starting at each midnight."""
    print("history_days: yesterday + today view with the standing charge recorded late")
    for local_now in (datetime(2026, 11, 11, 6, 0), datetime(2026, 10, 26, 6, 0), datetime(2026, 3, 30, 6, 0)):
        plan, cost_array, boundaries = _yesterday_view(my_predbat, local_now, standing_delay_minutes=10, with_export=True)
        billed = [row for row in plan.get("rows") or [] if row.get("billed") is not None]
        bad = [(row["slot_minute"], row.get("billing_diff")) for row in billed if row.get("billing_diff") is None or abs(row["billing_diff"]) > 0.01]
        if len(billed) < 40 or bad:
            print("ERROR: {} every billed row should match, got {} billed, mismatches {}".format(local_now, len(billed), bad[:6]))
            failed = True
        # Each row costs at most 0.4 kWh at 36.28p; the row starting at a midnight inside yesterday or today adds the 55.52p standing charge.
        # After the clocks go forward the view starts an hour before yesterday's midnight, so its first rows are the day before's last hour
        if not cost_array:
            print("ERROR: {} the Cost column's running array was not captured".format(local_now))
            failed = True
            continue
        wrong = []
        for minute in range(0, max(cost_array) - 30 + 1, 30):
            change = cost_array[minute + 30] - cost_array[minute]
            low, high = (55.0, 71.0) if minute in boundaries else (0.0, 15.0)
            if not low <= change <= high:
                wrong.append((minute, round(change, 2)))
        if wrong:
            print("ERROR: {} the Cost column should carry the standing charge only in the rows starting at midnight, got {}".format(local_now, wrong[:6]))
            failed = True
    return failed


def _test_today_cost_standing_at_reset(my_predbat, failed):
    """cost_today carries the day's standing charge from the run at the midnight reset itself, not from the next run."""
    print("history_days: today_cost includes the standing charge at midnight")
    from tests.test_today_cost_car_clamp import RATE_FLAT, _setup_flat
    from tests.test_iog_cap_cost_today import _incrementing

    fields = ("num_cars", "octopus_slots", "minutes_now", "metric_standing_charge", "carbon_enable", "soc_kwh_history", "rate_max_base", "rate_import", "rate_export")
    saved = {field: getattr(my_predbat, field, None) for field in fields}
    try:
        for minutes_now, kwh in ((0, 0.0), (30, 0.3)):
            _setup_flat(my_predbat, minutes_now)
            my_predbat.num_cars = 0
            my_predbat.metric_standing_charge = 55.52
            house = {minute: 0.01 for minute in range(minutes_now)}
            import_today = _incrementing(minutes_now, house)
            cost, _ = my_predbat.today_cost(import_today, {}, None, import_today, save=False)
            expected = 55.52 + kwh * RATE_FLAT
            if abs(cost - expected) > 0.01:
                print("ERROR: at minute {} today_cost should be {:.2f}p with the standing charge, got {}".format(minutes_now, expected, cost))
                failed = True
    finally:
        for field, value in saved.items():
            setattr(my_predbat, field, value)
    return failed


def _test_import_only_when_export_not_read(my_predbat, failed):
    """With no export billing read at all (no export meter known), the comparison is import-only, never net cost against an import bill."""
    print("history_days: import-only when export isn't read")
    _yesterday_billing(my_predbat, {"import": True, "export": None})
    try:
        plan = _run_yesterday_with_rows(my_predbat)
    finally:
        my_predbat.dashboard_item("sensor." + my_predbat.prefix + "_billing", state=None, attributes={})
    if (plan.get("billing_summary") or {}).get("import_only") is not True:
        print("ERROR: export not read should compare import only, got {}".format(plan.get("billing_summary")))
        failed = True
    return failed


def _test_older_day_needs_cost_history(my_predbat, failed):
    """An older day that cost_today history doesn't reach is left out rather than shown with 0p Predbat costs."""
    print("history_days: older days need cost_today history")
    from tests.test_calculate_yesterday import _make_mock_step_data

    _setup_base(my_predbat, minutes_now=360)
    now_utc = _set_clock(my_predbat, datetime(2026, 11, 2, 6, 0))
    my_predbat.step_data_history = _make_mock_step_data(my_predbat.pv_today)
    full = _realistic_histories(my_predbat, now_utc)
    short = _realistic_histories(my_predbat, now_utc, days=4)
    my_predbat.get_history_wrapper = lambda entity_id, days=30, required=True, tracked=True: (short if entity_id.endswith(".cost_today") else full)(entity_id, days, required, tracked)
    my_predbat.max_days_previous = 8
    my_predbat.history_days_built_for = None
    my_predbat.history_days_billing_mark = None
    try:
        my_predbat.calculate_history_days()
        days = my_predbat.get_state_wrapper(my_predbat.prefix + ".plan_history", attribute="days") or {}
    finally:
        del my_predbat.step_data_history
        del my_predbat.get_history_wrapper
    if sorted(days) != ["2026-10-30", "2026-10-31"]:
        print("ERROR: cost_today history from 06:00 on 29 Oct covers only 30 and 31 Oct in full, got {}".format(sorted(days)))
        failed = True
    return failed


def _test_history_days_retry_after_failure(my_predbat, failed):
    """A build that produced nothing (history not there yet) is tried again a few hours later, not left until tomorrow."""
    print("history_days: retried a few hours after a failed build")
    now_utc, calls, original_run_pred = _prepare_history_days(my_predbat, missing=(".rates",))
    attempts = []
    real_build = my_predbat.build_history_days

    def _counting_build(*args, **kwargs):
        """Count build attempts."""
        attempts.append(my_predbat.now_utc)
        return real_build(*args, **kwargs)

    my_predbat.build_history_days = _counting_build
    my_predbat.history_days_retry_at = None
    try:
        my_predbat.calculate_history_days()
        my_predbat.now_utc = now_utc + timedelta(hours=1)
        my_predbat.calculate_history_days()
        my_predbat.now_utc = now_utc + timedelta(hours=3, minutes=1)
        my_predbat.calculate_history_days()
    finally:
        del my_predbat.build_history_days
        _cleanup_history_days(my_predbat, original_run_pred)
        my_predbat.now_utc = now_utc
    if len(attempts) != 2:
        print("ERROR: expected a build, none an hour later, and a retry after 3 hours; got {} attempts".format(len(attempts)))
        failed = True
    return failed


def _test_rebuild_on_filled_gap(my_predbat, failed):
    """A late half-hour filling a gap (complete_until unchanged) still rebuilds the older days."""
    print("history_days: rebuilt when a gap is filled")
    now_utc, calls, original_run_pred = _prepare_history_days(my_predbat)
    slot = {"kwh": 1.0, "cost": 1.0, "standing": 0.0, "buckets": {}}
    try:
        my_predbat.dashboard_item(
            "sensor." + my_predbat.prefix + "_billing",
            state=1.0,
            attributes={"complete_until": "2024-10-01T10:00:00Z", "slots": {"import": {"2024-10-01T09:30:00Z": slot, "2024-10-01T11:00:00Z": slot}}, "legs": {"import": True, "export": None}, "supplier": "octopus"},
        )
        my_predbat.calculate_history_days()
        first = len(calls)
        my_predbat.dashboard_item(
            "sensor." + my_predbat.prefix + "_billing",
            state=1.0,
            attributes={"complete_until": "2024-10-01T10:00:00Z", "slots": {"import": {"2024-10-01T09:30:00Z": slot, "2024-10-01T10:30:00Z": slot, "2024-10-01T11:00:00Z": slot}}, "legs": {"import": True, "export": None}, "supplier": "octopus"},
        )
        my_predbat.calculate_history_days()
        second = len(calls) - first
    finally:
        _cleanup_history_days(my_predbat, original_run_pred)
        my_predbat.dashboard_item("sensor." + my_predbat.prefix + "_billing", state=None, attributes={})
    if first != 6 or second != 6:
        print("ERROR: a filled gap should rebuild the older days, got {} then {}".format(first, second))
        failed = True
    return failed


EVENT_ARGS = {"octopus_saving_session": "binary_sensor.predbat_octopus_a_saving_session", "octopus_free_electricity": "sensor.predbat_octopus_a_free_electricity", "axle_session": "binary_sensor.predbat_axle_event"}


def _event_history(start_utc, spans, attributes=None):
    """A recorded on/off history from start_utc, switching on and off at each (on, off) UTC instant in spans; the on points carry attributes."""
    points = [{"state": "off", "last_updated": start_utc.strftime("%Y-%m-%dT%H:%M:%S+00:00")}]
    for on, off in spans:
        points.append({"state": "on", "last_updated": on.strftime("%Y-%m-%dT%H:%M:%S+00:00"), "attributes": dict(attributes or {})})
        points.append({"state": "off", "last_updated": off.strftime("%Y-%m-%dT%H:%M:%S+00:00")})
    return [points]


def _with_event_histories(base_history, events):
    """Wrap a get_history_wrapper so the event entities in events ({entity_id: history}) return their recorded history."""
    return lambda entity_id, days=30, required=True, tracked=True: events[entity_id] if entity_id in events else base_history(entity_id, days, required, tracked)


def _test_older_days_mark_recorded_events(my_predbat, failed):
    """Older days mark the half-hours a saving session, free electricity or Axle event was recorded on, and list the day's events for the picker."""
    print("history_days: older days mark recorded events")
    from tests.test_calculate_yesterday import _make_mock_step_data

    utc = timezone.utc
    _setup_base(my_predbat, minutes_now=360)
    now_utc = _set_clock(my_predbat, datetime(2026, 11, 2, 6, 0))
    my_predbat.step_data_history = _make_mock_step_data(my_predbat.pv_today)
    start = now_utc - timedelta(days=10)
    # The sensors change a few minutes after the event does: 17:32 for a 17:30 start, 18:33 for an 18:30 end
    events = {
        EVENT_ARGS["octopus_saving_session"]: _event_history(start, [(datetime(2026, 10, 28, 10, 2, tzinfo=utc), datetime(2026, 10, 28, 10, 31, tzinfo=utc)), (datetime(2026, 10, 31, 17, 32, tzinfo=utc), datetime(2026, 10, 31, 18, 33, tzinfo=utc))]),
        EVENT_ARGS["octopus_free_electricity"]: _event_history(start, [(datetime(2026, 10, 30, 13, 1, tzinfo=utc), datetime(2026, 10, 30, 14, 2, tzinfo=utc))]),
        EVENT_ARGS["axle_session"]: _event_history(start, [(datetime(2026, 10, 29, 16, 0, tzinfo=utc), datetime(2026, 10, 29, 16, 30, tzinfo=utc))]),
    }
    my_predbat.get_history_wrapper = _with_event_histories(_realistic_histories(my_predbat, now_utc), events)
    saved_args = {name: my_predbat.args.get(name) for name in EVENT_ARGS}
    my_predbat.args.update(EVENT_ARGS)
    my_predbat.max_days_previous = 8
    my_predbat.plan_interval_minutes = 30
    my_predbat.metric_standing_charge = 55.52
    my_predbat.history_days_built_for = None
    my_predbat.history_days_billing_mark = None
    my_predbat.dashboard_item("sensor." + my_predbat.prefix + "_billing", state=0.0, attributes=_matching_billing(my_predbat, datetime(2026, 10, 29, tzinfo=utc), datetime(2026, 11, 1, tzinfo=utc)))
    try:
        my_predbat.calculate_history_days()
        days = my_predbat.get_state_wrapper(my_predbat.prefix + ".plan_history", attribute="days") or {}
    finally:
        del my_predbat.step_data_history
        del my_predbat.get_history_wrapper
        for name, value in saved_args.items():
            if value is None:
                my_predbat.args.pop(name, None)
            else:
                my_predbat.args[name] = value
        my_predbat.dashboard_item("sensor." + my_predbat.prefix + "_billing", state=None, attributes={})

    def _marked(day):
        """The local times of the rows marked with an event on day, with their labels."""
        return [(str(row["time"])[11:16], row.get("billing_event")) for row in (days.get(day) or {}).get("rows") or [] if row.get("billing_event")]

    expected = {
        "2026-10-31": ([("17:30", "Saving event"), ("18:00", "Saving event")], ["Saving event"]),
        "2026-10-30": ([("13:00", "Free electricity"), ("13:30", "Free electricity")], ["Free electricity"]),
        "2026-10-29": ([("16:00", "Axle event")], ["Axle event"]),
        # Not billed, but the Billed column still shows (empty) on a view with billing, so the row carries the label and the picker flags the day
        "2026-10-28": ([("10:00", "Saving event")], ["Saving event"]),
    }
    for day, (rows, labels) in expected.items():
        if _marked(day) != rows or (days.get(day) or {}).get("history_events") != labels:
            print("ERROR: {} should mark {} and list {}, got {} and {}".format(day, rows, labels, _marked(day), (days.get(day) or {}).get("history_events")))
            failed = True
    if (days.get("2026-10-27") or {}).get("history_events"):
        print("ERROR: 27 Oct had no event, got {}".format(days["2026-10-27"].get("history_events")))
        failed = True
    return failed


def _test_yesterday_marks_recorded_events(my_predbat, failed):
    """Yesterday + today marks a recorded event too, and its own label wins over the rates' generic saving tag."""
    print("history_days: yesterday marks recorded events")
    _yesterday_billing(my_predbat, {"import": True, "export": None})
    axle = _event_history(datetime(2024, 10, 1, tzinfo=timezone.utc), [(datetime(2024, 10, 3, 10, 4, tzinfo=timezone.utc), datetime(2024, 10, 3, 10, 34, tzinfo=timezone.utc))])
    saved = my_predbat.args.get("axle_session")
    my_predbat.args["axle_session"] = EVENT_ARGS["axle_session"]
    try:
        plan = _run_yesterday_with_rows(my_predbat, events={EVENT_ARGS["axle_session"]: axle})
    finally:
        if saved is None:
            my_predbat.args.pop("axle_session", None)
        else:
            my_predbat.args["axle_session"] = saved
        my_predbat.dashboard_item("sensor." + my_predbat.prefix + "_billing", state=None, attributes={})
    row = (plan.get("rows") or [{}])[0]
    if row.get("billing_event") != "Axle event" or plan.get("history_events") != ["Axle event"]:
        print("ERROR: yesterday's 10:00 row should be marked with the recorded Axle event, got {} / {}".format(row.get("billing_event"), plan.get("history_events")))
        failed = True
    return failed


def _test_rate_override_sensors(my_predbat, failed):
    """The import and export rate override sensors are on while the current slot's rate is a manual or apps.yaml override, naming which."""
    print("history_days: rate override sensors")
    saved = (my_predbat.rate_import_replicated, my_predbat.rate_export_replicated)
    import_id = "binary_sensor." + my_predbat.prefix + "_rate_override_import"
    export_id = "binary_sensor." + my_predbat.prefix + "_rate_override_export"
    now = my_predbat.minutes_now
    cases = [
        ({now: "manual"}, {now: "increment"}, ("on", "manual"), ("on", "increment")),
        ({now: "user"}, {}, ("on", "user"), ("off", None)),
        # A saving session is flagged by its own entity, and another slot's override isn't this one's
        ({now: "saving", now + 30: "manual"}, {now - 30: "user"}, ("off", None), ("off", None)),
    ]
    try:
        for import_tags, export_tags, want_import, want_export in cases:
            my_predbat.rate_import_replicated = import_tags
            my_predbat.rate_export_replicated = export_tags
            my_predbat.publish_rate_overrides()
            got_import = (my_predbat.get_state_wrapper(import_id), my_predbat.get_state_wrapper(import_id, attribute="tag"))
            got_export = (my_predbat.get_state_wrapper(export_id), my_predbat.get_state_wrapper(export_id, attribute="tag"))
            if got_import != want_import or got_export != want_export:
                print("ERROR: tags {} / {} should give {} / {}, got {} / {}".format(import_tags, export_tags, want_import, want_export, got_import, got_export))
                failed = True
    finally:
        my_predbat.rate_import_replicated, my_predbat.rate_export_replicated = saved
    return failed


def _test_older_days_mark_rate_overrides(my_predbat, failed):
    """Older days mark the half-hours the rate override sensors recorded, with the override's own label."""
    print("history_days: older days mark recorded rate overrides")
    from tests.test_calculate_yesterday import _make_mock_step_data

    utc = timezone.utc
    _setup_base(my_predbat, minutes_now=360)
    now_utc = _set_clock(my_predbat, datetime(2026, 11, 2, 6, 0))
    my_predbat.step_data_history = _make_mock_step_data(my_predbat.pv_today)
    start = now_utc - timedelta(days=10)
    events = {
        "binary_sensor." + my_predbat.prefix + "_rate_override_import": _event_history(start, [(datetime(2026, 10, 31, 9, 4, tzinfo=utc), datetime(2026, 10, 31, 9, 34, tzinfo=utc))], {"tag": "manual"}),
        "binary_sensor." + my_predbat.prefix + "_rate_override_export": _event_history(start, [(datetime(2026, 10, 31, 15, 0, tzinfo=utc), datetime(2026, 10, 31, 16, 3, tzinfo=utc))], {"tag": "increment"}),
    }
    my_predbat.get_history_wrapper = _with_event_histories(_realistic_histories(my_predbat, now_utc), events)
    my_predbat.max_days_previous = 8
    my_predbat.plan_interval_minutes = 30
    my_predbat.metric_standing_charge = 55.52
    my_predbat.history_days_built_for = None
    my_predbat.history_days_billing_mark = None
    my_predbat.dashboard_item("sensor." + my_predbat.prefix + "_billing", state=0.0, attributes=_matching_billing(my_predbat, datetime(2026, 10, 31, tzinfo=utc), datetime(2026, 11, 1, tzinfo=utc)))
    try:
        my_predbat.calculate_history_days()
        days = my_predbat.get_state_wrapper(my_predbat.prefix + ".plan_history", attribute="days") or {}
    finally:
        del my_predbat.step_data_history
        del my_predbat.get_history_wrapper
        my_predbat.dashboard_item("sensor." + my_predbat.prefix + "_billing", state=None, attributes={})
    day = days.get("2026-10-31") or {}
    marked = [(str(row["time"])[11:16], row.get("billing_event")) for row in day.get("rows") or [] if row.get("billing_event")]
    want = [("09:00", "Manual rate"), ("15:00", "Rate adjustment"), ("15:30", "Rate adjustment")]
    if marked != want or day.get("history_events") != ["Manual rate", "Rate adjustment"]:
        print("ERROR: 31 Oct should mark {} and list Manual rate, Rate adjustment, got {} and {}".format(want, marked, day.get("history_events")))
        failed = True
    return failed


def _test_recorded_events_read_untracked(my_predbat, failed):
    """The event entities are read with tracked=False, so they never join HAHistory's 2-minute refresh."""
    print("history_days: recorded events are read untracked")
    reads = []

    def _recording(entity_id, days=30, required=True, tracked=True):
        """Record each read's tracked flag; no history."""
        reads.append((entity_id, tracked))
        return None

    allowed = []
    rechecks = []

    class _History:
        """Stands in for the ha_history component, recording which entities are opted in to the empty-read cache."""

        def allow_empty_cache(self, entity_id, recheck_seconds=None):
            """Record the opt-in and the recheck it asks for."""
            allowed.append(entity_id)
            rechecks.append(recheck_seconds)

    class _Components:
        """Stands in for the component registry, answering only ha_history."""

        def get_component(self, name):
            """The ha_history stand-in, or None for any other component."""
            return _History() if name == "ha_history" else None

    saved_components = my_predbat.components
    saved_args = {name: my_predbat.args.get(name) for name in EVENT_ARGS}
    my_predbat.args.update(EVENT_ARGS)
    my_predbat.get_history_wrapper = _recording
    my_predbat.components = _Components()
    try:
        my_predbat.history_recorded_events(2)
    finally:
        del my_predbat.get_history_wrapper
        my_predbat.components = saved_components
        for name, value in saved_args.items():
            if value is None:
                my_predbat.args.pop(name, None)
            else:
                my_predbat.args[name] = value
    want = set(EVENT_ARGS.values()) | {"binary_sensor." + my_predbat.prefix + "_rate_override_import", "binary_sensor." + my_predbat.prefix + "_rate_override_export"}
    if {entity_id for entity_id, _ in reads} != want:
        print("ERROR: should read {}, read {}".format(sorted(want), sorted(entity_id for entity_id, _ in reads)))
        failed = True
    if set(allowed) != want:
        print("ERROR: every event entity should be opted in to the empty-read cache, opted in {}".format(sorted(allowed)))
        failed = True
    # The History view rebuilds about once a plan slot, so a recheck no longer than the longest gap between rebuilds would
    # have expired by the next one and never save a read
    slow_rebuild_seconds = my_predbat.history_refresh_minutes() * 60
    if not rechecks or any(recheck is None or recheck <= slow_rebuild_seconds for recheck in rechecks):
        print("ERROR: the empty-read recheck should be longer than the longest gap between rebuilds ({}s), got {}".format(slow_rebuild_seconds, rechecks))
        failed = True
    tracked = [entity_id for entity_id, is_tracked in reads if is_tracked]
    if tracked:
        print("ERROR: event entities should be read with tracked=False, tracked: {}".format(tracked))
        failed = True
    return failed


def _render_recorded_day(my_predbat, status, soc_points):
    """Render the real yesterday + today History view for one recorded status and a list of (hours before now, soc kWh) points, returning its plan JSON."""
    from tests.test_calculate_yesterday import _make_mock_step_data, _make_mock_run_prediction

    now_utc = _setup_base(my_predbat, minutes_now=360)
    prefix = my_predbat.prefix
    soc_history = [[{"state": str(soc), "last_updated": (now_utc - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S+00:00"), "attributes": {}} for hours, soc in soc_points]]
    histories = {prefix + ".cost_today": _make_constant_history(100.0, now_utc), prefix + ".soc_kw_h0": soc_history, prefix + ".status": _make_constant_history(status, now_utc)}
    original_run_pred = my_predbat.run_prediction
    original_reserve_percent = my_predbat.reserve_percent
    my_predbat.reserve_percent = 5  # _setup_base() has a 0.5 kWh reserve on a 10 kWh battery
    my_predbat.step_data_history = _make_mock_step_data(my_predbat.pv_today)
    my_predbat.get_history_wrapper = lambda entity_id, days=30, required=True, tracked=True: histories.get(entity_id)
    my_predbat.plan_write_debug = lambda *a, **kw: ("", {})
    my_predbat.run_prediction = lambda *a, **kw: _make_mock_run_prediction([])(my_predbat, *a, **kw)
    try:
        my_predbat.calculate_yesterday()
        return my_predbat.get_state_wrapper(prefix + ".cost_yesterday", attribute="json")
    finally:
        _restore_methods(my_predbat, original_run_pred)
        my_predbat.reserve_percent = original_reserve_percent
        my_predbat.savings_last_updated = None


def _test_recorded_charge_that_delivered_nothing(my_predbat, failed):
    """A slot recorded as Charging whose SoC never moved is shown as a charge that did nothing, not as a deliberate hold or freeze (#6375)."""
    print("history_days: a recorded charge that delivered nothing is not drawn as a hold")
    # Status, recorded SoC points, then the state and reason every slot should show. The SoC is flat at 19%, or at
    # the 5% reserve, where the rebuilt limit matches the freeze charge marker
    flat = [(48, 1.9)]
    at_reserve = [(48, 0.5)]
    rising = [(30 - step / 4, round(0.8 + step * 0.075, 3)) for step in range(30 * 4 + 1)]  # 1.5% a slot over the 30 hour view
    cases = [
        ("Charging", flat, "Chrg", "charge_no_rise"),
        ("Charging", at_reserve, "Chrg", "charge_no_rise"),
        ("Warn: Something else went wrong [Charging]", flat, "Chrg", "charge_no_rise"),
        ("Charging", rising, "Chrg", "charge_low_rate"),
        ("Hold charging", flat, "HoldChrg", "hold_charge_at_target"),
        ("Freeze charging", flat, "FrzChrg", "freeze_charge"),
    ]
    for status, soc_points, expect_state, expect_code in cases:
        plan_json = _render_recorded_day(my_predbat, status, soc_points)
        # The last row ends at now, where the view has no later SoC to compare with
        rows = (plan_json or {}).get("rows", [])[:-1]
        shown = {(row.get("state"), (row.get("reasons") or [{}])[0].get("code")) for row in rows}
        if shown != {(expect_state, expect_code)}:
            print("ERROR: status {!r} from {}kWh should show every slot as {} ({}), got {}".format(status, soc_points[0][1], expect_state, expect_code, shown))
            failed = True
        elif expect_code == "charge_no_rise":
            expect_percent = int(soc_points[0][1] * 10)
            if {row["reasons"][0]["params"].get("soc_percent") for row in rows} != {expect_percent} or "{soc_percent}" not in plan_json["reason_templates"].get(expect_code, ""):
                print("ERROR: the reason should name the {}% the battery stayed at, got {}".format(expect_percent, rows[0]["reasons"][0]))
                failed = True
    return failed


def _alert_history(points):
    """A recorded alert feed status: [(UTC instant, state)] as history points."""
    return [[{"state": state, "last_updated": when.strftime("%Y-%m-%dT%H:%M:%S+00:00")} for when, state in points]]


class _AlertComponents:
    """Components stub with only the alert feed and the history cache, which notes the entities allowed to be cached as empty."""

    def __init__(self):
        """Nothing is allowed yet."""
        self.empty_cacheable = {}

    def get_component(self, name):
        """The alert feed and history cache are present, nothing else is."""
        return self if name in ("alert_feed", "ha_history") else None

    def allow_empty_cache(self, entity_id, recheck_seconds=None):
        """Note the entity and its recheck."""
        self.empty_cacheable[entity_id] = recheck_seconds


def _test_history_marks_recorded_alerts(my_predbat, failed):
    """Both History views mark the slots a weather alert was recorded in, not today's live alert's minutes (#3345)."""
    print("history_days: history marks recorded weather alerts")
    from tests.test_calculate_yesterday import _make_mock_step_data

    utc = timezone.utc
    entity_id = "sensor." + my_predbat.prefix + "_alertfeed_status"
    saved_components = my_predbat.components
    saved_keep = my_predbat.alert_active_keep
    live_keep = {minute: 100 for minute in range(20 * 60, 21 * 60)}
    try:
        my_predbat.components = _AlertComponents()

        # An older day: seen a few minutes late, through a restart and a change of its text, then cleared
        _setup_base(my_predbat, minutes_now=360)
        now_utc = _set_clock(my_predbat, datetime(2026, 11, 2, 6, 0))
        my_predbat.step_data_history = _make_mock_step_data(my_predbat.pv_today)
        day = datetime(2026, 10, 30, tzinfo=utc)
        alerts = _alert_history(
            [
                (now_utc - timedelta(days=10), ""),
                (day + timedelta(hours=13, minutes=2), "Wind until 15:00"),
                (day + timedelta(hours=13, minutes=40), "unavailable"),
                (day + timedelta(hours=13, minutes=45), "Wind until 14:30"),
                (day + timedelta(hours=14, minutes=32), ""),
            ]
        )
        my_predbat.get_history_wrapper = _with_event_histories(_realistic_histories(my_predbat, now_utc), {entity_id: alerts})
        my_predbat.max_days_previous = 8
        my_predbat.plan_interval_minutes = 30
        my_predbat.history_days_built_for = None
        my_predbat.history_days_billing_mark = None
        my_predbat.alert_active_keep = live_keep
        my_predbat.calculate_history_days()
        days = my_predbat.get_state_wrapper(my_predbat.prefix + ".plan_history", attribute="days") or {}
        del my_predbat.step_data_history
        del my_predbat.get_history_wrapper
        for name, expected in (("2026-10-30", ["13:00", "13:30", "14:00"]), ("2026-10-31", [])):
            marked = [str(row["time"])[11:16] for row in (days.get(name) or {}).get("rows") or [] if row.get("alert")]
            if name not in days or marked != expected:
                print("ERROR: {} should mark alerts at {}, got {}".format(name, expected, marked))
                failed = True
        if my_predbat.alert_active_keep is not live_keep:
            print("ERROR: the older days did not put the live alerts back")
            failed = True

        # Yesterday + today, whose minutes start at yesterday's midnight. The alert runs 10:04 to 11:03 yesterday
        captured = {}
        replay = my_predbat.replay_history_day

        def _capture(*args, **kwargs):
            """Note the alert minutes the replay would draw."""
            captured["alerts"] = dict(my_predbat.alert_active_keep)
            return replay(*args, **kwargs)

        my_predbat.replay_history_day = _capture
        alerts = _alert_history([(datetime(2024, 10, 1, tzinfo=utc), ""), (datetime(2024, 10, 3, 10, 4, tzinfo=utc), "Wind"), (datetime(2024, 10, 3, 11, 3, tzinfo=utc), "")])
        _run_yesterday_with_rows(my_predbat, events={entity_id: alerts})
        marked = sorted(captured.get("alerts") or {})
        if marked != list(range(10 * 60, 11 * 60)):
            print("ERROR: yesterday should mark its alert from 10:00 to 11:00, got {} to {}".format(marked[:1], marked[-1:]))
            failed = True
        if my_predbat.alert_active_keep is not live_keep:
            print("ERROR: calculate_yesterday did not put the live alerts back")
            failed = True

        # An empty read must still be cached at the next rebuild
        if my_predbat.components.empty_cacheable.get(entity_id, 0) <= my_predbat.history_refresh_minutes() * 60:
            print("ERROR: an empty alert history should be cached past the next rebuild, got {}".format(my_predbat.components.empty_cacheable))
            failed = True

        # No alert feed: nothing is read
        my_predbat.components = None
        if my_predbat.history_recorded_alerts(2) != []:
            print("ERROR: no alerts should be read without the alert feed")
            failed = True
    finally:
        my_predbat.components = saved_components
        my_predbat.alert_active_keep = saved_keep
        for name in ("step_data_history", "get_history_wrapper", "replay_history_day"):
            my_predbat.__dict__.pop(name, None)
    return failed


def run_history_days_tests(my_predbat):
    """Run the History replay and 7-day History tests."""
    failed = False
    print("**** Running history_days tests ****")
    failed = _test_replay_called_by_calculate_yesterday(my_predbat, failed)
    failed = _test_history_days_built_once_per_day(my_predbat, failed)
    failed = _test_history_days_rebuild_on_new_billing(my_predbat, failed)
    failed = _test_history_days_limited_by_history(my_predbat, failed)
    failed = _test_history_days_rates_from_history(my_predbat, failed)
    failed = _test_yesterday_json_has_billing(my_predbat, failed)
    failed = _test_import_only_when_export_leg_missing(my_predbat, failed)
    failed = _test_yesterday_rebuilds_on_new_billing(my_predbat, failed)
    failed = _test_history_days_real_replay(my_predbat, failed)
    failed = _test_history_row_costs_strip_standing_at_midnight(my_predbat, failed)
    failed = _test_cumulative_array_late_standing(my_predbat, failed)
    failed = _test_older_day_late_standing(my_predbat, failed)
    failed = _test_yesterday_view_late_standing(my_predbat, failed)
    failed = _test_today_cost_standing_at_reset(my_predbat, failed)
    failed = _test_clock_change_older_days(my_predbat, failed)
    failed = _test_clock_change_yesterday_view(my_predbat, failed)
    failed = _test_import_only_when_export_not_read(my_predbat, failed)
    failed = _test_older_day_needs_cost_history(my_predbat, failed)
    failed = _test_history_days_retry_after_failure(my_predbat, failed)
    failed = _test_rebuild_on_filled_gap(my_predbat, failed)
    failed = _test_older_days_mark_recorded_events(my_predbat, failed)
    failed = _test_yesterday_marks_recorded_events(my_predbat, failed)
    failed = _test_rate_override_sensors(my_predbat, failed)
    failed = _test_older_days_mark_rate_overrides(my_predbat, failed)
    failed = _test_recorded_events_read_untracked(my_predbat, failed)
    failed = _test_recorded_charge_that_delivered_nothing(my_predbat, failed)
    failed = _test_history_marks_recorded_alerts(my_predbat, failed)
    return failed
